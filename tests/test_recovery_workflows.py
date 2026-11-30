"""Regression tests for durable worker and evaluation recovery."""

import asyncio
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from forensics import eval_simple
from forensics.llm import using_llm_client
from forensics.models import EvalCase, EvalResult, EvalRun, FailureCategory, Tenant, Trace
from forensics.pipeline import Pipeline
from forensics.queue import JobQueue, JobStatus
from forensics.scheduler import EvalScheduler
from forensics.storage import Storage
from forensics.worker import PipelineWorker

_DOCUMENT = "Invoice 100\nAmount due: $125.00"


@pytest.fixture
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Storage:
    monkeypatch.setenv("DRY_RUN", "true")
    storage = Storage(db_path=tmp_path / "recovery.db", traces_dir=tmp_path / "traces")
    storage.create_tenant(Tenant(tenant_id="acme", name="Acme"))
    return storage


@pytest.mark.parametrize("max_attempts", [1, 2])
async def test_reclaimed_job_completes_with_saved_result_without_rerunning(
    storage: Storage, monkeypatch: pytest.MonkeyPatch, max_attempts: int
) -> None:
    queue = JobQueue(storage.db_path)
    job = queue.enqueue(
        "acme", {"doc_id": "invoice_recovery", "doc_text": _DOCUMENT}, max_attempts=max_attempts
    )
    complete = queue.complete
    unavailable = Mock(side_effect=OSError("queue write unavailable"))
    monkeypatch.setattr(queue, "complete", unavailable)
    first_worker = PipelineWorker(storage, queue, worker_id="first")
    first_worker.poll_interval = 0

    async with using_llm_client() as client:
        pipeline = Pipeline(client=client)
        recorded = AsyncMock(wraps=pipeline.run)
        monkeypatch.setattr(pipeline, "run", recorded)

        assert await first_worker.run_once(pipeline) == 1
        assert unavailable.call_count == 3
        running = queue.get_job(job.job_id)
        assert running is not None and running.status is JobStatus.RUNNING
        (saved,) = storage.list_traces(tenant_id="acme")
        diagnosis = storage.get_diagnosis_for_trace(saved.trace_id, tenant_id="acme")
        assert diagnosis is not None

        with sqlite3.connect(storage.db_path) as conn:
            conn.execute(
                "UPDATE job_queue SET claim_expires_at = ? WHERE job_id = ?",
                ("2000-01-01T00:00:00+00:00", job.job_id),
            )
        assert queue.reclaim_stalled_jobs() == 1
        monkeypatch.setattr(queue, "complete", complete)
        next_worker = PipelineWorker(storage, queue, worker_id="replacement")
        assert await next_worker.run_once(pipeline) == (1 if max_attempts > 1 else 0)

    recorded.assert_awaited_once()
    completed = queue.get_job(job.job_id)
    assert completed is not None and completed.status is JobStatus.COMPLETED
    assert completed.result is not None
    assert completed.result["trace_id"] == saved.trace_id
    assert completed.result["diagnosis_id"] == diagnosis.diagnosis_id
    assert len(storage.list_traces(tenant_id="acme")) == 1


async def test_lost_claim_does_not_persist_a_trace(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = JobQueue(storage.db_path)
    job = queue.enqueue("acme", {"doc_id": "invoice_claim_lost", "doc_text": _DOCUMENT})
    monkeypatch.setattr(queue, "heartbeat", lambda *args, **kwargs: False)
    worker = PipelineWorker(storage, queue, worker_id="first")
    async with using_llm_client() as client:
        assert await worker.run_once(Pipeline(client=client)) == 1

    assert storage.list_traces(tenant_id="acme") == []
    uncompleted = queue.get_job(job.job_id)
    assert uncompleted is not None and uncompleted.status is JobStatus.RUNNING


async def test_heartbeat_resumes_after_a_write_error(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = JobQueue(storage.db_path)
    queue.enqueue("acme", {"doc_id": "invoice_recovery", "doc_text": _DOCUMENT})
    (claim,) = queue.dequeue("first")
    heartbeat = Mock(side_effect=[OSError("temporary connection failure"), True, False])
    monkeypatch.setattr(queue, "heartbeat", heartbeat)
    worker = PipelineWorker(storage, queue, worker_id="first")
    worker.stall_timeout = 0

    await asyncio.wait_for(worker._heartbeat_loop(claim), timeout=2)

    assert heartbeat.call_count == 3


def _add_eval_case(storage: Storage, name: str, *, source_available: bool = True) -> EvalCase:
    trace = Trace(document_id="invoice_001" if source_available else "offline_missing_source")
    storage.save_trace(trace)
    return storage.create_eval_case(
        EvalCase(
            case_id=name,
            trace_id=trace.trace_id,
            failing_step="classification",
            bad_output={},
            corrected_output={},
            category=FailureCategory.MISCLASSIFICATION,
            pipeline_version="0.1.0",
            prompt_version="v1",
        )
    )


def _passing_result(case: EvalCase) -> EvalResult:
    return EvalResult(
        run_id="", case_id=case.case_id, step_name=case.failing_step, score=1, fixed=True
    )


async def test_eval_records_case_errors_and_continues(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = _add_eval_case(storage, "healthy")
    missing = _add_eval_case(storage, "missing", source_available=False)
    broken = _add_eval_case(storage, "broken")
    calls: list[str] = []

    async def evaluate(case: EvalCase, *args: object, **kwargs: object) -> EvalResult:
        calls.append(case.case_id)
        if case.case_id == broken.case_id:
            raise OSError("internal provider data")
        return _passing_result(case)

    monkeypatch.setattr(eval_simple, "get_storage", lambda: storage)
    monkeypatch.setattr(eval_simple, "run_eval_case", evaluate)
    run = await eval_simple.run_eval()

    assert calls == [broken.case_id, healthy.case_id]
    assert run is not None and run.status == "completed_with_errors"
    assert (run.total_cases, run.passed_count, run.failed_count, run.errored_count) == (3, 1, 0, 2)
    reloaded = storage.get_eval_run(run.run_id)
    assert reloaded == run
    results = {result.case_id: result for result in storage.get_eval_results_for_run(run.run_id)}
    assert results[healthy.case_id].fixed
    assert results[broken.case_id].details == {"error_code": "case_execution_failed"}
    assert results[missing.case_id].details == {"error_code": "source_document_missing"}


async def test_eval_storage_failure_keeps_written_results_and_closes_run(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_eval_case(storage, "later")
    first = _add_eval_case(storage, "first")
    create_result = storage.create_eval_result

    async def evaluate(case: EvalCase, *args: object, **kwargs: object) -> EvalResult:
        return _passing_result(case)

    def write_result(result: EvalResult) -> EvalResult:
        if result.case_id == first.case_id:
            return create_result(result)
        raise OSError("internal storage data")

    monkeypatch.setattr(eval_simple, "get_storage", lambda: storage)
    monkeypatch.setattr(eval_simple, "run_eval_case", evaluate)
    monkeypatch.setattr(storage, "create_eval_result", write_result)
    run = await eval_simple.run_eval()

    assert run is not None and run.status == "failed" and run.error_code == "eval_failed"
    assert (run.total_cases, run.passed_count, run.failed_count, run.errored_count) == (1, 1, 0, 0)
    assert storage.get_eval_run(run.run_id) == run
    (persisted,) = storage.get_eval_results_for_run(run.run_id)
    assert persisted.case_id == first.case_id


async def test_eval_retries_the_terminal_write(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_eval_case(storage, "working")
    update_attempts = Mock(side_effect=[OSError("connection interrupted"), None])
    update = storage.update_eval_run

    def update_once(*args: object, **kwargs: object) -> None:
        update_attempts()
        update(*args, **kwargs)

    monkeypatch.setattr(eval_simple, "get_storage", lambda: storage)
    monkeypatch.setattr(storage, "update_eval_run", update_once)
    run = await eval_simple.run_eval()

    assert run is not None and run.status == "completed"
    assert update_attempts.call_count == 2
    assert storage.get_eval_run(run.run_id) == run


def test_scheduler_uses_last_complete_run_as_its_baseline(storage: Storage) -> None:
    completed = storage.create_eval_run(
        EvalRun(
            pipeline_version="0.1.0",
            prompt_versions={},
            completed_at=datetime.now(UTC),
            total_cases=1,
            passed_count=1,
        )
    )
    for error_code in (None, "eval_failed"):
        storage.create_eval_run(
            EvalRun(
                pipeline_version="0.1.0",
                prompt_versions={},
                completed_at=datetime.now(UTC),
                total_cases=1,
                errored_count=1 if error_code is None else 0,
                error_code=error_code,
            )
        )

    assert EvalScheduler(storage)._latest_completed_run() == completed


async def test_cancelled_eval_persists_interruption_and_propagates_cancellation(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_eval_case(storage, "cancelled")
    started = asyncio.Event()

    async def evaluate(*args: object, **kwargs: object) -> EvalResult:
        started.set()
        await asyncio.Event().wait()
        pytest.fail("Expected cancellation")

    monkeypatch.setattr(eval_simple, "get_storage", lambda: storage)
    monkeypatch.setattr(eval_simple, "run_eval_case", evaluate)
    task = asyncio.create_task(eval_simple.run_eval())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    (run,) = storage.list_eval_runs()
    assert run.status == "interrupted"
    assert run.completed_at is not None
    assert run.total_cases == 0
