"""SQLite storage implementation — per-trace JSON payloads plus a SQLite index.

Split rationale: full span payloads live in git-friendly, inspectable JSON
files; SQLite holds the index and the relational tables for flags, diagnoses,
eval cases, and eval runs. Owns atomic writes and the consistency story between
file and index.
"""

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from forensics.migrations import migrate
from forensics.models import (
    APIKey,
    ChatAttempt,
    ChatCase,
    Diagnosis,
    EvalCase,
    EvalResult,
    EvalRun,
    Flag,
    PromptTemplate,
    SourceCheckRecord,
    Tenant,
    Trace,
    TraceStatus,
)
from forensics.storage_base import StorageBase


def _default_traces_dir() -> Path:
    from forensics.config import get_operational_settings

    try:
        return get_operational_settings().traces_dir
    except Exception:
        return Path("data/traces")


def _default_db_path() -> Path:
    from forensics.config import get_operational_settings

    try:
        return get_operational_settings().db_path
    except Exception:
        return Path("data/forensics.db")


def _row_to_api_key(row: dict[str, Any]) -> APIKey:
    """Decode an `api_keys` row into a model, expanding `scopes`.

    `scopes` is a comma-separated string on disk (SQLite has no array type) and
    a list on the model. A row written before scopes existed has `'*'`, which is
    exactly the "full access" it had in practice.
    """
    raw = row.get("scopes")
    if isinstance(raw, str):
        row = {**row, "scopes": [part for part in raw.split(",") if part]}
    elif raw is None:
        row = {**row, "scopes": ["*"]}
    return APIKey.model_validate(row)


class Storage(StorageBase):
    """SQLite storage for traces (JSON + SQLite) and relational data (SQLite)."""

    def __init__(
        self,
        traces_dir: Path | None = None,
        db_path: Path | None = None,
    ):
        self.traces_dir = traces_dir or _default_traces_dir()
        self.db_path = db_path or _default_db_path()
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def close(self) -> None:
        """Close any open connections (no-op for SQLite as connections are per-operation)."""
        pass

    def _init_schema(self) -> None:
        """Initialize all database tables."""
        with self._conn() as conn:
            # Traces and spans (from tracing module)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    total_latency_ms INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    total_cost_usd REAL DEFAULT 0.0,
                    pipeline_version TEXT,
                    schema_version INTEGER DEFAULT 1,
                    tenant_id TEXT NOT NULL DEFAULT 'default'
                )
            """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS spans (
                    span_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    step_name TEXT NOT NULL,
                    parent_span_id TEXT,
                    model_id TEXT,
                    provider TEXT,
                    latency_ms INTEGER DEFAULT 0,
                    status TEXT,
                    error TEXT,
                    started_at TEXT,
                    ended_at TEXT,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY (trace_id) REFERENCES traces(trace_id)
                )
            """
            )

            # Flags table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS flags (
                    flag_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    user_id TEXT DEFAULT 'anonymous',
                    note TEXT,
                    created_at TEXT NOT NULL,
                    diagnosis_id TEXT,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY (trace_id) REFERENCES traces(trace_id)
                )
            """
            )

            # Diagnoses table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS diagnoses (
                    diagnosis_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    root_cause_step TEXT NOT NULL,
                    category TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    evidence_chain TEXT NOT NULL,
                    step_scores TEXT NOT NULL,
                    analyzer_version TEXT,
                    model_id TEXT,
                    provider TEXT,
                    created_at TEXT NOT NULL,
                    confirmed BOOLEAN DEFAULT 0,
                    overridden BOOLEAN DEFAULT 0,
                    override_category TEXT,
                    override_step TEXT,
                    override_reason TEXT,
                    judge_analysis TEXT,
                    analyzer_fallback BOOLEAN DEFAULT 0,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY (trace_id) REFERENCES traces(trace_id)
                )
            """
            )

            # Eval cases table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_cases (
                    case_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    failing_step TEXT NOT NULL,
                    bad_output TEXT NOT NULL,
                    corrected_output TEXT NOT NULL,
                    category TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    pipeline_version TEXT,
                    prompt_version TEXT,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY (trace_id) REFERENCES traces(trace_id)
                )
            """
            )

            # Eval runs table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_runs (
                    run_id TEXT PRIMARY KEY,
                    pipeline_version TEXT NOT NULL,
                    prompt_versions TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    total_cases INTEGER DEFAULT 0,
                    passed_count INTEGER DEFAULT 0,
                    failed_count INTEGER DEFAULT 0,
                    errored_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    tenant_id TEXT NOT NULL DEFAULT 'default'
                )
            """
            )

            # Eval results table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_results (
                    result_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    step_name TEXT NOT NULL,
                    score REAL NOT NULL,
                    fixed BOOLEAN NOT NULL,
                    details TEXT,
                    evaluated_at TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY (run_id) REFERENCES eval_runs(run_id),
                    FOREIGN KEY (case_id) REFERENCES eval_cases(case_id)
                )
            """
            )

            # Indexes
            conn.execute("CREATE INDEX IF NOT EXISTS idx_spans_trace_id ON spans(trace_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_traces_document_id ON traces(document_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_traces_status ON traces(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_flags_trace_id ON flags(trace_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_diagnoses_trace_id ON diagnoses(trace_id)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_cases_trace_id ON eval_cases(trace_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_results_run_id ON eval_results(run_id)"
            )

            # Prompt templates table (spec 09)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS prompt_templates (
                    name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    template_text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    PRIMARY KEY (name, version),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_prompt_templates_name ON prompt_templates(name)"
            )

            # Chat reviews (browser extension). User-supplied evidence, so the
            # tenant is part of the key: two workspaces may legitimately hold
            # the same client-generated case ID without colliding.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_cases (
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    case_id TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    rule_engine_version INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    reply TEXT NOT NULL,
                    reference TEXT,
                    rules TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    note TEXT,
                    redactions TEXT NOT NULL DEFAULT '[]',
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, case_id),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_attempts (
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    attempt_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    reply TEXT NOT NULL,
                    prompt TEXT,
                    same_prompt INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL,
                    redactions TEXT NOT NULL DEFAULT '[]',
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, attempt_id),
                    FOREIGN KEY (tenant_id, case_id)
                        REFERENCES chat_cases(tenant_id, case_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_cases_tenant_created "
                "ON chat_cases(tenant_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_attempts_case "
                "ON chat_attempts(tenant_id, case_id, created_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_checks (
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    check_id TEXT NOT NULL,
                    case_id TEXT,
                    policy_version TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    requested_as_of TEXT NOT NULL,
                    expires_at TEXT,
                    report_json TEXT NOT NULL,
                    redactions TEXT NOT NULL DEFAULT '[]',
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, check_id),
                    FOREIGN KEY (tenant_id) REFERENCES tenants(tenant_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_checks_tenant_created "
                "ON source_checks(tenant_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_checks_case "
                "ON source_checks(tenant_id, case_id, checked_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_checks_expires ON source_checks(expires_at)"
            )

            conn.commit()

        # Close the gap for a database created before multi-tenancy (or by
        # `tracing.init_db`, which only knows about traces and spans).
        with self._conn() as conn:
            migrate(conn)
            # Ensure the default tenant exists so tenant-scoped tables (e.g.
            # prompt_templates) have a parent row to reference.
            conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, name, created_at, active) "
                "VALUES ('default', 'default', datetime('now'), 1)"
            )

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        """Get a database connection with WAL mode."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        # Wait for a writer instead of failing immediately with "database is
        # locked": the API, the worker, and the scheduler share one file.
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- Trace operations ---

    def save_trace(self, trace: Trace) -> Path:
        """Save trace: finalize status/totals, then write JSON + SQLite.

        Routed through `finalize_trace` so a trace saved here carries the same
        derived status and token/cost totals as one saved by the CLI. Writing
        JSON and SQLite directly would silently leave those fields at defaults.
        """
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT tenant_id FROM traces WHERE trace_id = ?", (trace.trace_id,)
            ).fetchone()
        if existing is not None and existing[0] != trace.tenant_id:
            raise ValueError(f"trace_id {trace.trace_id!r} already belongs to another tenant")

        from forensics.tracing import finalize_trace

        finalize_trace(trace, traces_dir=self.traces_dir, db_path=self.db_path)

        # Archive the prompt templates referenced by this trace's spans, one row
        # per (name, version). Idempotent: re-saving the same template is a no-op.
        # The version is the SHA-256 of the rendered template text, so the same
        # template revision reuses one row. `intake` is deterministic (no LLM
        # prompt), so it carries no template and is skipped.
        import hashlib

        seen: set[tuple[str, str]] = set()
        for span in trace.spans:
            name = span.prompt_template
            if not name or name == "intake":
                continue
            key = (name, span.prompt)
            if key in seen:
                continue
            seen.add(key)
            version = hashlib.sha256(span.prompt.encode()).hexdigest()
            self.save_prompt_template(
                PromptTemplate(
                    name=name,
                    version=version,
                    template_text=span.prompt,
                    created_at=trace.created_at,
                    tenant_id=trace.tenant_id,
                )
            )

        return self.traces_dir / f"{trace.trace_id}.json"

    def load_trace(self, trace_id: str) -> Trace | None:
        """Load trace from JSON file.

        The id comes from a URL path, so it is resolved and contained before it
        becomes a filename: `../..%2Fetc%2Fpasswd` must not read outside
        `traces_dir`. The index lookup in `get_trace` already restricts which
        ids exist, but a filesystem read should not rely on that.
        """
        from forensics.documents import contained_path

        json_path = contained_path(self.traces_dir / f"{trace_id}.json", self.traces_dir)
        if json_path is None or not json_path.exists():
            return None
        import json

        with open(json_path) as f:
            data = json.load(f)
        return Trace.model_validate(data)

    def list_traces(
        self,
        status: TraceStatus | None = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: str | None = None,
    ) -> list[Trace]:
        """List traces from SQLite index.

        `tenant_id=None` means "no filter" — that is what dev mode (auth
        disabled) and the CLI operators want. When a tenant is given the filter
        is applied in SQL, not in Python, so `limit`/`offset` stay meaningful.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if status:
            clauses.append("status = ?")
            params.append(status.value)

        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT trace_id FROM traces{where} ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()

        traces = []
        for (trace_id,) in rows:
            trace = self.load_trace(trace_id)
            if trace:
                traces.append(trace)
        return traces

    def get_trace(self, trace_id: str, tenant_id: str | None = None) -> Trace | None:
        """Get a single trace by ID, optionally scoped to one tenant.

        The tenant check reads the SQLite index rather than the JSON payload,
        because the index is the authority on ownership and a trace whose JSON
        file exists but whose index row is gone must not be served to anyone.
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT tenant_id FROM traces WHERE trace_id = ?", (trace_id,)
            ).fetchone()
        if row is None:
            return None
        if tenant_id is not None and row[0] != tenant_id:
            return None
        return self.load_trace(trace_id)

    def latest_root_cause_steps(
        self, trace_ids: list[str], tenant_id: str | None = None
    ) -> dict[str, str]:
        """`trace_id -> root_cause_step` for the latest diagnosis of each trace.

        One query for a whole listing: the alternative (one diagnosis lookup per
        trace) turns listing 100 traces into 101 round trips, and the sidebar
        needs the verdict for every row to tell a semantic failure from a clean
        run.
        """
        if not trace_ids:
            return {}

        placeholders = ",".join("?" for _ in trace_ids)
        sql = (
            "SELECT trace_id, "
            "COALESCE(NULLIF(override_step, ''), root_cause_step) AS root_cause_step, "
            "created_at FROM diagnoses "
            f"WHERE trace_id IN ({placeholders})"
        )
        params: list[Any] = list(trace_ids)
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        # Newest first, so the first row seen per trace is the current verdict.
        sql += " ORDER BY created_at DESC"

        verdicts: dict[str, str] = {}
        with self._conn() as conn:
            for trace_id, root_cause_step, _created_at in conn.execute(sql, params):
                verdicts.setdefault(trace_id, root_cause_step)
        return verdicts

    # --- Flag operations ---

    def create_flag(self, flag: Flag) -> Flag:
        """Create a new flag.

        A flag note is free text typed by a human and can contain the very PII
        the trace was scrubbed of, so it is redacted at this write boundary like
        every other payload column.
        """
        from forensics.pii import create_redactor_from_settings

        redactor = create_redactor_from_settings()
        if redactor.enabled and flag.note:
            flag.note, _ = redactor.redact(flag.note)

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO flags
                (flag_id, trace_id, user_id, note, created_at, diagnosis_id, tenant_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    flag.flag_id,
                    flag.trace_id,
                    flag.user_id,
                    flag.note,
                    flag.created_at.isoformat(),
                    flag.diagnosis_id,
                    flag.tenant_id,
                ),
            )
        return flag

    def get_flag(self, flag_id: str, tenant_id: str | None = None) -> Flag | None:
        """Get a flag by ID."""
        sql = "SELECT * FROM flags WHERE flag_id = ?"
        params: list[Any] = [flag_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            return Flag.model_validate(dict(zip(cols, row, strict=False)))

    def list_flags_for_trace(self, trace_id: str, tenant_id: str | None = None) -> list[Flag]:
        """List all flags for a trace."""
        sql = "SELECT * FROM flags WHERE trace_id = ?"
        params: list[Any] = [trace_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at DESC"
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [Flag.model_validate(dict(zip(cols, r, strict=False))) for r in rows]

    # --- Diagnosis operations ---

    def create_diagnosis(self, diagnosis: Diagnosis) -> Diagnosis:
        """Create a new diagnosis.

        Analyzer evidence can quote the document and span payloads verbatim, so
        it is redacted here — the same boundary that redacts the trace — before
        it is written.
        """
        import json

        from forensics.pii import redact_diagnosis

        redact_diagnosis(diagnosis)

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO diagnoses
                (diagnosis_id, trace_id, root_cause_step, category, confidence,
                 evidence_chain, step_scores, analyzer_version, model_id, provider,
                 created_at, confirmed, overridden, override_category, override_step,
                 override_reason,
                 judge_analysis, analyzer_fallback, tenant_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    diagnosis.diagnosis_id,
                    diagnosis.trace_id,
                    diagnosis.root_cause_step,
                    diagnosis.category.value,
                    diagnosis.confidence,
                    json.dumps(diagnosis.evidence_chain),
                    json.dumps([s.model_dump() for s in diagnosis.step_scores]),
                    diagnosis.analyzer_version,
                    diagnosis.model_id,
                    diagnosis.provider,
                    diagnosis.created_at.isoformat(),
                    int(diagnosis.confirmed),
                    int(diagnosis.overridden),
                    diagnosis.override_category.value if diagnosis.override_category else None,
                    diagnosis.override_step,
                    diagnosis.override_reason,
                    (
                        json.dumps(diagnosis.judge_analysis.model_dump(mode="json"))
                        if diagnosis.judge_analysis is not None
                        else None
                    ),
                    int(diagnosis.analyzer_fallback),
                    diagnosis.tenant_id,
                ),
            )
        return diagnosis

    def _load_diagnosis_row(self, row: Any, cols: list[str]) -> Diagnosis:
        import json

        from forensics.models import StepScore

        data = dict(zip(cols, row, strict=False))
        data["evidence_chain"] = json.loads(data["evidence_chain"] or "[]")
        data["step_scores"] = json.loads(data["step_scores"] or "[]")
        data["step_scores"] = [StepScore.model_validate(s) for s in data["step_scores"]]
        # The judge verdict is stored as JSON; a row written before the column
        # existed yields None, which `Diagnosis` treats as "judge did not run".
        raw_judge = data.get("judge_analysis")
        data["judge_analysis"] = json.loads(raw_judge) if raw_judge else None
        return Diagnosis.model_validate(data)

    def get_diagnosis(self, diagnosis_id: str, tenant_id: str | None = None) -> Diagnosis | None:
        """Get a diagnosis by ID."""
        sql = "SELECT * FROM diagnoses WHERE diagnosis_id = ?"
        params: list[Any] = [diagnosis_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_diagnosis_row(row, [d[0] for d in cursor.description])

    def get_diagnosis_for_trace(
        self, trace_id: str, tenant_id: str | None = None
    ) -> Diagnosis | None:
        """Get the diagnosis for a trace (latest)."""
        sql = "SELECT * FROM diagnoses WHERE trace_id = ?"
        params: list[Any] = [trace_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at DESC LIMIT 1"
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_diagnosis_row(row, [d[0] for d in cursor.description])

    def update_diagnosis_confirmation(
        self,
        diagnosis_id: str,
        confirmed: bool,
        overridden: bool = False,
        override_category: str | None = None,
        override_reason: str | None = None,
        override_step: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Update diagnosis confirmation status.

        `override_reason` is human-authored free text and is redacted here for
        the same reason `create_flag` redacts a note: the initial diagnosis was
        scrubbed by `create_diagnosis`, and this later UPDATE used to write the
        reason straight back into SQLite unscrubbed.
        """
        from forensics.pii import create_redactor_from_settings

        if override_reason:
            redactor = create_redactor_from_settings()
            if redactor.enabled:
                override_reason, _ = redactor.redact(override_reason)

        sql = """
            UPDATE diagnoses
            SET confirmed = ?,
                overridden = CASE WHEN ? THEN 1 ELSE overridden END,
                override_category = COALESCE(?, override_category),
                override_reason = COALESCE(?, override_reason),
                override_step = COALESCE(?, override_step)
            WHERE diagnosis_id = ?
        """
        params: list[Any] = [
            int(confirmed),
            int(overridden),
            override_category,
            override_reason,
            override_step,
            diagnosis_id,
        ]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)

        with self._conn() as conn:
            conn.execute(sql, params)

    # --- Prompt template operations ---

    def save_prompt_template(self, template: PromptTemplate) -> None:
        """Insert or update a prompt template by (name, version).

        Idempotent: re-saving the same name + version is a no-op.
        """
        from forensics.pii import create_redactor_from_settings

        text_to_save = template.template_text
        redactor = create_redactor_from_settings()
        if redactor.enabled and text_to_save:
            text_to_save, _ = redactor.redact(text_to_save)

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO prompt_templates
                (name, version, template_text, created_at, tenant_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(name, version) DO UPDATE SET
                    template_text = excluded.template_text,
                    created_at = excluded.created_at
                WHERE prompt_templates.tenant_id = excluded.tenant_id
                """,
                (
                    template.name,
                    template.version,
                    text_to_save,
                    template.created_at.isoformat(),
                    template.tenant_id,
                ),
            )

    def get_prompt_template(
        self, name: str, version: str, tenant_id: str | None = None
    ) -> PromptTemplate | None:
        """Get one prompt template by name and content hash."""
        sql = "SELECT * FROM prompt_templates WHERE name = ? AND version = ?"
        params: list[Any] = [name, version]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            return PromptTemplate.model_validate(dict(zip(cols, row, strict=False)))

    def list_prompt_templates(self, tenant_id: str | None = None) -> list[PromptTemplate]:
        """List every archived prompt template."""
        sql = "SELECT * FROM prompt_templates"
        params: list[Any] = []
        if tenant_id is not None:
            sql += " WHERE tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY name, version"
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [PromptTemplate.model_validate(dict(zip(cols, r, strict=False))) for r in rows]

    # --- Eval Case operations ---

    def find_eval_case(
        self, trace_id: str, failing_step: str, tenant_id: str | None = None
    ) -> EvalCase | None:
        """The case already covering `(trace, step)`, if any.

        `(trace_id, failing_step, tenant_id)` is the natural key of an eval case
        — "this step is wrong on this trace" — and is unique in the schema
        (`migrations.idx_eval_cases_unique`).
        """
        sql = "SELECT * FROM eval_cases WHERE trace_id = ? AND failing_step = ?"
        params: list[Any] = [trace_id, failing_step]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        sql += " LIMIT 1"
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_eval_case_row(row, [d[0] for d in cursor.description])

    def create_eval_case(self, case: EvalCase) -> EvalCase:
        """Create a new eval case, or return the one already covering this step.

        Idempotent on `(trace_id, failing_step, tenant_id)`, which the unique
        index enforces. Confirming a diagnosis or re-running `eval-cases` used to
        insert a fresh copy every time, so the suite grew without bound and its
        accuracy was measured over duplicates of the same failure.
        """
        import json

        from forensics.pii import create_redactor_from_settings

        existing = self.find_eval_case(case.trace_id, case.failing_step, case.tenant_id)
        if existing is not None:
            return existing

        # Eval cases carry the failing model output and a derived correction —
        # both copied from the trace — so they land under a different table with
        # the same sensitive content. Scrub them at this boundary too, or
        # enabling redaction still left the payloads in plaintext here.
        bad_output = case.bad_output
        corrected_output = case.corrected_output
        redactor = create_redactor_from_settings()
        if redactor.enabled:
            bad_output, _ = redactor.redact_json(bad_output)
            corrected_output, _ = redactor.redact_json(corrected_output)

        try:
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO eval_cases
                    (case_id, trace_id, failing_step, bad_output, corrected_output,
                     category, created_at, pipeline_version, prompt_version, tenant_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        case.case_id,
                        case.trace_id,
                        case.failing_step,
                        json.dumps(bad_output),
                        json.dumps(corrected_output),
                        case.category.value,
                        case.created_at.isoformat(),
                        case.pipeline_version,
                        case.prompt_version,
                        case.tenant_id,
                    ),
                )
        except sqlite3.IntegrityError:
            # A concurrent writer may win the race on the unique index; in that
            # case the row already exists and is the one to return. Any other
            # integrity failure (a missing parent trace, say) is a real error
            # and must not be swallowed into "here is your unpersisted object".
            existing = self.find_eval_case(case.trace_id, case.failing_step, case.tenant_id)
            if existing is None:
                raise
            return existing

        return self.find_eval_case(case.trace_id, case.failing_step, case.tenant_id) or case

    @staticmethod
    def _load_eval_case_row(row: Any, cols: list[str]) -> EvalCase:
        import json

        data = dict(zip(cols, row, strict=False))
        data["bad_output"] = json.loads(data["bad_output"])
        data["corrected_output"] = json.loads(data["corrected_output"])
        return EvalCase.model_validate(data)

    def get_eval_case(self, case_id: str, tenant_id: str | None = None) -> EvalCase | None:
        """Get an eval case by ID."""
        sql = "SELECT * FROM eval_cases WHERE case_id = ?"
        params: list[Any] = [case_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_eval_case_row(row, [d[0] for d in cursor.description])

    def list_eval_cases(
        self, limit: int = 100, offset: int = 0, tenant_id: str | None = None
    ) -> list[EvalCase]:
        """List all eval cases."""
        sql = "SELECT * FROM eval_cases"
        params: list[Any] = []
        if tenant_id is not None:
            sql += " WHERE tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._load_eval_case_row(row, cols) for row in rows]

    # --- Eval Run operations ---

    def create_eval_run(self, run: EvalRun) -> EvalRun:
        """Create a new eval run."""
        import json

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO eval_runs
                (run_id, pipeline_version, prompt_versions, started_at, completed_at,
                 total_cases, passed_count, failed_count, tenant_id, errored_count, error_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    run.run_id,
                    run.pipeline_version,
                    json.dumps(run.prompt_versions),
                    run.started_at.isoformat(),
                    run.completed_at.isoformat() if run.completed_at else None,
                    run.total_cases,
                    run.passed_count,
                    run.failed_count,
                    run.tenant_id,
                    run.errored_count,
                    run.error_code,
                ),
            )
        return run

    def update_eval_run(
        self,
        run_id: str,
        completed_at: datetime | None = None,
        passed_count: int | None = None,
        failed_count: int | None = None,
        total_cases: int | None = None,
        tenant_id: str | None = None,
        *,
        errored_count: int | None = None,
        error_code: str | None = None,
    ) -> None:
        """Update eval run completion status."""
        if completed_at is None:
            completed_at = datetime.now(UTC)
        # Store an ISO string, not a datetime object: sqlite3's default
        # datetime adapter is deprecated and removed in Python 3.14.
        completed_iso = (
            completed_at.isoformat() if isinstance(completed_at, datetime) else str(completed_at)
        )

        with self._conn() as conn:
            updates = ["completed_at = ?", "error_code = ?"]
            params: list[Any] = [completed_iso, error_code]
            if total_cases is not None:
                updates.append("total_cases = ?")
                params.append(total_cases)
            if passed_count is not None:
                updates.append("passed_count = ?")
                params.append(passed_count)
            if failed_count is not None:
                updates.append("failed_count = ?")
                params.append(failed_count)
            if errored_count is not None:
                updates.append("errored_count = ?")
                params.append(errored_count)
            where = "WHERE run_id = ?"
            params.append(run_id)
            if tenant_id is not None:
                where += " AND tenant_id = ?"
                params.append(tenant_id)
            conn.execute(f"UPDATE eval_runs SET {', '.join(updates)} {where}", params)

    @staticmethod
    def _load_eval_run_row(row: Any, cols: list[str]) -> EvalRun:
        import json

        data = dict(zip(cols, row, strict=False))
        # The table stores NULL (not "") for an incomplete run; loading
        # "" back failed datetime validation on EvalRun.
        data["prompt_versions"] = json.loads(data["prompt_versions"] or "{}")
        return EvalRun.model_validate(data)

    def get_eval_run(self, run_id: str, tenant_id: str | None = None) -> EvalRun | None:
        """Get an eval run by ID."""
        sql = "SELECT * FROM eval_runs WHERE run_id = ?"
        params: list[Any] = [run_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_eval_run_row(row, [d[0] for d in cursor.description])

    def list_eval_runs(
        self, limit: int = 100, offset: int = 0, tenant_id: str | None = None
    ) -> list[EvalRun]:
        """List all eval runs."""
        sql = "SELECT * FROM eval_runs"
        params: list[Any] = []
        if tenant_id is not None:
            sql += " WHERE tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._load_eval_run_row(row, cols) for row in rows]

    # --- Eval Result operations ---

    def create_eval_result(self, result: EvalResult) -> EvalResult:
        """Create a new eval result."""
        import json

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO eval_results
                (result_id, run_id, case_id, step_name, score, fixed, details, evaluated_at,
                 tenant_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    result.result_id,
                    result.run_id,
                    result.case_id,
                    result.step_name,
                    result.score,
                    int(result.fixed),
                    json.dumps(result.details),
                    result.evaluated_at.isoformat(),
                    result.tenant_id,
                ),
            )
        return result

    def get_eval_results_for_run(
        self, run_id: str, tenant_id: str | None = None
    ) -> list[EvalResult]:
        """Get all eval results for a run."""
        import json

        sql = "SELECT * FROM eval_results WHERE run_id = ?"
        params: list[Any] = [run_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            results = []
            for row in rows:
                data = dict(zip(cols, row, strict=False))
                data["details"] = json.loads(data["details"] or "{}")
                results.append(EvalResult.model_validate(data))
            return results

    # --- Tenant operations ---

    def create_tenant(self, tenant: Tenant, *, ignore_existing: bool = False) -> None:
        """Insert a tenant, optionally leaving an existing row untouched."""
        verb = "INSERT OR IGNORE" if ignore_existing else "INSERT"
        with self._conn() as conn:
            conn.execute(
                f"{verb} INTO tenants (tenant_id, name, created_at, active) VALUES (?, ?, ?, ?)",
                (
                    tenant.tenant_id,
                    tenant.name,
                    tenant.created_at.isoformat(),
                    int(tenant.active),
                ),
            )

    def get_tenant(self, tenant_id: str, *, active_only: bool = True) -> Tenant | None:
        """Fetch one tenant; inactive tenants are hidden unless `active_only=False`."""
        sql = "SELECT * FROM tenants WHERE tenant_id = ?"
        if active_only:
            sql += " AND active = 1"
        with self._conn() as conn:
            cursor = conn.execute(sql, (tenant_id,))
            row = cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            return Tenant.model_validate(dict(zip(cols, row, strict=False)))

    def list_tenants(self) -> list[Tenant]:
        """List every tenant, active or not."""
        with self._conn() as conn:
            cursor = conn.execute("SELECT * FROM tenants ORDER BY created_at")
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [Tenant.model_validate(dict(zip(cols, r, strict=False))) for r in rows]

    def set_tenant_active(self, tenant_id: str, active: bool) -> bool:
        """Activate or deactivate a tenant. False when it does not exist."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE tenants SET active = ? WHERE tenant_id = ?",
                (int(active), tenant_id),
            )
            return cursor.rowcount > 0

    # --- API key operations ---

    def create_api_key(self, key: APIKey) -> None:
        """Store a key record (hash only, never the plaintext)."""
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO api_keys (
                    key_id, tenant_id, key_hash, prefix, scopes, name, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key.key_id,
                    key.tenant_id,
                    key.key_hash,
                    key.prefix,
                    ",".join(key.scopes),
                    key.name,
                    key.created_at.isoformat(),
                    key.expires_at.isoformat() if key.expires_at else None,
                ),
            )

    def list_api_keys_by_prefix(self, prefix: str) -> list[APIKey]:
        """Every un-revoked key sharing `prefix`."""
        with self._conn() as conn:
            cursor = conn.execute(
                "SELECT * FROM api_keys WHERE prefix = ? AND revoked_at IS NULL",
                (prefix,),
            )
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [_row_to_api_key(dict(zip(cols, r, strict=False))) for r in rows]

    def touch_api_key(self, key_id: str, used_at: datetime) -> None:
        """Record a successful authentication."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE key_id = ?",
                (used_at.isoformat(), key_id),
            )

    def list_api_keys(self, tenant_id: str) -> list[APIKey]:
        """List a tenant's keys, including revoked ones."""
        with self._conn() as conn:
            cursor = conn.execute(
                "SELECT * FROM api_keys WHERE tenant_id = ? ORDER BY created_at",
                (tenant_id,),
            )
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [_row_to_api_key(dict(zip(cols, r, strict=False))) for r in rows]

    def get_api_key(self, key_id: str) -> APIKey | None:
        """Fetch one key record by ID."""
        with self._conn() as conn:
            cursor = conn.execute("SELECT * FROM api_keys WHERE key_id = ?", (key_id,))
            row = cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            return _row_to_api_key(dict(zip(cols, row, strict=False)))

    def revoke_api_key(self, key_id: str, revoked_at: datetime) -> bool:
        """Revoke a key. False when it does not exist or was already revoked."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                (revoked_at.isoformat(), key_id),
            )
            return cursor.rowcount > 0

    # --- Chat review operations ---

    @staticmethod
    def _load_chat_case_row(row: Any, cols: list[str]) -> ChatCase:
        data = dict(zip(cols, row, strict=False))
        data.pop("fingerprint", None)
        data["rules"] = json.loads(data["rules"])
        data["redactions"] = json.loads(data["redactions"])
        return ChatCase.model_validate(data)

    @staticmethod
    def _load_chat_attempt_row(row: Any, cols: list[str]) -> ChatAttempt:
        data = dict(zip(cols, row, strict=False))
        data.pop("fingerprint", None)
        data["redactions"] = json.loads(data["redactions"])
        data["same_prompt"] = bool(data["same_prompt"])
        return ChatAttempt.model_validate(data)

    def create_chat_case(self, case: ChatCase) -> ChatCase:
        """Store a reviewed case, or return the identical one already stored.

        Content is redacted here, at the storage boundary, so a case can never
        reach the table in plaintext just because a caller forgot to scrub it.
        The fingerprint is taken *after* redaction, which is what makes a retry
        of the same request compare equal.
        """
        from forensics.chat_reviews import (
            ChatCaseConflictError,
            chat_case_fingerprint,
            redact_chat_case,
        )

        saved = redact_chat_case(case)
        fingerprint = chat_case_fingerprint(saved)
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT fingerprint FROM chat_cases WHERE tenant_id = ? AND case_id = ?",
                (saved.tenant_id, saved.case_id),
            ).fetchone()
            if existing is not None:
                if existing[0] == fingerprint:
                    stored = self.get_chat_case(saved.case_id, saved.tenant_id)
                    if stored is not None:
                        return stored
                raise ChatCaseConflictError(
                    f"chat case {saved.case_id!r} already exists with different content"
                )
            conn.execute(
                """
                INSERT INTO chat_cases
                (tenant_id, case_id, schema_version, rule_engine_version, source,
                 prompt, reply, reference, rules, disposition, note, redactions,
                 fingerprint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    saved.tenant_id,
                    saved.case_id,
                    saved.schema_version,
                    saved.rule_engine_version,
                    saved.source.value,
                    saved.prompt,
                    saved.reply,
                    saved.reference,
                    json.dumps([rule.model_dump(mode="json") for rule in saved.rules]),
                    saved.disposition.value,
                    saved.note,
                    json.dumps([item.model_dump(mode="json") for item in saved.redactions]),
                    fingerprint,
                    saved.created_at.isoformat(),
                ),
            )
        return saved

    def get_chat_case(self, case_id: str, tenant_id: str | None = None) -> ChatCase | None:
        sql = "SELECT * FROM chat_cases WHERE case_id = ?"
        params: list[Any] = [case_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_chat_case_row(row, [d[0] for d in cursor.description])

    def list_chat_cases(
        self, limit: int = 50, offset: int = 0, tenant_id: str | None = None
    ) -> list[ChatCase]:
        sql = "SELECT * FROM chat_cases"
        params: list[Any] = []
        if tenant_id is not None:
            sql += " WHERE tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at DESC, case_id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._load_chat_case_row(row, cols) for row in rows]

    def delete_chat_case(self, case_id: str, tenant_id: str | None = None) -> bool:
        """Delete a case and its attempts in one transaction."""
        sql = "DELETE FROM chat_cases WHERE case_id = ?"
        params: list[Any] = [case_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            # Explicit child delete keeps the behaviour identical on a database
            # created before the ON DELETE CASCADE was declared.
            attempt_sql = "DELETE FROM chat_attempts WHERE case_id = ?"
            attempt_params: list[Any] = [case_id]
            if tenant_id is not None:
                attempt_sql += " AND tenant_id = ?"
                attempt_params.append(tenant_id)
            conn.execute(attempt_sql, attempt_params)
            # Remove any source-check reports explicitly attached to this case.
            sc_sql = "DELETE FROM source_checks WHERE case_id = ?"
            sc_params: list[Any] = [case_id]
            if tenant_id is not None:
                sc_sql += " AND tenant_id = ?"
                sc_params.append(tenant_id)
            conn.execute(sc_sql, sc_params)
            cursor = conn.execute(sql, params)
            return cursor.rowcount > 0

    def create_chat_attempt(self, attempt: ChatAttempt) -> ChatAttempt:
        from forensics.chat_reviews import (
            ChatCaseConflictError,
            chat_attempt_fingerprint,
            redact_chat_attempt,
        )

        saved = redact_chat_attempt(attempt)
        fingerprint = chat_attempt_fingerprint(saved)
        with self._conn() as conn:
            parent = conn.execute(
                "SELECT 1 FROM chat_cases WHERE tenant_id = ? AND case_id = ?",
                (saved.tenant_id, saved.case_id),
            ).fetchone()
            if parent is None:
                raise ChatCaseConflictError(f"chat case {saved.case_id!r} does not exist")
            existing = conn.execute(
                "SELECT fingerprint FROM chat_attempts WHERE tenant_id = ? AND attempt_id = ?",
                (saved.tenant_id, saved.attempt_id),
            ).fetchone()
            if existing is not None:
                if existing[0] == fingerprint:
                    return self._get_chat_attempt(saved.attempt_id, saved.tenant_id) or saved
                raise ChatCaseConflictError(
                    f"chat attempt {saved.attempt_id!r} already exists with different content"
                )
            conn.execute(
                """
                INSERT INTO chat_attempts
                (tenant_id, attempt_id, case_id, reply, prompt, same_prompt, source,
                 redactions, fingerprint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    saved.tenant_id,
                    saved.attempt_id,
                    saved.case_id,
                    saved.reply,
                    saved.prompt,
                    1 if saved.same_prompt else 0,
                    saved.source.value,
                    json.dumps([item.model_dump(mode="json") for item in saved.redactions]),
                    fingerprint,
                    saved.created_at.isoformat(),
                ),
            )
        return saved

    def _get_chat_attempt(
        self, attempt_id: str, tenant_id: str | None = None
    ) -> ChatAttempt | None:
        sql = "SELECT * FROM chat_attempts WHERE attempt_id = ?"
        params: list[Any] = [attempt_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_chat_attempt_row(row, [d[0] for d in cursor.description])

    def list_chat_attempts(self, case_id: str, tenant_id: str | None = None) -> list[ChatAttempt]:
        sql = "SELECT * FROM chat_attempts WHERE case_id = ?"
        params: list[Any] = [case_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at, attempt_id"
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._load_chat_attempt_row(row, cols) for row in rows]

    # --- Source check report history operations ---

    @staticmethod
    def _load_source_check_row(row: Any, cols: list[str]) -> SourceCheckRecord:
        data = dict(zip(cols, row, strict=False))
        data.pop("fingerprint", None)
        data["report_json"] = json.loads(data["report_json"])
        data["redactions"] = json.loads(data["redactions"])
        return SourceCheckRecord.model_validate(data)

    @staticmethod
    def _utc_iso(value: datetime) -> str:
        """Normalize a timestamp to UTC ISO-8601 for correct SQLite lexicographical ordering."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC).isoformat()
        return value.astimezone(UTC).isoformat()

    def save_source_check(self, record: SourceCheckRecord) -> SourceCheckRecord:
        from forensics.chat_reviews import (
            ChatCaseConflictError,
            redact_source_check_record,
            source_check_fingerprint,
        )

        saved = redact_source_check_record(record)
        fingerprint = source_check_fingerprint(saved)
        with self._conn() as conn:
            if saved.case_id is not None:
                parent = conn.execute(
                    "SELECT 1 FROM chat_cases WHERE tenant_id = ? AND case_id = ?",
                    (saved.tenant_id, saved.case_id),
                ).fetchone()
                if parent is None:
                    raise ChatCaseConflictError(f"chat case {saved.case_id!r} does not exist")
            cursor = conn.execute(
                "SELECT * FROM source_checks WHERE tenant_id = ? AND check_id = ?",
                (saved.tenant_id, saved.check_id),
            )
            existing = cursor.fetchone()
            if existing is not None:
                cols = [d[0] for d in cursor.description]
                fp_index = cols.index("fingerprint")
                if existing[fp_index] == fingerprint:
                    return self._load_source_check_row(existing, cols)
                raise ChatCaseConflictError(
                    f"source check {saved.check_id!r} already exists with different content"
                )
            conn.execute(
                """
                INSERT INTO source_checks
                (tenant_id, check_id, case_id, policy_version, checked_at,
                 requested_as_of, expires_at, report_json, redactions,
                 fingerprint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    saved.tenant_id,
                    saved.check_id,
                    saved.case_id,
                    saved.policy_version,
                    self._utc_iso(saved.checked_at),
                    self._utc_iso(saved.requested_as_of),
                    self._utc_iso(saved.expires_at) if saved.expires_at is not None else None,
                    json.dumps(saved.report_json, ensure_ascii=False),
                    json.dumps([item.model_dump(mode="json") for item in saved.redactions]),
                    fingerprint,
                    self._utc_iso(saved.created_at),
                ),
            )
        return saved

    def get_source_check(
        self, check_id: str, tenant_id: str | None = None
    ) -> SourceCheckRecord | None:
        now_iso = datetime.now(UTC).isoformat()
        sql = (
            "SELECT * FROM source_checks WHERE check_id = ? "
            "AND (expires_at IS NULL OR expires_at > ?)"
        )
        params: list[Any] = [check_id, now_iso]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if not row:
                return None
            return self._load_source_check_row(row, [d[0] for d in cursor.description])

    def list_source_checks(
        self,
        limit: int = 50,
        offset: int = 0,
        case_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[SourceCheckRecord]:
        now_iso = datetime.now(UTC).isoformat()
        conditions = ["(expires_at IS NULL OR expires_at > ?)"]
        params: list[Any] = [now_iso]
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if case_id is not None:
            conditions.append("case_id = ?")
            params.append(case_id)
        sql = (
            f"SELECT * FROM source_checks WHERE {' AND '.join(conditions)} "
            "ORDER BY checked_at DESC, check_id DESC LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._load_source_check_row(row, cols) for row in rows]

    def delete_source_check(self, check_id: str, tenant_id: str | None = None) -> bool:
        sql = "DELETE FROM source_checks WHERE check_id = ?"
        params: list[Any] = [check_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            return cursor.rowcount > 0

    def purge_expired_source_checks(self, now: datetime | None = None) -> int:
        cutoff = (now or datetime.now(UTC)).isoformat()
        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM source_checks WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (cutoff,),
            )
            return cursor.rowcount
