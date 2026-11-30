"""Document-id validation and safe document lookup.

A `document_id` arrives in a request body (`POST /pipeline/run`) or in a trace
file, and several code paths turn it into a filename
(`documents/<doc_id>.txt`). Without validation, `doc_id="../../secrets"` reads
any `.txt` file the process can see. Two guards live here so every caller
shares them:

* a strict allowlist (`^[A-Za-z0-9_-]{1,64}$`) applied at the input boundary,
* resolve-and-contain on the resulting path, so a symlink or a crafted id
  cannot escape the documents directory.

Uploaded documents are persisted under the *data* directory rather than the
read-only dataset, so a trace created by `POST /pipeline/run` stays diagnosable
and evaluable after the request that created it has returned. Lookup checks the
dataset first (labelled fixtures win) and then the upload directory.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from pathlib import Path
from uuid import uuid4

from forensics.config import get_operational_settings, get_settings
from forensics.models import DEFAULT_TENANT_ID, Trace

#: Allowlist for a document id. Deliberately excludes `.`, `/`, `\`, and any
#: whitespace, so no id can express a path.
DOC_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: Same expression as a string, for pydantic `Field(pattern=...)`.
DOC_ID_REGEX = DOC_ID_PATTERN.pattern


def is_valid_doc_id(doc_id: object) -> bool:
    """True when `doc_id` is safe to use as a filename component."""
    return isinstance(doc_id, str) and DOC_ID_PATTERN.fullmatch(doc_id) is not None


def _tenant_component(tenant_id: str | None) -> str:
    """A filename-safe tenant directory name.

    Tenant ids are generated (`uuid4().hex[:12]`) or `default`, but the value can
    reach here from a database row, so it is validated with the same allowlist a
    document id uses.
    """
    if tenant_id is None:
        return DEFAULT_TENANT_ID
    if not is_valid_doc_id(tenant_id):
        raise ValueError("Invalid upload tenant identifier")
    return tenant_id


def documents_dir(kind: str = "dataset", tenant_id: str | None = None) -> Path:
    """`dataset/documents` or a tenant's upload directory, from settings.

    Dataset documents are read-only fixtures and deliberately shared: they are
    checked in and identical for every tenant. Uploads are namespaced by tenant
    so two tenants submitting the same `doc_id` cannot overwrite each other's
    source text — which previously let tenant B poison every later diagnosis of
    tenant A's trace.
    """
    settings = get_settings()
    base = settings.dataset_dir if kind == "dataset" else settings.data_dir
    root = Path(base) / "documents"
    if kind == "dataset":
        return root
    return root / _tenant_component(tenant_id)


def contained_path(path: Path, root: Path) -> Path | None:
    """Resolve `path` and return it only when it stays inside `root`.

    Shared by every case where an id from outside the process is turned into a
    filename, so a trace id gets the same guarantee a document id does.
    """
    try:
        resolved = path.resolve()
        resolved_root = root.resolve()
    except (OSError, RuntimeError):  # Python 3.12 reports symlink loops as RuntimeError
        return None
    return resolved if resolved.is_relative_to(resolved_root) else None


def safe_document_path(
    doc_id: str, kind: str = "dataset", tenant_id: str | None = None
) -> Path | None:
    """Path for `doc_id` inside the documents directory, or None if unsafe."""
    if not is_valid_doc_id(doc_id):
        return None
    root = documents_dir(kind, tenant_id)
    return contained_path(root / f"{doc_id}.txt", root)


def _flat_uploads_dir() -> Path:
    """The pre-tenant-scoping flat upload directory (`data/documents`)."""
    return Path(get_settings().data_dir) / "documents"


def read_document(doc_id: str, tenant_id: str | None = None) -> str | None:
    """Read a document by id: labelled dataset, then this tenant's uploads.

    The legacy flat `data/documents/<doc_id>.txt` location is still consulted
    for the default tenant so documents stored before tenant scoping remain
    readable; a non-default tenant never falls back to it, because that is the
    path that leaked another tenant's text.
    """
    if not is_valid_doc_id(doc_id) or (tenant_id is not None and not is_valid_doc_id(tenant_id)):
        return None

    roots: list[Path] = [documents_dir("dataset")]
    if tenant_id is None or tenant_id == DEFAULT_TENANT_ID:
        roots.append(documents_dir("uploads", DEFAULT_TENANT_ID))
        roots.append(_flat_uploads_dir())
    else:
        roots.append(documents_dir("uploads", tenant_id))

    for root in roots:
        path = contained_path(root / f"{doc_id}.txt", root)
        if path is not None and path.is_file():
            try:
                return path.read_text()
            except OSError:
                continue
    return None


def has_dataset_document(doc_id: str) -> bool:
    """True when the labelled dataset already ships this document."""
    path = safe_document_path(doc_id, "dataset")
    return path is not None and path.is_file()


def read_dataset_document(doc_id: str) -> str | None:
    """Read the configured fixture without consulting tenant uploads."""
    path = safe_document_path(doc_id)
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _revision_path(doc_id: str, revision_id: str, tenant_id: str) -> Path | None:
    if (
        not is_valid_doc_id(doc_id)
        or not is_valid_doc_id(tenant_id)
        or not isinstance(revision_id, str)
        or re.fullmatch(r"[0-9a-f]{32}", revision_id) is None
    ):
        return None
    root = get_operational_settings().data_dir / "document-revisions" / tenant_id
    return contained_path(root / doc_id / f"{revision_id}.txt", root)


def persist_document_revision(doc_id: str, text: str, tenant_id: str) -> str | None:
    """Save an immutable, tenant-scoped copy using the configured PII policy."""
    from forensics.pii import create_redactor_from_settings

    revision_id = uuid4().hex
    target = _revision_path(doc_id, revision_id, tenant_id)
    if target is None or not text:
        return None
    redactor = create_redactor_from_settings(get_operational_settings())
    if redactor.enabled:
        text, _ = redactor.redact(text)
    return revision_id if _write_document_file(target, text) else None


def read_document_revision(doc_id: str, revision_id: str, tenant_id: str) -> str | None:
    """Load one exact revision. A missing revision has no mutable-file fallback."""
    target = _revision_path(doc_id, revision_id, tenant_id)
    if target is None:
        return None
    try:
        return target.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def store_document(doc_id: str, text: str, tenant_id: str | None = None) -> Path | None:
    """Persist an uploaded document in the owning tenant's directory.

    Written under `data/documents/<tenant_id>/` (never the checked-in dataset)
    and atomically, so a crash mid-write cannot leave a half document that a
    later read treats as the real source text. The dataset always wins on
    lookup, so an upload cannot shadow a labelled fixture, and one tenant cannot
    overwrite another tenant's upload.
    """
    if (
        not is_valid_doc_id(doc_id)
        or not text
        or (tenant_id is not None and not is_valid_doc_id(tenant_id))
    ):
        return None

    root = documents_dir("uploads", tenant_id)
    target = contained_path(root / f"{doc_id}.txt", root)
    return target if target is not None and _write_document_file(target, text) else None


def _write_document_file(target: Path, text: str) -> bool:
    tmp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, suffix=".tmp", delete=False
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(text)
        os.replace(tmp_path, target)
    except (OSError, UnicodeError):
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        return False
    return True


def document_text_from_trace(trace: Trace) -> str:
    """Recover the source text from a trace's own intake span.

    The intake span records the normalized text the pipeline actually saw, so a
    trace whose document file is gone (an upload on an ephemeral disk, an eval
    case from before uploads were persisted) is still analyzable.
    """
    for span in trace.spans:
        if span.step_name != "intake":
            continue
        try:
            payload = json.loads(span.output_json or "{}")
        except ValueError:
            return ""
        if isinstance(payload, dict):
            cleaned = payload.get("cleaned_text")
            if isinstance(cleaned, str):
                return cleaned
        return ""
    return ""


def resolve_document_text(trace: Trace) -> str:
    """Resolve the exact revision or captured intake of this trace."""
    captured = document_text_from_trace(trace)
    if trace.document_revision_id is not None:
        revision = read_document_revision(
            trace.document_id, trace.document_revision_id, trace.tenant_id
        )
        return revision or captured
    return captured or read_document(trace.document_id, trace.tenant_id) or ""


__all__ = [
    "DOC_ID_PATTERN",
    "DOC_ID_REGEX",
    "contained_path",
    "document_text_from_trace",
    "documents_dir",
    "has_dataset_document",
    "is_valid_doc_id",
    "persist_document_revision",
    "read_dataset_document",
    "read_document",
    "read_document_revision",
    "resolve_document_text",
    "safe_document_path",
    "store_document",
]
