"""Exercise the queue against PostgreSQL in a temporary schema per test."""

import asyncio
import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, tzinfo
from threading import Barrier
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

import pytest

from forensics import queue as queue_module
from forensics.config import reset_settings
from forensics.documents import read_document_revision
from forensics.models import Diagnosis, FailureCategory, Trace
from forensics.queue import JOB_DIAGNOSIS_SUFFIX, JOB_TRACE_PREFIX, JobQueue, JobStatus
from forensics.storage import get_storage, reset_storage

PG_URL = os.environ.get("FORENSICS_TEST_POSTGRES_URL", "")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not PG_URL, reason="set FORENSICS_TEST_POSTGRES_URL to run PostgreSQL queue tests"
    ),
]


@pytest.fixture
def pg_queue(monkeypatch: pytest.MonkeyPatch) -> Iterator[JobQueue]:
    asyncpg = pytest.importorskip("asyncpg")
    schema = f"test_job_queue_{uuid4().hex}"

    async def manage_schema(statement: str) -> None:
        connection = await asyncpg.connect(PG_URL)
        try:
            await connection.execute(statement)
        finally:
            await connection.close()

    # Schema names are generated here and contain only ASCII letters, digits, and underscores.
    asyncio.run(manage_schema(f"CREATE SCHEMA {schema}"))
    try:
        original_url = urlsplit(PG_URL)
        parameters = dict(parse_qsl(original_url.query, keep_blank_values=True))
        db_url = original_url._replace(query=urlencode(parameters | {"search_path": schema}))
        monkeypatch.setenv("DATABASE_URL", db_url.geturl())
        monkeypatch.setenv("QUEUE_DEAD_LETTER_ENABLED", "true")
        monkeypatch.setenv("QUEUE_MAX_INFLIGHT_PER_TENANT", "0")
        reset_settings()
        yield JobQueue(job_ttl=60)
    finally:
        reset_storage()
        asyncio.run(manage_schema(f"DROP SCHEMA {schema} CASCADE"))


@pytest.fixture
def advance_queue_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    current_time = datetime(2026, 1, 1, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return (
                current_time.astimezone(tz) if tz is not None else current_time.replace(tzinfo=None)
            )

    monkeypatch.setattr(queue_module, "datetime", Clock)

    def advance(seconds: int) -> None:
        nonlocal current_time
        current_time += timedelta(seconds=seconds)

    return advance


def test_postgres_queue_adds_claim_expiry_to_legacy_table(pg_queue: JobQueue) -> None:
    import asyncpg

    async def create_legacy_queue() -> None:
        connection = await asyncpg.connect(os.environ["DATABASE_URL"])
        try:
            await connection.execute(
                """
                CREATE TABLE job_queue (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL,
                    started_at TIMESTAMPTZ,
                    completed_at TIMESTAMPTZ,
                    result JSONB,
                    error TEXT,
                    worker_id TEXT,
                    attempts INTEGER DEFAULT 0,
                    max_attempts INTEGER DEFAULT 3
                );
                INSERT INTO job_queue (job_id, tenant_id, payload, status, created_at)
                VALUES ('legacy', 'acme', '{"doc_id": "legacy_document"}', 'pending', NOW());
                """
            )
        finally:
            await connection.close()

    asyncio.run(create_legacy_queue())

    existing = pg_queue.get_job("legacy")
    assert existing is not None and existing.status is JobStatus.PENDING
    assert existing.payload == {"doc_id": "legacy_document"}
    assert existing.claim_expires_at is None
    (claimed,) = pg_queue.dequeue("worker")
    assert claimed.job_id == existing.job_id
    assert claimed.claim_expires_at is not None


def test_postgres_queue_completes_and_expires_finished_jobs(
    pg_queue: JobQueue, advance_queue_clock: Callable[[int], None]
) -> None:
    pending = pg_queue.enqueue("acme", {"doc_id": "later"})
    job = pg_queue.enqueue("acme", {"doc_id": "first"}, priority=10)
    (claim,) = pg_queue.dequeue("worker")

    assert claim.job_id == job.job_id
    assert claim.attempts == 1
    assert claim.worker_id == "worker"
    assert claim.status is JobStatus.RUNNING
    assert pg_queue.complete(job.job_id, {"trace_id": "trace"}, claim_started_at=claim.started_at)

    completed = pg_queue.get_job(job.job_id, tenant_id="acme")
    assert completed is not None and completed.status is JobStatus.COMPLETED
    assert completed.result == {"trace_id": "trace"}
    assert completed.payload == {}
    assert completed.claim_expires_at is None
    assert pg_queue.counts(tenant_id="acme") == {
        status.value: int(status in {JobStatus.PENDING, JobStatus.COMPLETED})
        for status in JobStatus
    }
    assert pg_queue.counts() == pg_queue.counts(tenant_id="acme")
    assert pg_queue.cleanup() == 0

    advance_queue_clock(61)
    assert pg_queue.cleanup() == 1
    assert pg_queue.get_job(job.job_id) is None
    assert [entry.job_id for entry in pg_queue.list_jobs()] == [pending.job_id]


def test_postgres_queue_retries_and_requeues_dead_letter(pg_queue: JobQueue) -> None:
    text = "This document is stored for a PostgreSQL queue test."
    payload = {"doc_id": "pg_retry_doc", "doc_text": text, "expected_type": "report"}
    job = pg_queue.enqueue("acme", payload, max_attempts=2)

    (first_claim,) = pg_queue.dequeue("first")
    status = pg_queue.fail(job.job_id, "transient error", claim_started_at=first_claim.started_at)
    assert status is JobStatus.PENDING
    pending = pg_queue.get_job(job.job_id)
    assert pending is not None and pending.status is JobStatus.PENDING
    assert pending.payload == payload
    assert pending.worker_id is pending.claim_expires_at is None

    (second_claim,) = pg_queue.dequeue("second")
    assert second_claim.attempts == 2
    status = pg_queue.fail(job.job_id, "terminal error", claim_started_at=second_claim.started_at)
    assert status is JobStatus.DEAD
    dead = pg_queue.get_job(job.job_id)
    assert dead is not None and dead.status is JobStatus.DEAD
    assert dead.payload == {}
    assert dead.error == "terminal error"
    assert pg_queue.dequeue("another") == []

    assert pg_queue.requeue_dead() == 1
    assert pg_queue.requeue_dead() == 0
    (retry,) = pg_queue.dequeue("another")
    assert retry.job_id == job.job_id
    assert retry.attempts == 1
    assert retry.payload.keys() == {"doc_id", "expected_type", "document_revision_id"}
    assert retry.payload["doc_id"] == "pg_retry_doc"
    assert retry.payload["expected_type"] == "report"
    assert read_document_revision(
        "pg_retry_doc", retry.payload["document_revision_id"], "acme"
    ) == (text)
    assert retry.result is retry.error is retry.completed_at is None

    with pytest.raises(KeyError, match="Unknown job"):
        pg_queue.fail("missing", "irrelevant")


def test_postgres_queue_reaper_respects_a_heartbeat_and_attempt_limits(
    pg_queue: JobQueue, advance_queue_clock: Callable[[int], None]
) -> None:
    active = pg_queue.enqueue("acme", {"doc_id": "active_document"})
    retryable = pg_queue.enqueue("acme", {"doc_id": "retryable_document"})
    exhausted = pg_queue.enqueue("acme", {"doc_id": "exhausted_document"}, max_attempts=1)
    claims = {
        job.job_id: job for job in pg_queue.dequeue("worker", concurrency=3, stall_timeout=60)
    }
    assert set(claims) == {active.job_id, retryable.job_id, exhausted.job_id}

    advance_queue_clock(30)
    assert pg_queue.heartbeat(
        active.job_id, "worker", stall_timeout=60, claim_started_at=claims[active.job_id].started_at
    )
    advance_queue_clock(31)
    assert pg_queue.reclaim_stalled_jobs(stall_timeout=60) == 2
    assert pg_queue.reclaim_stalled_jobs(stall_timeout=60) == 0
    assert pg_queue.counts()["running"] == 1
    assert pg_queue.counts()["pending"] == 1
    assert pg_queue.counts()["failed"] == 1

    failed = pg_queue.get_job(exhausted.job_id)
    assert failed is not None and failed.status is JobStatus.FAILED
    assert failed.error == "Job stalled after exhausting max_attempts"
    assert failed.payload == {}
    assert failed.claim_expires_at is None
    (reclaimed,) = pg_queue.dequeue("another")
    assert reclaimed.job_id == retryable.job_id
    assert reclaimed.attempts == 2


def test_postgres_queue_claimers_share_tenant_capacity(
    pg_queue: JobQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUEUE_MAX_INFLIGHT_PER_TENANT", "1")
    reset_settings()
    first = pg_queue.enqueue("acme", {"doc_id": "high_priority"}, priority=20)
    waiting = pg_queue.enqueue("acme", {"doc_id": "waiting"}, priority=10)
    other_tenant = pg_queue.enqueue("beta", {"doc_id": "other_tenant"})
    ready = Barrier(2, timeout=10)

    def claim(worker_id: str) -> list[str]:
        ready.wait()
        return [job.job_id for job in pg_queue.dequeue(worker_id, concurrency=1)]

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(pool.map(claim, ["first-worker", "second-worker"]))

    assert sorted(claimed) == sorted([[first.job_id], [other_tenant.job_id]])
    assert pg_queue.dequeue("third-worker") == []
    assert [job.job_id for job in pg_queue.list_jobs("acme", JobStatus.PENDING)] == [waiting.job_id]

    global_stats = pg_queue.stats()
    assert global_stats["by_status"]["pending"] == 1
    assert global_stats["by_status"]["running"] == 2
    assert global_stats["oldest_pending_age_s"] >= 0
    assert global_stats["inflight_per_tenant"] == {"acme": 2, "beta": 1}

    acme_stats = pg_queue.stats(tenant_id="acme")
    assert acme_stats["by_status"]["pending"] == acme_stats["by_status"]["running"] == 1
    assert acme_stats["oldest_pending_age_s"] >= 0
    assert acme_stats["inflight_per_tenant"] == {"acme": 2}


def test_postgres_reaper_recovers_finished_final_attempt(
    pg_queue: JobQueue, advance_queue_clock: Callable[[int], None]
) -> None:
    job = pg_queue.enqueue(
        "acme", {"doc_id": "invoice_final", "doc_text": "Invoice 100"}, max_attempts=1
    )
    (claim,) = pg_queue.dequeue("worker", stall_timeout=60)
    assert claim.job_id == job.job_id
    storage = get_storage()
    trace = Trace(
        trace_id=JOB_TRACE_PREFIX + job.job_id,
        document_id="invoice_final",
        tenant_id=job.tenant_id,
    )
    storage.save_trace(trace)
    diagnosis = storage.create_diagnosis(
        Diagnosis(
            diagnosis_id=trace.trace_id + JOB_DIAGNOSIS_SUFFIX,
            trace_id=trace.trace_id,
            tenant_id=job.tenant_id,
            root_cause_step="none",
            category=FailureCategory.UNKNOWN,
            confidence=1.0,
            analyzer_version="test",
            model_id="test",
            provider="test",
        )
    )

    advance_queue_clock(61)
    assert pg_queue.reclaim_stalled_jobs(stall_timeout=60) == 1
    assert pg_queue.reclaim_stalled_jobs(stall_timeout=60) == 0
    completed = pg_queue.get_job(job.job_id)
    assert completed is not None and completed.status is JobStatus.COMPLETED
    assert completed.attempts == 1
    assert completed.payload == {}
    assert completed.error is None and completed.claim_expires_at is None
    assert completed.result == {
        "trace_id": trace.trace_id,
        "diagnosis_id": diagnosis.diagnosis_id,
        "root_cause_step": diagnosis.root_cause_step,
        "status": trace.status.value,
    }
