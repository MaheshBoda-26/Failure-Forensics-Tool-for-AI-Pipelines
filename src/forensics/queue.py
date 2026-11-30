"""SQLite and PostgreSQL-backed job queue (spec 07).

The queue lives in the same SQLite file (or PostgreSQL database when
`DATABASE_URL` is set) as the traces and the relational tables, in WAL mode on
SQLite, so a worker fleet needs no broker: claiming a job is a single atomic
`UPDATE ... RETURNING`, and two workers polling at the same instant cannot
claim the same row. `busy_timeout` is set so a concurrent writer waits instead of
raising `database is locked`.

Two deliberate differences from the spec's sketch:

* `Job` is a pydantic model for internal queue records, including their payload.
* A job's payload is cleared when the job reaches a terminal state. The payload
  carries the raw document text the pipeline is about to process. It is the
  pipeline's *input*, and redacting it would change what the model sees, so it is
  stored verbatim for the job's lifetime. Clearing at `completed`/`failed` bounds
  that window to the job instead of `QUEUE_JOB_TTL` (24h by default); it does not
  mean the plaintext was never written, and it is not secure erasure — SQLite
  keeps WAL and freelist pages. `docs/limitations.md` §5 and the spec 03
  implementation notes state this as the shipped guarantee. Retries keep it.
"""

import json
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, Field

from forensics.config import get_settings

#: Payload retained for a finished job: empty, never the document text.
_CLEARED_PAYLOAD = "{}"
JOB_TRACE_PREFIX = "job-"
JOB_DIAGNOSIS_SUFFIX = "-diagnosis"


def _recover_completed_jobs_sql(
    *, completed: str, now: str, empty: str, stalled: str, json_object: str
) -> str:
    # This trace and diagnosis pair is the durable output of one worker job.
    # A manual re-diagnosis uses a different ID and cannot replace the result.
    return f"""
        UPDATE job_queue
        SET status = {completed}, completed_at = {now}, payload = {empty},
            error = NULL, claim_expires_at = NULL,
            result = {json_object}(
                'trace_id', trace.trace_id,
                'diagnosis_id', diagnosis.diagnosis_id,
                'root_cause_step', diagnosis.root_cause_step,
                'status', trace.status
            )
        FROM traces AS trace
        JOIN diagnoses AS diagnosis
            ON diagnosis.trace_id = trace.trace_id AND diagnosis.tenant_id = trace.tenant_id
            AND diagnosis.diagnosis_id = trace.trace_id || '{JOB_DIAGNOSIS_SUFFIX}'
        WHERE {stalled} AND job_queue.attempts >= job_queue.max_attempts
            AND trace.trace_id = '{JOB_TRACE_PREFIX}' || job_queue.job_id
            AND trace.tenant_id = job_queue.tenant_id
    """


_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS job_queue (
        job_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        status TEXT NOT NULL,
        priority INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        result TEXT,
        error TEXT,
        worker_id TEXT,
        attempts INTEGER DEFAULT 0,
        max_attempts INTEGER DEFAULT 3,
        claim_expires_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_job_queue_status "
    "ON job_queue(status, priority DESC, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_job_queue_tenant ON job_queue(tenant_id)",
    "CREATE INDEX IF NOT EXISTS idx_job_queue_claim_expires ON job_queue(claim_expires_at)",
)


def _format_iso_dt(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _preserve_doc_reference(tenant_id: str, raw_payload: Any) -> str | None:
    """Persist uploaded doc_text (if any) and return a reference JSON for dead-letter requeue."""
    try:
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    doc_id = payload.get("doc_id")
    if not isinstance(doc_id, str) or not doc_id:
        return None
    doc_text = payload.get("doc_text")
    revision_id = payload.get("document_revision_id")
    if revision_id is None and isinstance(doc_text, str) and doc_text:
        from forensics.documents import persist_document_revision

        revision_id = persist_document_revision(doc_id, doc_text, tenant_id)
        if revision_id is None:
            return None
    reference = {"doc_id": doc_id, "expected_type": payload.get("expected_type")}
    if isinstance(revision_id, str):
        reference["document_revision_id"] = revision_id
    return json.dumps(reference)


class JobStatus(StrEnum):
    """Lifecycle of a queued job."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"


class Job(BaseModel):
    """One queued pipeline run."""

    job_id: str
    tenant_id: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: JobStatus
    priority: int = 0
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    worker_id: str | None = None
    attempts: int = 0
    max_attempts: int = 3
    claim_expires_at: str | None = None


class JobQueue:
    """Create, claim, and finish jobs in SQLite or PostgreSQL."""

    def __init__(self, db_path: Path | None = None, job_ttl: int | None = None) -> None:
        from forensics.storage import _should_use_postgres

        self._use_postgres = db_path is None and _should_use_postgres()
        if db_path is None and not self._use_postgres:
            from forensics.config import get_operational_settings

            db_path = get_operational_settings().db_path
        self.db_path = db_path or Path("data/forensics.db")
        self.job_ttl = job_ttl
        if not self._use_postgres:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    # --- plumbing ---

    def _init_schema(self) -> None:
        with self._conn() as conn:
            # Ensure legacy tables created before claim_expires_at existed gain the column
            existing_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "job_queue" in existing_tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(job_queue)").fetchall()}
                if "claim_expires_at" not in cols:
                    conn.execute("ALTER TABLE job_queue ADD COLUMN claim_expires_at TEXT")
            for statement in _SCHEMA:
                conn.execute(statement)

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        """Connection with WAL and a busy timeout.

        The timeout is what makes concurrent workers viable: without it, the
        second writer to touch the file gets `database is locked` instead of
        waiting its turn.
        """
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_job(row: Any, cols: list[str] | None = None) -> Job:
        data = dict(zip(cols, row, strict=False)) if cols is not None else dict(row)
        raw_payload = data.get("payload")
        if isinstance(raw_payload, str):
            data["payload"] = json.loads(raw_payload or "{}")
        elif raw_payload is None:
            data["payload"] = {}

        raw_result = data.get("result")
        if isinstance(raw_result, str):
            data["result"] = json.loads(raw_result) if raw_result else None

        for ts_field in ("created_at", "started_at", "completed_at", "claim_expires_at"):
            if ts_field in data:
                data[ts_field] = _format_iso_dt(data[ts_field])
            elif ts_field == "claim_expires_at":
                data["claim_expires_at"] = None
        return Job.model_validate(data)

    # --- producer ---

    def enqueue(
        self,
        tenant_id: str,
        payload: dict[str, Any],
        priority: int = 0,
        max_attempts: int = 3,
    ) -> Job:
        """Add a job and return it (with its generated `job_id`)."""
        if not tenant_id:
            raise ValueError("tenant_id must be non-empty")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

        now_dt = datetime.now(UTC)
        job = Job(
            job_id=uuid.uuid4().hex[:16],
            tenant_id=tenant_id,
            payload=payload,
            status=JobStatus.PENDING,
            priority=priority,
            created_at=now_dt.isoformat(),
            max_attempts=max_attempts,
        )
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_enqueue() -> None:
                async with storage._conn() as conn:
                    await conn.execute(
                        """
                        INSERT INTO job_queue
                        (job_id, tenant_id, payload, status, priority, created_at, max_attempts)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        """,
                        job.job_id,
                        job.tenant_id,
                        json.dumps(job.payload),
                        job.status.value,
                        job.priority,
                        now_dt,
                        job.max_attempts,
                    )

            storage._run_coro(_pg_enqueue())
            return job

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO job_queue
                (job_id, tenant_id, payload, status, priority, created_at, max_attempts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    job.tenant_id,
                    json.dumps(job.payload),
                    job.status.value,
                    job.priority,
                    job.created_at,
                    job.max_attempts,
                ),
            )
        return job

    # --- consumer ---

    def dequeue(self, worker_id: str, concurrency: int = 1, stall_timeout: int = 300) -> list[Job]:
        """Atomically claim up to `concurrency` pending jobs, highest priority first.

        A positive per-tenant cap limits concurrent running jobs. Pending work
        stays eligible whenever a tenant has an available slot.
        """
        claimed: list[Job] = []
        now_dt = datetime.now(UTC)
        expires_at = now_dt + timedelta(seconds=stall_timeout)
        settings = get_settings()
        cap = settings.queue_max_inflight_per_tenant

        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_dequeue() -> list[Job]:
                rows_claimed: list[Job] = []
                async with storage._conn() as conn, conn.transaction():
                    if cap > 0:
                        # Serialize capacity checks across workers. SKIP LOCKED alone
                        # only protects the selected job, not the tenant's slot.
                        await conn.execute("LOCK TABLE job_queue IN SHARE ROW EXCLUSIVE MODE")
                    for _ in range(max(concurrency, 0)):
                        if cap > 0:
                            row = await conn.fetchrow(
                                """
                                UPDATE job_queue
                                SET status = $1, started_at = $2, worker_id = $3,
                                    attempts = attempts + 1, claim_expires_at = $4
                                WHERE job_id = (
                                    SELECT job_id FROM job_queue
                                    WHERE status = $5
                                      AND tenant_id NOT IN (
                                          SELECT tenant_id FROM job_queue
                                          WHERE status = $6
                                          GROUP BY tenant_id
                                          HAVING COUNT(*) >= $7
                                      )
                                    ORDER BY priority DESC, created_at
                                    FOR UPDATE SKIP LOCKED
                                    LIMIT 1
                                )
                                RETURNING *
                                """,
                                JobStatus.RUNNING.value,
                                now_dt,
                                worker_id,
                                expires_at,
                                JobStatus.PENDING.value,
                                JobStatus.RUNNING.value,
                                cap,
                            )
                        else:
                            row = await conn.fetchrow(
                                """
                                UPDATE job_queue
                                SET status = $1, started_at = $2, worker_id = $3,
                                    attempts = attempts + 1, claim_expires_at = $4
                                WHERE job_id = (
                                    SELECT job_id FROM job_queue
                                    WHERE status = $5
                                    ORDER BY priority DESC, created_at
                                    FOR UPDATE SKIP LOCKED
                                    LIMIT 1
                                )
                                RETURNING *
                                """,
                                JobStatus.RUNNING.value,
                                now_dt,
                                worker_id,
                                expires_at,
                                JobStatus.PENDING.value,
                            )
                        if row is None:
                            break
                        rows_claimed.append(self._row_to_job(row))
                return rows_claimed

            return list(storage._run_coro(_pg_dequeue()))

        with self._conn() as conn:
            for _ in range(max(concurrency, 0)):
                if cap > 0:
                    cursor = conn.execute(
                        """
                        UPDATE job_queue
                        SET status = ?, started_at = ?, worker_id = ?, attempts = attempts + 1,
                            claim_expires_at = ?
                        WHERE job_id = (
                            SELECT job_id FROM job_queue
                            WHERE status = ?
                              AND tenant_id NOT IN (
                                  SELECT tenant_id FROM job_queue
                                  WHERE status = ?
                                  GROUP BY tenant_id
                                  HAVING COUNT(*) >= ?
                              )
                            ORDER BY priority DESC, created_at
                            LIMIT 1
                        )
                        RETURNING *
                        """,
                        (
                            JobStatus.RUNNING.value,
                            datetime.now(UTC).isoformat(),
                            worker_id,
                            expires_at.isoformat(),
                            JobStatus.PENDING.value,
                            JobStatus.RUNNING.value,
                            cap,
                        ),
                    )
                else:
                    cursor = conn.execute(
                        """
                        UPDATE job_queue
                        SET status = ?, started_at = ?, worker_id = ?, attempts = attempts + 1,
                            claim_expires_at = ?
                        WHERE job_id = (
                            SELECT job_id FROM job_queue
                            WHERE status = ?
                            ORDER BY priority DESC, created_at
                            LIMIT 1
                        )
                        RETURNING *
                        """,
                        (
                            JobStatus.RUNNING.value,
                            datetime.now(UTC).isoformat(),
                            worker_id,
                            expires_at.isoformat(),
                            JobStatus.PENDING.value,
                        ),
                    )
                row = cursor.fetchone()
                if row is None:
                    break
                claimed.append(self._row_to_job(row, [d[0] for d in cursor.description]))
        return claimed

    def complete(
        self, job_id: str, result: dict[str, Any], *, claim_started_at: str | None = None
    ) -> bool:
        """Complete a job and clear its payload. Reject stale claims."""
        now_dt = datetime.now(UTC)
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_complete() -> bool:
                async with storage._conn() as conn:
                    res = await conn.execute(
                        """
                        UPDATE job_queue
                        SET status = $1, completed_at = $2, result = $3, payload = $4,
                            error = NULL, claim_expires_at = NULL
                        WHERE job_id = $5 AND ($6::timestamptz IS NULL
                            OR (status = 'running' AND started_at = $6))
                        """,
                        JobStatus.COMPLETED.value,
                        now_dt,
                        json.dumps(result),
                        _CLEARED_PAYLOAD,
                        job_id,
                        datetime.fromisoformat(claim_started_at) if claim_started_at else None,
                    )
                    return str(res).endswith(" 1")

            return bool(storage._run_coro(_pg_complete()))

        with self._conn() as conn:
            cursor = conn.execute(
                """
                UPDATE job_queue
                SET status = ?, completed_at = ?, result = ?, payload = ?, error = NULL,
                    claim_expires_at = NULL
                WHERE job_id = ? AND (? IS NULL OR (status = 'running' AND started_at = ?))
                """,
                (
                    JobStatus.COMPLETED.value,
                    now_dt.isoformat(),
                    json.dumps(result),
                    _CLEARED_PAYLOAD,
                    job_id,
                    claim_started_at,
                    claim_started_at,
                ),
            )
            return cursor.rowcount > 0

    def fail(self, job_id: str, error: str, *, claim_started_at: str | None = None) -> JobStatus:
        """Record a failure, requeueing while attempts remain.

        When `QUEUE_DEAD_LETTER_ENABLED` is true (default) and the job has
        exhausted `max_attempts`, it is marked `dead` instead of `failed` so a
        poison job stops retrying forever. Set `QUEUE_DEAD_LETTER_ENABLED=false`
        to keep the historical `failed` terminal state.
        """
        now_dt = datetime.now(UTC)
        settings = get_settings()
        dead_letter = settings.queue_dead_letter_enabled
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_fail() -> JobStatus:
                async with storage._conn() as conn, conn.transaction():
                    row = await conn.fetchrow(
                        "SELECT attempts, max_attempts, tenant_id, payload, status, started_at "
                        "FROM job_queue WHERE job_id = $1 FOR UPDATE",
                        job_id,
                    )
                    if row is None:
                        raise KeyError(f"Unknown job: {job_id}")
                    if claim_started_at is not None and (
                        row["status"] != JobStatus.RUNNING
                        or _format_iso_dt(row["started_at"]) != claim_started_at
                    ):
                        return JobStatus(row["status"])
                    attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
                    if attempts < max_attempts:
                        await conn.execute(
                            "UPDATE job_queue SET status = $1, error = $2, worker_id = NULL, "
                            "claim_expires_at = NULL WHERE job_id = $3",
                            JobStatus.PENDING.value,
                            error,
                            job_id,
                        )
                        return JobStatus.PENDING

                    terminal = JobStatus.DEAD.value if dead_letter else JobStatus.FAILED.value
                    preserved_ref = (
                        _preserve_doc_reference(str(row["tenant_id"]), row["payload"])
                        if dead_letter
                        else None
                    )
                    await conn.execute(
                        """
                        UPDATE job_queue
                        SET status = $1, completed_at = $2, error = $3, worker_id = NULL,
                            payload = $4, result = COALESCE(result, $5), claim_expires_at = NULL
                        WHERE job_id = $6
                        """,
                        terminal,
                        now_dt,
                        error,
                        _CLEARED_PAYLOAD,
                        preserved_ref,
                        job_id,
                    )
                    return JobStatus(terminal)

            return JobStatus(storage._run_coro(_pg_fail()))

        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT attempts, max_attempts, tenant_id, payload, status, started_at "
                "FROM job_queue WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown job: {job_id}")

            if claim_started_at is not None and (
                row[4] != JobStatus.RUNNING or row[5] != claim_started_at
            ):
                return JobStatus(row[4])
            attempts, max_attempts = int(row[0]), int(row[1])
            if attempts < max_attempts:
                conn.execute(
                    "UPDATE job_queue SET status = ?, error = ?, worker_id = NULL, "
                    "claim_expires_at = NULL WHERE job_id = ?",
                    (JobStatus.PENDING.value, error, job_id),
                )
                return JobStatus.PENDING

            terminal = JobStatus.DEAD.value if dead_letter else JobStatus.FAILED.value
            preserved_ref = _preserve_doc_reference(str(row[2]), row[3]) if dead_letter else None
            conn.execute(
                """
                UPDATE job_queue
                SET status = ?, completed_at = ?, error = ?, worker_id = NULL, payload = ?,
                    result = COALESCE(result, ?), claim_expires_at = NULL
                WHERE job_id = ?
                """,
                (
                    terminal,
                    now_dt.isoformat(),
                    error,
                    _CLEARED_PAYLOAD,
                    preserved_ref,
                    job_id,
                ),
            )
            return JobStatus(terminal)

    def requeue_dead(self) -> int:
        """Requeue dead-lettered jobs back to pending, restoring preserved doc references."""
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_requeue_dead() -> int:
                async with storage._conn() as conn:
                    res = await conn.execute(
                        """
                        UPDATE job_queue
                        SET status = $1,
                            payload = CASE
                                WHEN payload = $2 AND result IS NOT NULL THEN result
                                ELSE payload
                            END,
                            result = NULL,
                            worker_id = NULL,
                            claim_expires_at = NULL,
                            completed_at = NULL,
                            attempts = 0,
                            error = NULL
                        WHERE status = $3
                        """,
                        JobStatus.PENDING.value,
                        _CLEARED_PAYLOAD,
                        JobStatus.DEAD.value,
                    )
                    return int(str(res).split()[-1])

            return int(storage._run_coro(_pg_requeue_dead()))

        with self._conn() as conn:
            cursor = conn.execute(
                """
                UPDATE job_queue
                SET status = ?,
                    payload = CASE
                        WHEN payload = ? AND result IS NOT NULL THEN result
                        ELSE payload
                    END,
                    result = NULL,
                    worker_id = NULL,
                    claim_expires_at = NULL,
                    completed_at = NULL,
                    attempts = 0,
                    error = NULL
                WHERE status = ?
                """,
                (JobStatus.PENDING.value, _CLEARED_PAYLOAD, JobStatus.DEAD.value),
            )
            return cursor.rowcount

    # --- readers ---

    def get_job(self, job_id: str, tenant_id: str | None = None) -> Job | None:
        """Get one job, optionally scoped to a tenant."""
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_get() -> Job | None:
                sql = "SELECT * FROM job_queue WHERE job_id = $1"
                params: list[Any] = [job_id]
                if tenant_id is not None:
                    sql += " AND tenant_id = $2"
                    params.append(tenant_id)
                async with storage._conn() as conn:
                    row = await conn.fetchrow(sql, *params)
                    return self._row_to_job(row) if row is not None else None

            return cast(Job | None, storage._run_coro(_pg_get()))

        sql = "SELECT * FROM job_queue WHERE job_id = ?"
        params: list[Any] = [job_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        with self._conn() as conn:
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            if row is None:
                return None
            return self._row_to_job(row, [d[0] for d in cursor.description])

    def list_jobs(
        self,
        tenant_id: str | None = None,
        status: JobStatus | None = None,
        limit: int = 100,
    ) -> list[Job]:
        """List jobs, newest first. Both filters are optional."""
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_list() -> list[Job]:
                clauses: list[str] = []
                params: list[Any] = []
                idx = 1
                if tenant_id is not None:
                    clauses.append(f"tenant_id = ${idx}")
                    params.append(tenant_id)
                    idx += 1
                if status is not None:
                    clauses.append(f"status = ${idx}")
                    params.append(status.value)
                    idx += 1
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                params.append(limit)
                async with storage._conn() as conn:
                    rows = await conn.fetch(
                        f"SELECT * FROM job_queue{where} ORDER BY created_at DESC LIMIT ${idx}",
                        *params,
                    )
                    return [self._row_to_job(r) for r in rows]

            return list(storage._run_coro(_pg_list()))

        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)

        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._conn() as conn:
            cursor = conn.execute(
                f"SELECT * FROM job_queue{where} ORDER BY created_at DESC LIMIT ?", params
            )
            cols = [d[0] for d in cursor.description]
            return [self._row_to_job(row, cols) for row in cursor.fetchall()]

    def counts(self, tenant_id: str | None = None) -> dict[str, int]:
        """Job count per status — what an operator dashboard wants."""
        totals = {status.value: 0 for status in JobStatus}
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_counts() -> dict[str, int]:
                async with storage._conn() as conn:
                    if tenant_id is not None:
                        rows = await conn.fetch(
                            "SELECT status, COUNT(*) AS cnt FROM job_queue "
                            "WHERE tenant_id = $1 GROUP BY status",
                            tenant_id,
                        )
                    else:
                        rows = await conn.fetch(
                            "SELECT status, COUNT(*) AS cnt FROM job_queue GROUP BY status"
                        )
                    for row in rows:
                        totals[str(row["status"])] = int(row["cnt"])
                return totals

            return dict(storage._run_coro(_pg_counts()))

        with self._conn() as conn:
            if tenant_id is not None:
                rows = conn.execute(
                    "SELECT status, COUNT(*) FROM job_queue WHERE tenant_id = ? GROUP BY status",
                    (tenant_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT status, COUNT(*) FROM job_queue GROUP BY status"
                ).fetchall()
        for status, count in rows:
            totals[str(status)] = int(count)
        return totals

    def stats(self, tenant_id: str | None = None) -> dict[str, Any]:
        """Queue statistics for an operator dashboard.

        Returns counts by status, the age (in seconds) of the oldest pending job,
        and per-tenant in-flight (pending + running) counts.
        """
        now_dt = datetime.now(UTC)
        stats: dict[str, Any] = {
            "by_status": {status.value: 0 for status in JobStatus},
            "oldest_pending_age_s": None,
            "inflight_per_tenant": {},
        }
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_stats() -> dict[str, Any]:
                async with storage._conn() as conn:
                    if tenant_id is not None:
                        rows = await conn.fetch(
                            "SELECT status, COUNT(*) AS cnt FROM job_queue "
                            "WHERE tenant_id = $1 GROUP BY status",
                            tenant_id,
                        )
                        for row in rows:
                            stats["by_status"][str(row["status"])] = int(row["cnt"])
                        oldest = await conn.fetchval(
                            "SELECT MAX(EXTRACT(EPOCH FROM ($1::timestamptz - created_at))) "
                            "FROM job_queue WHERE status = $2 AND tenant_id = $3",
                            now_dt,
                            JobStatus.PENDING.value,
                            tenant_id,
                        )
                        if oldest is not None:
                            stats["oldest_pending_age_s"] = float(oldest)
                        rows = await conn.fetch(
                            "SELECT tenant_id, COUNT(*) AS cnt FROM job_queue "
                            "WHERE status IN ($1, $2) AND tenant_id = $3 GROUP BY tenant_id",
                            JobStatus.PENDING.value,
                            JobStatus.RUNNING.value,
                            tenant_id,
                        )
                    else:
                        rows = await conn.fetch(
                            "SELECT status, COUNT(*) AS cnt FROM job_queue GROUP BY status"
                        )
                        for row in rows:
                            stats["by_status"][str(row["status"])] = int(row["cnt"])
                        oldest = await conn.fetchval(
                            "SELECT MAX(EXTRACT(EPOCH FROM ($1::timestamptz - created_at))) "
                            "FROM job_queue WHERE status = $2",
                            now_dt,
                            JobStatus.PENDING.value,
                        )
                        if oldest is not None:
                            stats["oldest_pending_age_s"] = float(oldest)
                        rows = await conn.fetch(
                            "SELECT tenant_id, COUNT(*) AS cnt FROM job_queue "
                            "WHERE status IN ($1, $2) GROUP BY tenant_id",
                            JobStatus.PENDING.value,
                            JobStatus.RUNNING.value,
                        )
                    for row in rows:
                        stats["inflight_per_tenant"][row["tenant_id"]] = int(row["cnt"])
                return stats

            return cast(dict[str, Any], storage._run_coro(_pg_stats()))

        with self._conn() as conn:
            if tenant_id is not None:
                rows = conn.execute(
                    "SELECT status, COUNT(*) FROM job_queue WHERE tenant_id = ? GROUP BY status",
                    (tenant_id,),
                ).fetchall()
                for status, count in rows:
                    stats["by_status"][str(status)] = int(count)
                oldest = conn.execute(
                    "SELECT MAX(strftime('%s', ?) - strftime('%s', created_at)) "
                    "FROM job_queue WHERE status = ? AND tenant_id = ?",
                    (now_dt.isoformat(), JobStatus.PENDING.value, tenant_id),
                ).fetchone()
                if oldest and oldest[0] is not None:
                    stats["oldest_pending_age_s"] = float(oldest[0])
                rows = conn.execute(
                    "SELECT tenant_id, COUNT(*) FROM job_queue WHERE status IN (?, ?) "
                    "AND tenant_id = ? GROUP BY tenant_id",
                    (JobStatus.PENDING.value, JobStatus.RUNNING.value, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT status, COUNT(*) FROM job_queue GROUP BY status"
                ).fetchall()
                for status, count in rows:
                    stats["by_status"][str(status)] = int(count)
                oldest = conn.execute(
                    "SELECT MAX(strftime('%s', ?) - strftime('%s', created_at)) "
                    "FROM job_queue WHERE status = ?",
                    (now_dt.isoformat(), JobStatus.PENDING.value),
                ).fetchone()
                if oldest and oldest[0] is not None:
                    stats["oldest_pending_age_s"] = float(oldest[0])
                rows = conn.execute(
                    "SELECT tenant_id, COUNT(*) FROM job_queue WHERE status IN (?, ?) "
                    "GROUP BY tenant_id",
                    (JobStatus.PENDING.value, JobStatus.RUNNING.value),
                ).fetchall()
            for t_id, count in rows:
                stats["inflight_per_tenant"][t_id] = int(count)
        return stats

    # --- housekeeping ---

    def cleanup(self, ttl_seconds: int | None = None) -> int:
        """Delete finished jobs older than the TTL. Returns how many were removed."""
        ttl = ttl_seconds if ttl_seconds is not None else self.job_ttl
        if ttl is None:
            raise ValueError("No TTL configured: pass ttl_seconds or construct with job_ttl")
        cutoff_dt = datetime.now(UTC) - timedelta(seconds=ttl)

        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_cleanup() -> int:
                async with storage._conn() as conn:
                    res = await conn.execute(
                        "DELETE FROM job_queue WHERE status IN ($1, $2, $3) "
                        "AND completed_at IS NOT NULL AND completed_at < $4",
                        JobStatus.COMPLETED.value,
                        JobStatus.FAILED.value,
                        JobStatus.DEAD.value,
                        cutoff_dt,
                    )
                    return int(str(res).split()[-1])

            return int(storage._run_coro(_pg_cleanup()))

        cutoff = cutoff_dt.isoformat()
        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM job_queue WHERE status IN (?, ?, ?) AND completed_at IS NOT NULL "
                "AND completed_at < ?",
                (JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.DEAD.value, cutoff),
            )
            return cursor.rowcount

    def heartbeat(
        self,
        job_id: str,
        worker_id: str,
        stall_timeout: int = 300,
        *,
        claim_started_at: str | None = None,
    ) -> bool:
        """Extend the claim expiration for a job being processed."""
        expires_at = datetime.now(UTC) + timedelta(seconds=stall_timeout)
        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_heartbeat() -> bool:
                async with storage._conn() as conn:
                    res = await conn.execute(
                        """
                        UPDATE job_queue
                        SET claim_expires_at = $1
                        WHERE job_id = $2 AND worker_id = $3 AND status = $4
                          AND ($5::timestamptz IS NULL OR started_at = $5)
                        """,
                        expires_at,
                        job_id,
                        worker_id,
                        JobStatus.RUNNING.value,
                        datetime.fromisoformat(claim_started_at) if claim_started_at else None,
                    )
                    return str(res).endswith(" 1")

            return bool(storage._run_coro(_pg_heartbeat()))

        with self._conn() as conn:
            cursor = conn.execute(
                """
                UPDATE job_queue
                SET claim_expires_at = ?
                WHERE job_id = ? AND worker_id = ? AND status = ? AND (? IS NULL OR started_at = ?)
                """,
                (
                    expires_at.isoformat(),
                    job_id,
                    worker_id,
                    JobStatus.RUNNING.value,
                    claim_started_at,
                    claim_started_at,
                ),
            )
            return cursor.rowcount > 0

    def reclaim_stalled_jobs(self, stall_timeout: int = 300) -> int:
        """Reclaim jobs that have been running past their claim expiration or stall_timeout.

        Finds jobs with status 'running' where `claim_expires_at` is in the past
        (or `claim_expires_at IS NULL` and `started_at < now - stall_timeout`).
        Jobs with remaining attempts (`attempts < max_attempts`) are reset to
        'pending'. On the final attempt, a persisted trace and its worker
        diagnosis recover the result. Other exhausted jobs move to 'failed'.

        Returns the total number of stalled jobs settled or requeued.
        """
        now_dt = datetime.now(UTC)
        cutoff_dt = now_dt - timedelta(seconds=stall_timeout)

        if self._use_postgres:
            from forensics.storage import get_storage

            storage: Any = get_storage()

            async def _pg_reclaim() -> int:
                stalled_cond = (
                    "job_queue.status = $1 AND ("
                    "(claim_expires_at IS NOT NULL AND claim_expires_at < $2) OR "
                    "(claim_expires_at IS NULL AND started_at IS NOT NULL AND started_at < $3)"
                    ")"
                )
                async with storage._conn() as conn, conn.transaction():
                    res_complete = await conn.execute(
                        _recover_completed_jobs_sql(
                            completed="$4",
                            now="$2",
                            empty="$5",
                            stalled=stalled_cond,
                            json_object="jsonb_build_object",
                        ),
                        JobStatus.RUNNING.value,
                        now_dt,
                        cutoff_dt,
                        JobStatus.COMPLETED.value,
                        _CLEARED_PAYLOAD,
                    )
                    res_fail = await conn.execute(
                        f"""
                        UPDATE job_queue
                        SET status = $4, completed_at = $2, worker_id = NULL,
                            claim_expires_at = NULL, payload = $5,
                            error = COALESCE(error, 'Job stalled after exhausting max_attempts')
                        WHERE {stalled_cond} AND attempts >= max_attempts
                        """,
                        JobStatus.RUNNING.value,
                        now_dt,
                        cutoff_dt,
                        JobStatus.FAILED.value,
                        _CLEARED_PAYLOAD,
                    )
                    res_requeue = await conn.execute(
                        f"""
                        UPDATE job_queue
                        SET status = $4, worker_id = NULL, claim_expires_at = NULL
                        WHERE {stalled_cond} AND attempts < max_attempts
                        """,
                        JobStatus.RUNNING.value,
                        now_dt,
                        cutoff_dt,
                        JobStatus.PENDING.value,
                    )
                    return sum(
                        int(str(result).split()[-1])
                        for result in (res_complete, res_fail, res_requeue)
                    )

            return int(storage._run_coro(_pg_reclaim()))

        now = now_dt.isoformat()
        cutoff = cutoff_dt.isoformat()
        stalled_where = (
            "job_queue.status = ? AND ("
            "(claim_expires_at IS NOT NULL AND claim_expires_at < ?) OR "
            "(claim_expires_at IS NULL AND started_at IS NOT NULL AND started_at < ?)"
            ")"
        )
        with self._conn() as conn:
            completed = 0
            can_recover = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM pragma_table_info('traces')
                    WHERE name IN ('trace_id', 'tenant_id', 'status')) = 3
                AND
                    (SELECT COUNT(*) FROM pragma_table_info('diagnoses')
                    WHERE name IN ('diagnosis_id', 'trace_id', 'tenant_id', 'root_cause_step')) = 4
                """
            ).fetchone()[0]
            if can_recover:
                completed = conn.execute(
                    _recover_completed_jobs_sql(
                        completed="?",
                        now="?",
                        empty="?",
                        stalled=stalled_where,
                        json_object="json_object",
                    ),
                    (
                        JobStatus.COMPLETED.value,
                        now,
                        _CLEARED_PAYLOAD,
                        JobStatus.RUNNING.value,
                        now,
                        cutoff,
                    ),
                ).rowcount
            fail_cursor = conn.execute(
                f"""
                UPDATE job_queue
                SET status = ?, completed_at = ?, worker_id = NULL, claim_expires_at = NULL,
                    payload = ?,
                    error = COALESCE(error, 'Job stalled after exhausting max_attempts')
                WHERE {stalled_where} AND attempts >= max_attempts
                """,
                (
                    JobStatus.FAILED.value,
                    now,
                    _CLEARED_PAYLOAD,
                    JobStatus.RUNNING.value,
                    now,
                    cutoff,
                ),
            )
            requeue_cursor = conn.execute(
                f"""
                UPDATE job_queue
                SET status = ?, worker_id = NULL, claim_expires_at = NULL
                WHERE {stalled_where} AND attempts < max_attempts
                """,
                (
                    JobStatus.PENDING.value,
                    JobStatus.RUNNING.value,
                    now,
                    cutoff,
                ),
            )
            return completed + fail_cursor.rowcount + requeue_cursor.rowcount


#: Process-wide queue, shared by the API, the CLI, and the worker.
_queue: JobQueue | None = None


def get_queue() -> JobQueue:
    """Return the process-wide JobQueue, creating it on first use.

    Not at import time: constructing a JobQueue opens (and creates) the SQLite
    file, which as an import side effect broke test isolation for `Storage`.
    """
    global _queue
    if _queue is None:
        from forensics.config import get_operational_settings
        from forensics.storage import _should_use_postgres

        settings = get_operational_settings()
        db_path = None if _should_use_postgres() else settings.db_path
        _queue = JobQueue(db_path, job_ttl=settings.queue_job_ttl)
    return _queue


def reset_queue() -> None:
    """Drop the cached queue (used by tests)."""
    global _queue
    _queue = None


__all__ = ["Job", "JobQueue", "JobStatus", "get_queue", "reset_queue"]
