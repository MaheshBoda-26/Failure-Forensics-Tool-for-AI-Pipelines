"""Exercise public response and request limits and immutable document inputs."""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from forensics import api
from forensics.documents import read_document_revision, resolve_document_text
from forensics.llm import using_llm_client
from forensics.models import DEFAULT_TENANT_ID, Trace
from forensics.pipeline import Pipeline
from forensics.queue import reset_queue
from forensics.worker import PipelineWorker


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("QUEUE_ENABLED", "true")
    monkeypatch.setattr(api, "_storage", None)
    reset_queue()
    try:
        yield TestClient(api.app)
    finally:
        reset_queue()


def test_job_responses_expose_only_public_polling_fields(client: TestClient) -> None:
    queue = api.get_queue()
    pending = queue.enqueue(DEFAULT_TENANT_ID, {"doc_text": "Synthetic test document"})
    dead = queue.enqueue(DEFAULT_TENANT_ID, {"doc_id": "document"}, max_attempts=1)
    done = queue.enqueue(DEFAULT_TENANT_ID, {"doc_id": "document"}, priority=-1)
    queue.dequeue("internal-worker", concurrency=3)
    queue.fail(dead.job_id, "Internal storage failure")
    queue.complete(done.job_id, {"trace_id": "trace-123", "internal_detail": "Test-only data"})

    listing = client.get("/jobs")
    assert listing.status_code == 200
    listed = {job["job_id"]: job for job in listing.json()}
    for job_id in (pending.job_id, dead.job_id, done.job_id):
        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 200
        job = response.json()
        assert job == listed[job_id]
        assert not {"payload", "worker_id", "claim_expires_at"} & job.keys()
    assert listed[pending.job_id]["error"] is None
    assert listed[dead.job_id]["result"] is None
    assert listed[dead.job_id]["error"] == "Document processing failed."
    assert listed[done.job_id]["result"] == {"trace_id": "trace-123"}


@pytest.mark.parametrize("mode", ["inline", "reference"])
def test_repeated_submissions_keep_their_own_document_revision(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("QUEUE_PAYLOAD_MODE", mode)
    monkeypatch.setenv("QUEUE_WORKER_CONCURRENCY", "1")
    texts = ["Invoice from Example A. Total $20.", "Invoice from Example B. Total $40."]
    job_ids = []
    for text in texts:
        response = client.post(
            "/pipeline/run",
            json={"doc_id": "invoice_001", "doc_text": text, "expected_type": "invoice"},
        )
        assert response.status_code == 202, response.text
        job_ids.append(response.json()["job_id"])

    storage = api.get_storage()
    queue = api.get_queue()

    async def run_jobs() -> None:
        async with using_llm_client() as model_client:
            worker = PipelineWorker(storage, queue)
            pipeline = Pipeline(client=model_client)
            for _ in job_ids:
                assert await worker.run_once(pipeline) == 1

    asyncio.run(run_jobs())
    revision_ids = set()
    for job_id, text in zip(job_ids, texts, strict=True):
        status = client.get(f"/jobs/{job_id}").json()
        assert status["status"] == "completed", status
        trace = storage.get_trace(status["result"]["trace_id"])
        assert trace is not None
        assert trace.document_revision_id is not None
        revision_ids.add(trace.document_revision_id)
        assert resolve_document_text(trace) == text
        assert read_document_revision("invoice_001", trace.document_revision_id, "other") is None
    assert len(revision_ids) == 2


def test_revision_obeys_at_rest_redaction(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUEUE_PAYLOAD_MODE", "reference")
    monkeypatch.setenv("PII_REDACTION_ENABLED", "true")
    response = client.post(
        "/pipeline/run",
        json={"doc_id": "invoice", "doc_text": "Invoice contact: example@example.com"},
    )
    assert response.status_code == 202
    job = api.get_queue().get_job(response.json()["job_id"])
    assert job is not None
    assert "doc_text" not in job.payload
    persisted = read_document_revision(
        "invoice", job.payload["document_revision_id"], DEFAULT_TENANT_ID
    )
    assert persisted is not None
    assert "example@example.com" not in persisted
    assert persisted.startswith("Invoice contact: ")


def test_missing_revision_does_not_substitute_a_dataset_document() -> None:
    trace = Trace(document_id="invoice_001", document_revision_id="1" * 32)
    assert resolve_document_text(trace) == ""


@pytest.mark.parametrize("streamed", [False, True])
def test_request_body_limit_covers_both_transfer_styles(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, streamed: bool
) -> None:
    monkeypatch.setenv("REQUEST_MAX_BODY_BYTES", "32")
    chunks = (b" " * 18, b" " * 18)
    response = client.post(
        "/pipeline/run",
        content=iter(chunks) if streamed else b"".join(chunks),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {"detail": "Request body is too large"}
    assert api.get_queue().list_jobs() == []


@pytest.mark.parametrize(("auth_enabled", "expected"), [("false", 200), ("true", 401)])
def test_pre_auth_quota_applies_without_a_tenant(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, auth_enabled: str, expected: int
) -> None:
    monkeypatch.setenv("AUTH_ENABLED", auth_enabled)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("PRE_AUTH_REQUESTS_PER_MINUTE", "1")
    monkeypatch.setenv("PRE_AUTH_BURST", "0")
    assert client.get("/runtime").status_code == expected
    limited = client.get("/runtime")
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert client.get("/health").status_code == 200
