"""PostgreSQL backend operational tests.

Prove what `docs/limitations.md` §18 leaves unproven for a live server:
connection-pool sizing under load, recovery from a killed backend connection,
idempotent shutdown, and that a long-running transaction does not wedge the
pool.

These need a live server. Set `FORENSICS_TEST_POSTGRES_URL` and run
`make test-postgres-ops`; without it the module skips so the default suite
stays hermetic.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from forensics.config import reset_settings
from forensics.models import DEFAULT_TENANT_ID, Span, Trace

if TYPE_CHECKING:
    from forensics.storage_postgres import PostgresStorage

PG_URL = os.environ.get("FORENSICS_TEST_POSTGRES_URL", "")

if PG_URL:
    try:
        import asyncpg  # noqa: F401
    except ImportError:  # pragma: no cover - depends on the environment
        pytest.skip(
            "asyncpg is not installed: pip install -e '.[postgres]'",
            allow_module_level=True,
        )

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not PG_URL,
        reason="set FORENSICS_TEST_POSTGRES_URL to run the PostgreSQL ops tests",
    ),
]


def _span(trace_id: str) -> Span:
    return Span(
        trace_id=trace_id,
        step_name="extraction",
        input_json="{}",
        output_json="{}",
        model_id="m",
        provider="p",
        prompt="p",
        raw_response="r",
        status="success",
    )


def _trace(document_id: str = "d1") -> Trace:
    trace = Trace(document_id=document_id, tenant_id=DEFAULT_TENANT_ID)
    trace.spans.append(_span(trace.trace_id))
    return trace


@pytest.fixture(autouse=True)
def postgres_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", PG_URL)


@pytest.fixture
def storage() -> Iterator[PostgresStorage]:
    from forensics.storage_postgres import PostgresStorage

    reset_settings()
    st = PostgresStorage()
    try:
        yield st
    finally:
        st.close()
        reset_settings()


# --- 1. Pool exhaustion: small max, concurrent ops queue and succeed ---------


def test_pool_exhaustion_queues_and_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a tiny pool max, concurrent operations still all complete.

    The pool queues waiters instead of deadlocking, so a burst of concurrent
    requests cannot wedge the backend.
    """
    monkeypatch.setenv("PG_POOL_MIN", "0")
    monkeypatch.setenv("PG_POOL_MAX", "2")
    from forensics.storage_postgres import PostgresStorage

    reset_settings()
    st = PostgresStorage()
    try:
        n = 25

        def save(i: int) -> Path:
            return st.save_trace(_trace(f"doc_pool_exhaust_{i}"))

        with ThreadPoolExecutor(max_workers=n) as pool:
            futures = [pool.submit(save, i) for i in range(n)]
            results = [future.result() for future in futures]

        assert all(r is not None for r in results), "a pooled operation returned None"
        assert st.list_traces() is not None
    finally:
        st.close()
        reset_settings()


def test_concurrent_requests_share_a_new_rate_limit_bucket(
    storage: PostgresStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forensics import rate_limit

    monkeypatch.setenv("RATE_LIMIT_REQUESTS_PER_MINUTE", "1")
    monkeypatch.setenv("RATE_LIMIT_BURST", "1")
    reset_settings()
    monkeypatch.setattr(rate_limit, "get_storage", lambda: storage)
    limiter = rate_limit.RateLimiter()
    tenant_id = uuid4().hex
    request_count = 8
    ready = Barrier(request_count, timeout=10)

    def consume() -> bool:
        ready.wait()
        allowed, _ = limiter.try_consume(tenant_id)
        return allowed

    with ThreadPoolExecutor(max_workers=request_count) as pool:
        requests = [pool.submit(consume) for _ in range(request_count)]
        assert sum(request.result() for request in requests) == 2


# --- 2. Connection kill: next operation reconnects ---------------------------


def test_connection_kill_reconnects(storage: PostgresStorage) -> None:
    """Terminating a backend connection does not wedge the pool.

    A killed idle connection is discarded by the pool; the next operation
    acquires a fresh connection and succeeds.
    """
    storage.save_trace(_trace())

    async def _kill() -> None:
        p = await storage._get_pool()
        async with p.acquire() as conn:
            pid = conn.get_server_pid()
        import asyncpg

        admin = await asyncpg.connect(PG_URL)
        try:
            # Without a timeout PostgreSQL acknowledges signal delivery while the
            # old connection can still be terminating when the pool acquires it.
            assert await admin.fetchval("SELECT pg_terminate_backend($1, 5000)", pid)
        finally:
            await admin.close()

    storage._run_coro(_kill())

    # Next operation must succeed on a fresh connection.
    trace = storage.save_trace(_trace())
    assert trace is not None
    assert storage.list_traces() is not None


# --- 3. close() twice is idempotent; rebuild after close works ---------------


def test_close_twice_is_idempotent(storage: PostgresStorage) -> None:
    storage.close()
    storage.close()  # must not raise


def test_rebuild_after_close_works(storage: PostgresStorage) -> None:
    storage.close()
    # A subsequent operation rebuilds the pool and loop.
    trace = storage.save_trace(_trace())
    assert trace is not None
    assert storage.list_traces() is not None


# --- 4. Long-running transaction does not permanently wedge the pool ---------


def test_long_running_transaction_does_not_wedge_pool(storage: PostgresStorage) -> None:
    """An idle-in-transaction connection is released back to the pool.

    A transaction that is left open (the pathological case a misbehaved caller
    could create) is released when the connection returns to the pool, so a
    later operation on a different connection still completes.
    """

    async def _open_and_close() -> None:
        p = await storage._get_pool()
        async with p.acquire() as conn:
            # Begin a transaction but never commit/rollback; releasing the
            # connection returns it to the pool in an idle-in-transaction state.
            await conn.execute("BEGIN")
            await conn.execute("SELECT 1")

    storage._run_coro(_open_and_close())

    # The pool must still serve a fresh operation.
    trace = storage.save_trace(_trace())
    assert trace is not None
