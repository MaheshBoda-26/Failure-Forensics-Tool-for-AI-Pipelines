"""Queue recovery and scheduler exception contracts using isolated SQLite and mocks."""

import asyncio
import ipaddress
import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, AsyncMock, Mock

import httpx
import pytest

from forensics import scheduler as scheduler_module
from forensics import worker as worker_module
from forensics.documents import read_document_revision
from forensics.models import EvalRun, Tenant
from forensics.pipeline import Pipeline
from forensics.queue import JobQueue, JobStatus
from forensics.scheduler import EvalScheduler
from forensics.storage import Storage
from forensics.worker import PipelineWorker


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(db_path=tmp_path / "workflows.db", traces_dir=tmp_path / "traces")


@pytest.fixture
def queue(storage: Storage) -> JobQueue:
    return JobQueue(storage.db_path)


@pytest.mark.asyncio
async def test_dead_letter_requeue_restores_document_and_resets_retry_state(
    queue: JobQueue, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUEUE_DEAD_LETTER_ENABLED", "true")
    monkeypatch.setenv("QUEUE_PAYLOAD_MODE", "inline")
    text = "An ordinary document for the queue integration test."
    job = queue.enqueue(
        "acme",
        {"doc_id": "retry_document", "doc_text": text, "expected_type": "report"},
        max_attempts=1,
    )
    (claim,) = queue.dequeue("first-worker")
    assert queue.fail(job.job_id, "temporary failure", claim_started_at=claim.started_at) is (
        JobStatus.DEAD
    )

    dead = queue.get_job(job.job_id)
    assert dead is not None and dead.status is JobStatus.DEAD
    assert dead.payload == {}
    assert dead.result is not None
    revision_id = dead.result["document_revision_id"]
    assert read_document_revision("retry_document", revision_id, "acme") == text

    assert queue.requeue_dead() == 1
    assert queue.requeue_dead() == 0
    pending = queue.get_job(job.job_id)
    assert pending is not None and pending.status is JobStatus.PENDING
    assert pending.payload == {
        "doc_id": "retry_document",
        "expected_type": "report",
        "document_revision_id": revision_id,
    }
    assert pending.attempts == 0
    assert pending.completed_at is pending.error is pending.worker_id is pending.result is None

    pipeline = Mock(spec=Pipeline)
    result = {"trace_id": "retried-trace", "status": "success"}
    process = AsyncMock(return_value=result)
    monkeypatch.setattr(worker_module, "process_document", process)
    worker = PipelineWorker(storage, queue, worker_id="retry-worker")

    assert await worker.run_once(pipeline) == 1
    process.assert_awaited_once_with(
        pipeline,
        storage,
        doc_id="retry_document",
        doc_text=text,
        expected_type="report",
        tenant_id="acme",
        document_revision_id=revision_id,
        trace_id=f"job-{job.job_id}",
        before_persist=ANY,
    )
    completed = queue.get_job(job.job_id)
    assert completed is not None and completed.status is JobStatus.COMPLETED
    assert completed.payload == {}
    assert completed.result == result
    assert completed.attempts == 1
    assert completed.error is completed.claim_expires_at is None


def test_heartbeat_extends_claim_and_prevents_reclaim(queue: JobQueue) -> None:
    job = queue.enqueue("acme", {"doc_id": "heartbeat_document"})
    (claim,) = queue.dequeue("active-worker", stall_timeout=0)

    assert queue.heartbeat(
        job.job_id, "active-worker", stall_timeout=300, claim_started_at=claim.started_at
    )
    updated = queue.get_job(job.job_id)
    assert updated is not None
    assert updated.claim_expires_at is not None and claim.claim_expires_at is not None
    assert datetime.fromisoformat(updated.claim_expires_at) > datetime.fromisoformat(
        claim.claim_expires_at
    )
    assert queue.reclaim_stalled_jobs() == 0

    assert queue.complete(job.job_id, {}, claim_started_at=claim.started_at)
    assert not queue.heartbeat(job.job_id, "active-worker", claim_started_at=claim.started_at)


def test_failure_for_unknown_job_does_not_change_pending_jobs(queue: JobQueue) -> None:
    job = queue.enqueue("acme", {"doc_id": "pending_document"})
    with pytest.raises(KeyError, match="Unknown job: missing"):
        queue.fail("missing", "simulated failure")

    assert queue.dequeue("worker")[0].job_id == job.job_id


@pytest.mark.asyncio
async def test_worker_cancels_heartbeat_when_processing_is_cancelled(
    queue: JobQueue, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = queue.enqueue("acme", {"doc_id": "cancel_document", "doc_text": "document"})
    worker = PipelineWorker(storage, queue, worker_id="cancelled-worker")
    heartbeat_started = asyncio.Event()
    heartbeat_stopped = asyncio.Event()
    block_until_cancelled = asyncio.Event()

    async def process(*args: object, **kwargs: object) -> None:
        await block_until_cancelled.wait()

    async def heartbeat(*args: object) -> None:
        try:
            heartbeat_started.set()
            await block_until_cancelled.wait()
        finally:
            heartbeat_stopped.set()

    monkeypatch.setattr(worker_module, "process_document", process)
    monkeypatch.setattr(worker, "_heartbeat_loop", heartbeat)
    task = asyncio.create_task(worker.run_once(Mock(spec=Pipeline)))
    try:
        await asyncio.wait_for(heartbeat_started.wait(), timeout=1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert heartbeat_stopped.is_set()
    claimed = queue.get_job(job.job_id)
    assert claimed is not None and claimed.status is JobStatus.RUNNING


@pytest.mark.asyncio
async def test_worker_runs_due_cleanup_and_reaper_before_stopping(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUEUE_JOB_TTL", "60")
    monkeypatch.setenv("QUEUE_STALL_TIMEOUT", "90")
    queue = Mock(spec=JobQueue)
    queue.cleanup.return_value = 1
    queue.reclaim_stalled_jobs.return_value = 1
    pipeline = Mock(spec=Pipeline)
    worker = PipelineWorker(storage, queue, pipeline=pipeline)

    async def process_batch(pipeline: Pipeline) -> int:
        assert pipeline is worker._pipeline
        worker.stop()
        return 1

    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 3_601]
    monkeypatch.setattr(worker_module, "time", clock)
    monkeypatch.setattr(worker, "install_signal_handlers", lambda: False)
    monkeypatch.setattr(worker, "run_once", process_batch)

    await worker.run()

    queue.cleanup.assert_called_once_with(60)
    queue.reclaim_stalled_jobs.assert_called_once_with(90)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_read", ["list_eval_cases", "list_eval_runs"])
async def test_scheduler_continues_after_a_tenant_storage_error(
    storage: Storage, monkeypatch: pytest.MonkeyPatch, failing_read: str
) -> None:
    storage.create_tenant(Tenant(tenant_id="affected", name="Affected"))
    storage.create_tenant(Tenant(tenant_id="healthy", name="Healthy"))

    def list_cases(*, limit: int, tenant_id: str) -> list[object]:
        return [object()] if tenant_id in {"affected", "healthy"} else []

    monkeypatch.setattr(storage, "list_eval_cases", list_cases)
    original_read = getattr(storage, failing_read)

    def read(*, limit: int, tenant_id: str) -> list[object]:
        if tenant_id == "affected":
            raise sqlite3.OperationalError("temporary storage error")
        return original_read(limit=limit, tenant_id=tenant_id)

    monkeypatch.setattr(storage, failing_read, read)
    evaluate = AsyncMock(
        return_value=EvalRun(
            tenant_id="healthy",
            pipeline_version="test",
            prompt_versions={},
            total_cases=1,
            passed_count=1,
        )
    )
    monkeypatch.setattr(scheduler_module, "run_eval", evaluate)

    assert await EvalScheduler(storage).run_scheduled_eval() == []
    evaluate.assert_awaited_once_with(tenant_id="healthy")


@pytest.mark.parametrize(
    ("current_accuracy", "expected"),
    [(1.0, []), (0.9, []), (0.8, ["eval_regression"])],
    ids=["improved", "unchanged", "regressed"],
)
def test_scheduler_zero_threshold_still_requires_accuracy_to_drop(
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
    current_accuracy: float,
    expected: list[str],
) -> None:
    monkeypatch.setenv("ALERT_REGRESSION_THRESHOLD", "0")
    scheduler = EvalScheduler(storage)
    alerts = scheduler.evaluate_run(
        previous=None,
        previous_accuracy=0.9,
        run=EvalRun(
            pipeline_version="test",
            prompt_versions={},
            total_cases=10,
            passed_count=round(current_accuracy * 10),
            failed_count=10 - round(current_accuracy * 10),
        ),
        current_accuracy=current_accuracy,
    )

    assert [alert["alert_type"] for alert in alerts] == expected


@pytest.mark.asyncio
async def test_scheduler_dry_run_with_no_transport_skips_webhook(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example.test/eval")
    scheduler = EvalScheduler(storage)
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    assert not await scheduler.send_alert("eval_regression", {})
    send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_succeeds", [True, False], ids=["recovers", "exhausted"])
async def test_scheduler_retries_webhook_connection_on_another_address(
    storage: Storage, monkeypatch: pytest.MonkeyPatch, retry_succeeds: bool
) -> None:
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example.test/eval")
    scheduler = EvalScheduler(storage)
    addresses = [ipaddress.ip_address(value) for value in ("192.0.2.10", "192.0.2.11")]
    monkeypatch.setattr(scheduler_module, "validate_webhook_url", Mock(return_value=addresses))
    calls: list[str] = []

    async def send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if len(calls) == 1:
            raise httpx.ConnectError("first address unavailable", request=request)
        if not retry_succeeds:
            raise httpx.ConnectTimeout("second address unavailable", request=request)
        return httpx.Response(200, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    if retry_succeeds:
        assert await scheduler.send_alert("eval_regression", {})
    else:
        with pytest.raises(httpx.ConnectTimeout, match="second address unavailable"):
            await scheduler.send_alert("eval_regression", {})

    assert calls == [str(address) for address in addresses]
