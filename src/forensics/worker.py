"""Pipeline worker (spec 07).

Pulls jobs off the SQLite queue and runs the same `process_document` the API uses
in synchronous mode, so a document processed inline and one processed off the
queue produce identical records.

Notes on the concurrency:

* One worker claims a batch (`QUEUE_WORKER_CONCURRENCY`) per poll and processes
  the batch concurrently, so N workers give N times the concurrency in-flight.
* Signal handlers are best-effort. `loop.add_signal_handler` only works on the
  main thread of the main interpreter, and raises `NotImplementedError` on
  Windows; when it is unavailable the loop still exits on `stop()`, which is what
  the tests and an embedding caller use.
* The reaper makes expired claims available again. A worker can complete a
  reclaimed job from its persisted result.
"""

import asyncio
import contextlib
import logging
import signal
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from forensics.analyzer_simple import analyze_trace
from forensics.config import get_settings
from forensics.documents import persist_document_revision, read_document, read_document_revision
from forensics.llm import using_llm_client
from forensics.models import DEFAULT_TENANT_ID, Diagnosis, Document, Trace
from forensics.pipeline import Pipeline
from forensics.queue import JOB_DIAGNOSIS_SUFFIX, JOB_TRACE_PREFIX, Job, JobQueue
from forensics.storage import get_storage
from forensics.storage_base import StorageBase
from forensics.tracing import trace_context

logger = logging.getLogger(__name__)

#: A long-running worker looks for expired jobs at most this often.
_CLEANUP_INTERVAL_SECONDS = 3600.0
_COMPLETION_ATTEMPTS = 3


class _ClaimLost(Exception):
    """The worker no longer owns the queue claim."""


def _job_result(trace: Trace, diagnosis: Diagnosis) -> dict[str, Any]:
    return {
        "trace_id": trace.trace_id,
        "diagnosis_id": diagnosis.diagnosis_id,
        "root_cause_step": diagnosis.root_cause_step,
        "status": trace.status.value,
    }


async def process_document(
    pipeline: Pipeline,
    storage: StorageBase,
    *,
    doc_id: str,
    doc_text: str,
    expected_type: str | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    document_revision_id: str | None = None,
    trace_id: str | None = None,
    before_persist: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run the pipeline on one document and persist the trace and diagnosis.

    Shared by the API's synchronous mode and by the worker. The tenant is passed
    in and stamped on both records: a job enqueued by tenant A must not write a
    record that tenant B can read.
    """
    document = Document(content=doc_text)
    with trace_context(trace_id=trace_id, document_id=doc_id, tenant_id=tenant_id) as ctx:
        await pipeline.run(document, document_id=doc_id)
        trace = ctx.trace

    if trace is None:
        raise RuntimeError("pipeline produced no trace")

    # Analyze *before* `save_trace`: finalize_trace redacts the trace in place
    # when PII_REDACTION_ENABLED is on, and an entity-grounding check run against
    # a redacted payload flags every real entity as a hallucination. The
    # diagnosis is scrubbed at its own write boundary (`create_diagnosis`).
    #
    # Off the event loop: the analyzer does O(N·M) fuzzy matching per entity and,
    # with JUDGE_ENABLED, blocks on a thread-pool future. Running it inline
    # stalled every other task in the worker's `asyncio.gather` batch.
    from forensics.eval_simple import document_ground_truth
    from forensics.models import DocumentType

    resolved_expected = expected_type or document_ground_truth(doc_id)
    if resolved_expected:
        with contextlib.suppress(ValueError):
            trace.expected_type = DocumentType(resolved_expected)

    diagnosis = await asyncio.to_thread(analyze_trace, trace, doc_text, resolved_expected)
    diagnosis.tenant_id = tenant_id
    if trace_id is not None:
        diagnosis.diagnosis_id = trace_id + JOB_DIAGNOSIS_SUFFIX
    if before_persist is not None:
        before_persist()
    trace.document_revision_id = document_revision_id or persist_document_revision(
        doc_id, doc_text, tenant_id
    )
    if trace.document_revision_id is None:
        raise OSError("Could not persist the document revision")
    storage.save_trace(trace)
    storage.create_diagnosis(diagnosis)

    return _job_result(trace, diagnosis)


class PipelineWorker:
    """Claims and processes jobs until stopped."""

    def __init__(
        self,
        storage: StorageBase,
        queue: JobQueue,
        pipeline: Pipeline | None = None,
        worker_id: str | None = None,
    ) -> None:
        settings = get_settings()
        self.storage = storage
        self.queue = queue
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.concurrency = settings.queue_worker_concurrency
        self.poll_interval = settings.queue_poll_interval
        self.job_ttl = settings.queue_job_ttl
        self.stall_timeout = settings.queue_stall_timeout
        # Injected by tests; `run()` builds one from a real LLM client otherwise.
        self._pipeline = pipeline
        self._running = False

    # --- lifecycle ---

    def stop(self) -> None:
        """Ask `run()` to exit after the current batch."""
        self._running = False

    def _on_signal(self, *_: Any) -> None:
        logger.info("Shutdown signal received; finishing the current batch")
        self.stop()

    def install_signal_handlers(self) -> bool:
        """Register SIGTERM/SIGINT handlers if this thread can own them."""
        if threading.current_thread() is not threading.main_thread():
            return False
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self._on_signal)
        except (NotImplementedError, RuntimeError, ValueError):
            # No running loop, or a platform without signalfd support.
            return False
        return True

    # --- work ---

    async def run_once(self, pipeline: Pipeline) -> int:
        """Claim and process one batch. Returns how many jobs ran."""
        jobs = self.queue.dequeue(self.worker_id, self.concurrency, self.stall_timeout)
        if not jobs:
            return 0
        await asyncio.gather(*(self._process_job(pipeline, job) for job in jobs))
        return len(jobs)

    async def _process_job(self, pipeline: Pipeline, job: Job) -> None:
        # Start heartbeat task
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(job))
        try:
            try:
                result = await self._get_or_process_result(pipeline, job)
            except _ClaimLost:
                logger.info("Job %s lost its claim before persistence", job.job_id)
                return
            except Exception as error:
                logger.exception("Job %s failed", job.job_id)
                try:
                    status = self.queue.fail(
                        job.job_id,
                        f"{type(error).__name__}: {error}",
                        claim_started_at=job.started_at,
                    )
                except Exception:
                    # Bookkeeping must never take the worker down: the job stays
                    # `running` and the loop keeps serving other jobs.
                    logger.exception("Could not record the failure of job %s", job.job_id)
                else:
                    logger.info("Job %s recorded as %s", job.job_id, status.value)
                return

            await self._complete_job(job, result)
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)

    async def _get_or_process_result(self, pipeline: Pipeline, job: Job) -> dict[str, Any]:
        trace_id = JOB_TRACE_PREFIX + job.job_id
        # A previous worker may have saved the work but lost the final queue
        # update. Recover the tenant's result before resolving any source text.
        trace = self.storage.get_trace(trace_id, tenant_id=job.tenant_id)
        if trace is not None:
            diagnosis = self.storage.get_diagnosis(
                trace_id + JOB_DIAGNOSIS_SUFFIX, tenant_id=job.tenant_id
            )
            if diagnosis is not None:
                return _job_result(trace, diagnosis)

        doc_id = job.payload["doc_id"]
        doc_text = job.payload.get("doc_text")
        revision_id = job.payload.get("document_revision_id")
        if doc_text is None:
            if revision_id is None:
                doc_text = read_document(doc_id, job.tenant_id)
            else:
                doc_text = read_document_revision(doc_id, revision_id, job.tenant_id)
        if doc_text is None:
            raise ValueError(f"Document {doc_id!r} is not resolvable for job {job.job_id}")

        def require_claim() -> None:
            if not self._renew_claim(job):
                raise _ClaimLost

        return await process_document(
            pipeline,
            self.storage,
            doc_id=doc_id,
            doc_text=doc_text,
            expected_type=job.payload.get("expected_type"),
            tenant_id=job.tenant_id,
            document_revision_id=revision_id,
            trace_id=trace_id,
            before_persist=require_claim,
        )

    async def _complete_job(self, job: Job, result: dict[str, Any]) -> None:
        for attempt in range(_COMPLETION_ATTEMPTS):
            try:
                # A false result means the claim has already ended. This also
                # covers a successful commit followed by a connection error.
                await asyncio.to_thread(
                    self.queue.complete, job.job_id, result, claim_started_at=job.started_at
                )
                return
            except Exception:
                logger.exception("Could not complete job %s (attempt %d)", job.job_id, attempt + 1)
                if attempt + 1 < _COMPLETION_ATTEMPTS:
                    await asyncio.sleep(min(self.poll_interval, 1.0))

    def _renew_claim(self, job: Job) -> bool:
        return self.queue.heartbeat(
            job.job_id, self.worker_id, self.stall_timeout, claim_started_at=job.started_at
        )

    async def _heartbeat_loop(self, job: Job) -> None:
        """Periodically extend the claim expiration for a running job."""
        # Heartbeat at 1/3 of the stall timeout, so we have 2 intervals of grace
        interval = self.stall_timeout / 3
        while True:
            await asyncio.sleep(interval)
            try:
                if not await asyncio.to_thread(self._renew_claim, job):
                    return
            except Exception:
                logger.exception("Could not renew the claim for job %s", job.job_id)

    async def run(self) -> None:
        """Process jobs until `stop()` or a termination signal.

        `run()` owns the loop's lifetime: it sets the flag at the start, so a
        `stop()` issued before it is meaningless rather than a silent no-op that
        leaves the loop running forever.
        """
        self._running = True
        if not self.install_signal_handlers():
            logger.info("Signal handlers unavailable; stop() or SIGKILL only")

        if self._pipeline is not None:
            await self._loop(self._pipeline)
            return

        async with using_llm_client() as client:
            await self._loop(Pipeline(client=client))

    async def _loop(self, pipeline: Pipeline) -> None:
        logger.info(
            "Worker %s polling (concurrency=%d, interval=%.2fs, stall_timeout=%ds)",
            self.worker_id,
            self.concurrency,
            self.poll_interval,
            self.stall_timeout,
        )
        last_cleanup = time.monotonic()
        last_reaper = time.monotonic()
        reaper_interval = max(self.stall_timeout, 60)  # Run reaper at least every stall_timeout
        while self._running:
            try:
                processed = await self.run_once(pipeline)
            except Exception:
                logger.exception("Could not process queue batch")
                processed = 0
            if processed == 0:
                await asyncio.sleep(self.poll_interval)
            now = time.monotonic()
            if self.job_ttl and now - last_cleanup >= _CLEANUP_INTERVAL_SECONDS:
                try:
                    removed = self.queue.cleanup(self.job_ttl)
                    if removed:
                        logger.info("Cleaned up %d expired jobs", removed)
                except Exception:
                    logger.exception("Could not clean up expired queue jobs")
                last_cleanup = now
            # Run reaper to reclaim stalled jobs from other workers
            if now - last_reaper >= reaper_interval:
                try:
                    reclaimed = self.queue.reclaim_stalled_jobs(self.stall_timeout)
                    if reclaimed:
                        logger.info("Reclaimed %d stalled jobs", reclaimed)
                except Exception:
                    logger.exception("Could not reclaim stalled queue jobs")
                last_reaper = now


async def run_worker() -> None:
    """Entry point for the `forensics worker start` command."""
    from forensics.queue import get_queue

    worker = PipelineWorker(get_storage(), get_queue())
    await worker.run()


__all__ = ["PipelineWorker", "process_document", "run_worker"]
