"""Exercise the HTTP workflows against isolated SQLite and the dry-run pipeline."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from forensics import api, eval_simple
from forensics.models import EvalRun, Trace
from forensics.queue import reset_queue
from forensics.scheduler import reset_scheduler


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("QUEUE_ENABLED", "false")
    monkeypatch.setenv("PII_REDACTION_ENABLED", "false")
    monkeypatch.setattr(api, "_storage", None)
    reset_scheduler()
    reset_queue()
    try:
        with TestClient(api.app) as client:
            yield client
    finally:
        reset_scheduler()
        reset_queue()


@pytest.mark.parametrize(
    ("method", "path", "body", "detail"),
    [
        ("GET", "/traces/missing", None, "Trace not found"),
        ("GET", "/traces/missing/diagnosis", None, "Trace not found"),
        ("POST", "/traces/missing/diagnose", None, "Trace not found"),
        ("POST", "/traces/missing/flag", {}, "Trace not found"),
        ("POST", "/diagnoses/missing/confirm", {"confirmed": True}, "Diagnosis not found"),
        ("GET", "/prompt-templates/missing/1", None, "Prompt template not found"),
        ("GET", "/eval/runs/missing", None, "Eval run not found"),
        ("GET", "/eval/runs/missing/results", None, "Eval run not found"),
        ("GET", "/jobs/missing", None, "Job not found"),
    ],
)
def test_missing_api_resources(
    client: TestClient, method: str, path: str, body: dict | None, detail: str
) -> None:
    response = client.request(method, path, json=body)
    assert response.status_code == 404
    assert response.json() == {"detail": detail}


def test_trace_without_diagnosis_or_document(client: TestClient) -> None:
    trace = Trace(document_id="no_source_document")
    api.get_storage().save_trace(trace)

    response = client.get(f"/traces/{trace.trace_id}/diagnosis")
    assert response.status_code == 404
    assert response.json() == {"detail": "Diagnosis not found"}

    response = client.post(f"/traces/{trace.trace_id}/diagnose")
    assert response.status_code == 404
    assert response.json() == {"detail": "Document not found"}


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("/pipeline/run", {"doc_id": "invoice"}, "doc_text"),
        ("/pipeline/run", {"doc_id": "invoice", "doc_text": ""}, "doc_text"),
        (
            "/pipeline/run",
            {"doc_id": "invoice", "doc_text": "Invoice", "expected_type": "unknown"},
            "expected_type",
        ),
        ("/diagnoses/unused/confirm", {"override_step": "intake"}, "confirmed"),
        ("/traces/unused/flag", {"note": "x" * 2001}, "note"),
    ],
)
def test_invalid_requests_leave_storage_empty(
    client: TestClient, path: str, body: dict, field: str
) -> None:
    response = client.post(path, json=body)
    assert response.status_code == 422
    assert ["body", field] in [error["loc"] for error in response.json()["detail"]]
    assert client.get("/traces").json() == []
    assert client.get("/eval/cases").json() == []


def test_pipeline_review_and_eval_roundtrip(client: TestClient) -> None:
    assert client.post("/eval/run").json() == {
        "status": "empty",
        "run_id": None,
        "total_cases": 0,
        "passed_count": 0,
        "failed_count": 0,
        "current_accuracy": 0.0,
    }
    response = client.post(
        "/pipeline/run",
        json={
            "doc_id": "invoice_workflow",
            "doc_text": "INVOICE 100\nAmount due: $125.00\nPayment due December 15.",
            "expected_type": "contract",
        },
    )
    assert response.status_code == 200, response.text
    submitted = response.json()
    assert submitted["status"] == "completed"
    trace_id = submitted["trace_id"]

    trace = client.get(f"/traces/{trace_id}").json()
    assert trace["expected_type"] == "contract"
    assert [span["step_name"] for span in trace["spans"]] == [
        "intake",
        "extraction",
        "classification",
        "summarization",
    ]
    diagnosis = client.get(f"/traces/{trace_id}/diagnosis").json()
    assert diagnosis["diagnosis_id"] == submitted["diagnosis_id"]
    assert diagnosis["root_cause_step"] == "classification"

    flag = client.post(f"/traces/{trace_id}/flag", json={"note": "Review type"}).json()
    assert flag["trace_id"] == trace_id
    confirmation_url = f"/diagnoses/{diagnosis['diagnosis_id']}/confirm"
    assert client.post(confirmation_url, json={"confirmed": False}).json()["confirmed"] is False
    assert client.get("/eval/cases").json() == []
    assert client.post(confirmation_url, json={"confirmed": True}).json()["confirmed"] is True

    cases = client.get("/eval/cases").json()
    assert len(cases) == 1
    replay_response = client.post("/eval/run")
    assert replay_response.status_code == 200, replay_response.text
    replay = replay_response.json()
    assert replay["status"] == "ok"
    assert replay["total_cases"] == 1
    run = client.get(f"/eval/runs/{replay['run_id']}").json()
    assert run["completed_at"] is not None
    results = client.get(f"/eval/runs/{replay['run_id']}/results").json()
    assert len(results) == 1
    assert results[0]["case_id"] == cases[0]["case_id"]


def test_demo_skips_missing_document_and_reports_missing_labels(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.get_settings(), "dataset_dir", tmp_path)
    response = client.post("/pipeline/run-demo")
    assert response.status_code == 404
    assert response.json() == {"detail": "labels.json not found"}

    documents = tmp_path / "documents"
    documents.mkdir()
    (documents / "demo_invoice.txt").write_text(
        "Invoice 100\nAmount due: $125.00", encoding="utf-8"
    )
    (tmp_path / "labels.json").write_text(
        json.dumps(
            {
                "documents": [
                    {"doc_id": "demo_invoice", "doc_type": "invoice"},
                    {"doc_id": "missing_invoice", "doc_type": "invoice"},
                ]
            }
        ),
        encoding="utf-8",
    )
    response = client.post("/pipeline/run-demo")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok", "traces_saved": 1}
    (trace,) = client.get("/traces").json()
    assert trace["document_id"] == "demo_invoice"
    assert client.get(f"/traces/{trace['trace_id']}/diagnosis").status_code == 200


def test_api_startup_rejects_invalid_live_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("NVIDIA_API_KEY", "invalid-key")
    monkeypatch.setattr(api, "_storage", None)
    reset_scheduler()
    try:
        with (
            pytest.raises(ValueError, match="does not look like a valid NVIDIA NIM key"),
            TestClient(api.app),
        ):
            pass
    finally:
        reset_scheduler()


def test_queued_request_uses_configured_attempts_and_priority(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = api.get_settings()
    monkeypatch.setattr(settings, "queue_enabled", True)
    monkeypatch.setattr(settings, "queue_max_attempts", 5)
    response = client.post(
        "/pipeline/run",
        json={"doc_id": "queued_invoice", "doc_text": "Invoice 100", "priority": 8},
    )
    assert response.status_code == 202
    job = client.get(f"/jobs/{response.json()['job_id']}").json()
    assert job["status"] == "pending"
    assert job["priority"] == 8
    assert job["max_attempts"] == 5


def test_queued_request_rejects_out_of_range_priority(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api.get_settings(), "queue_enabled", True)
    response = client.post(
        "/pipeline/run",
        json={"doc_id": "queued_invoice", "doc_text": "Invoice 100", "priority": 2**31},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "priority"]
    assert client.get("/jobs").json() == []


def test_reference_queue_rejects_an_unavailable_document(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = api.get_settings()
    monkeypatch.setattr(settings, "queue_enabled", True)
    monkeypatch.setattr(settings, "queue_payload_mode", "reference")
    monkeypatch.setattr(api, "persist_document_revision", lambda *_args: None)
    response = client.post(
        "/pipeline/run", json={"doc_id": "unavailable_invoice", "doc_text": "Invoice 100"}
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "Document could not be saved"}
    assert client.get("/jobs").json() == []


def test_eval_response_separates_execution_errors_from_accuracy(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = EvalRun(
        pipeline_version="test",
        prompt_versions={},
        completed_at=datetime.now(UTC),
        total_cases=3,
        passed_count=1,
        failed_count=1,
        errored_count=1,
    )

    async def replay(_tenant_id: str | None) -> EvalRun:
        return run

    monkeypatch.setattr(eval_simple, "run_eval", replay)
    response = client.post("/eval/run")
    assert response.status_code == 200
    assert response.json()["status"] == "partial"
    assert response.json()["errored_count"] == 1
    assert response.json()["current_accuracy"] == 0.5
