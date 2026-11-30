"""Exercise the legacy explorer through Streamlit's app test harness."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from forensics.models import Diagnosis, FailureCategory, Span, Trace, TraceStatus
from forensics.storage import get_storage

_APP = Path(__file__).resolve().parent.parent / "streamlit_app.py"


@pytest.fixture
def explorer(monkeypatch: pytest.MonkeyPatch) -> Iterator[AppTest]:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("PII_REDACTION_ENABLED", "false")
    st.cache_data.clear()
    try:
        yield AppTest.from_file(str(_APP), default_timeout=15)
    finally:
        st.cache_data.clear()


def test_empty_explorer_offers_demo_guidance(explorer: AppTest) -> None:
    explorer.run()
    assert not explorer.exception
    assert any("No traces found" in message.value for message in explorer.warning)


def test_explorer_filters_and_confirms_a_failure(explorer: AppTest) -> None:
    storage = get_storage()
    trace = Trace(document_id="invoice_001", status=TraceStatus.FAILURE)
    trace.spans.append(
        Span(
            trace_id=trace.trace_id,
            step_name="classification",
            input_json="{}",
            output_json='{"document_type":"contract"}',
            model_id="test/pipeline-model",
            provider="test",
            prompt="Classify this document",
            raw_response="contract",
        )
    )
    storage.save_trace(trace)
    diagnosis = Diagnosis(
        trace_id=trace.trace_id,
        root_cause_step="classification",
        category=FailureCategory.MISCLASSIFICATION,
        confidence=0.9,
        analyzer_version="test",
        model_id="deterministic",
        provider="local",
    )
    storage.create_diagnosis(diagnosis)

    explorer.run()
    assert not explorer.exception
    status_filter = next(widget for widget in explorer.selectbox if widget.label == "Trace Status")
    status_filter.select("success").run()
    assert not explorer.exception
    assert any("No traces found" in message.value for message in explorer.warning)

    status_filter = next(widget for widget in explorer.selectbox if widget.label == "Trace Status")
    status_filter.select("failure").run()
    assert not explorer.exception
    assert any(metric.value == "classification" for metric in explorer.metric)
    confirm = next(button for button in explorer.button if "Confirm Diagnosis" in button.label)
    confirm.click().run()
    assert not explorer.exception
    updated = storage.get_diagnosis(diagnosis.diagnosis_id)
    assert updated is not None and updated.confirmed
    assert len(storage.list_flags_for_trace(trace.trace_id)) == 1
    (case,) = storage.list_eval_cases()
    assert case.trace_id == trace.trace_id
