"""Tests that make real NVIDIA NIM calls.

These are the only tests allowed to touch the network. They are marked `live`
so `make test` (``pytest -m "not live"``) never spends quota; run them with
``make test-live``.

The suite is skipped, not failed, when no real key is configured: `.env` is
gitignored, so a fresh clone legitimately has none. A key is considered real
only when it is not the synthetic `nvapi-test-key` that `conftest.py` seeds for
the hermetic suite.

What this proves that the mocked tests cannot:
- the configured model slug still exists on NIM and accepts our request shape;
- native structured output parses for the real reply (not just a fixture);
- the extraction values are actually grounded in the real document, so the
  analyzer's clean-baseline verdict is reachable with a real model;
- the trace records non-zero latency, i.e. it is not the DRY_RUN fixture.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotenv import dotenv_values

from forensics.analyzer_simple import analyze_trace
from forensics.config import get_settings, reset_settings
from forensics.llm import (
    NIM_DEFAULT_BASE_URL,
    QuotaExhaustedError,
    RateLimitError,
    using_llm_client,
)
from forensics.models import Document, DocumentType, Trace
from forensics.pipeline import Pipeline
from forensics.tracing import finalize_trace, trace_context

pytestmark = pytest.mark.live

_REPO_ROOT = Path(__file__).resolve().parent.parent

#: The obviously-fake key `tests/conftest.py` installs for offline tests.
_FAKE_KEY_PREFIX = "nvapi-test"
_SMOKE_MAX_SPEND_USD = 0.05


def _real_api_key() -> str | None:
    """Read a NVIDIA-specific key and allow placeholders to fall through."""
    for candidate in (
        os.environ.get("FORENSICS_LIVE_API_KEY"),
        os.environ.get("NVIDIA_API_KEY"),
        dotenv_values(_REPO_ROOT / ".env").get("NVIDIA_API_KEY"),
    ):
        if (
            candidate
            and candidate.startswith("nvapi-")
            and not candidate.startswith(_FAKE_KEY_PREFIX)
        ):
            return candidate
    return None


@pytest.fixture(autouse=True)
def real_nim_configuration(
    monkeypatch: pytest.MonkeyPatch, isolated_data_dir: Path
) -> Iterator[None]:
    """Use the real model configuration and keep live test state isolated."""
    key = _real_api_key()
    if key is None:
        pytest.skip("set a NVIDIA-prefixed key locally as FORENSICS_LIVE_API_KEY")

    monkeypatch.setenv("NVIDIA_API_KEY", key)
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("JUDGE_ENABLED", "false")
    monkeypatch.setenv("OTEL_EXPORTER", "none")
    monkeypatch.setenv("PII_REDACTION_ENABLED", "true")
    monkeypatch.setenv("CHECK_PLUGINS", "")
    monkeypatch.setenv("CACHE_ENABLED", "false")
    monkeypatch.setenv("SPEND_PREFLIGHT_ENABLED", "true")
    if trace_dir := os.environ.get("FORENSICS_LIVE_TRACE_DIR"):
        monkeypatch.setenv("TRACES_DIR", trace_dir)

    reset_settings()
    settings = get_settings()
    if settings.api_base_url.rstrip("/") != NIM_DEFAULT_BASE_URL:
        pytest.skip("the NVIDIA smoke requires the official NVIDIA NIM endpoint")
    if not all(
        model.price_in_per_1m > 0 and model.price_out_per_1m > 0
        for model in (settings.pipeline_model, settings.pipeline_fallback_model)
    ):
        pytest.skip("configure positive NVIDIA input and output model rates for the smoke cap")
    monkeypatch.setenv(
        "SPEND_CAP_PER_RUN_USD", str(min(settings.spend_cap_per_run_usd, _SMOKE_MAX_SPEND_USD))
    )
    monkeypatch.setenv(
        "SPEND_CAP_GLOBAL_USD", str(min(settings.spend_cap_global_usd, _SMOKE_MAX_SPEND_USD))
    )
    reset_settings()
    yield
    reset_settings()


@pytest.mark.asyncio
async def test_live_pipeline_run_is_grounded_and_diagnosable() -> None:
    """One document, end to end, against the real configured model."""
    # Publish evidence only for this tracked synthetic fixture. DATASET_DIR can
    # point elsewhere at runtime and must not control the CI artifact input.
    doc_path = _REPO_ROOT / "dataset" / "documents" / "invoice_001.txt"
    document = Document(content=doc_path.read_text())

    try:
        async with using_llm_client() as client:
            pipeline = Pipeline(client=client)
            with trace_context(document_id="invoice_001") as ctx:
                result = await pipeline.run(document, document_id="invoice_001")
    except (QuotaExhaustedError, RateLimitError) as exc:
        # The hosted quota is shared and environmental; it says nothing about
        # the code. Report it as a skip so a rate-limited run cannot look like
        # a product pass or a product failure.
        pytest.skip(f"NVIDIA NIM quota unavailable for the live smoke test: {exc}")

    trace: Trace | None = ctx.trace
    assert trace is not None
    trace.expected_type = DocumentType.INVOICE
    diagnosis = analyze_trace(trace, document.content, expected_type="invoice")
    trace.root_cause_step = diagnosis.root_cause_step
    finalize_trace(trace, write_sqlite_index=False)

    assert result.classification.document_type is DocumentType.INVOICE
    assert result.extraction.entities, "the real model extracted no entities"
    assert result.summarization.summary.strip()

    # Grounding is what `entity_grounding` checks; a real model that invents
    # values would make the clean baseline unreachable.
    grounded = [entity.value for entity in result.extraction.entities]
    assert any(value in document.content for value in grounded)

    assert sum(span.latency_ms for span in trace.spans) > 0, "a zero-latency trace is DRY_RUN"
    assert diagnosis.root_cause_step == "none", diagnosis.evidence_chain
