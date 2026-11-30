"""Exercise spend reservations without contacting a live provider."""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from forensics.config import ModelConfig
from forensics.llm import NIMClient, SpendCapExceededError, SpendLedgerError, SpendTracker

_MESSAGES = [{"role": "user", "content": "Synthetic invoice"}]
_MODEL = ModelConfig(
    model_id="test/fixture",
    provider="test",
    family="test",
    max_tokens=1000,
    price_in_per_1m=1.0,
    price_out_per_1m=1000.0,
)
_COMPLETION = {
    "choices": [{"message": {"content": "Result"}}],
    "usage": {"prompt_tokens": 50, "completion_tokens": 100},
}
_ACTUAL_COST = 0.10005


def _client(
    path: Path,
    handler: Callable[[httpx.Request], Awaitable[httpx.Response] | httpx.Response],
) -> NIMClient:
    return NIMClient(
        cache_dir=path.parent / "cache",
        spend_file=path,
        transport=httpx.MockTransport(handler),
        retry_base_delay=0,
        max_retries=1,
    )


@pytest.mark.parametrize(("same_run", "cap_type"), [(False, "global"), (True, "per_run")])
async def test_in_flight_call_reserves_budget(
    tmp_path: Path, same_run: bool, cap_type: str
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    sent = 0

    async def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        entered.set()
        await release.wait()
        return httpx.Response(200, json=_COMPLETION)

    path = tmp_path / "spend.json"
    first = _client(path, provider)
    second = first if same_run else _client(path, provider)
    for client in (first, second):
        client.spend_tracker.cap_global_usd = 3.0 if same_run else 1.25
        client.spend_tracker.cap_per_run_usd = 1.25 if same_run else 3.0
    token = first.spend_tracker.begin_run()
    active = asyncio.create_task(first._make_request(_MODEL, _MESSAGES))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        with pytest.raises(SpendCapExceededError) as error:
            await asyncio.wait_for(second._make_request(_MODEL, _MESSAGES), timeout=2)
        assert error.value.cap_type == f"preflight_{cap_type}"
        assert sent == 1
        release.set()
        await active
        await second._make_request(_MODEL, _MESSAGES)
        assert second.spend_tracker.global_spend_usd == pytest.approx(2 * _ACTUAL_COST)
        if same_run:
            assert first.spend_tracker.run_spend_usd == pytest.approx(2 * _ACTUAL_COST)
    finally:
        release.set()
        await active
        first.spend_tracker.end_run(token)
        await first.close()
        await second.close()


def test_reserved_spend_is_visible_to_another_process(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    path.write_text(json.dumps({"global_spend_usd": 0.1}), encoding="utf-8")
    tracker = SpendTracker(2.0, 1.0, path)
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from forensics.llm import SpendCapExceededError, SpendTracker\n"
        "tracker = SpendTracker(2, 1, Path(sys.argv[1]))\n"
        "try:\n"
        "    with tracker.reserve(0.4):\n"
        "        pass\n"
        "except SpendCapExceededError as exc:\n"
        "    print(exc.cap_type)\n"
    )

    with tracker.reserve(0.7) as charge:
        proc = subprocess.run(
            [sys.executable, "-c", script, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.stdout.strip() == "preflight_global"
        charge.cost_usd = 0.2
    assert SpendTracker(2.0, 1.0, path).global_spend_usd == pytest.approx(0.3)


def test_process_interruption_retains_in_flight_budget(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from forensics.llm import SpendTracker\n"
        "with SpendTracker(2, 1, Path(sys.argv[1])).reserve(0.7):\n"
        "    os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", script, str(path)], check=True, timeout=10)

    tracker = SpendTracker(2.0, 1.0, path)
    with pytest.raises(SpendCapExceededError, match="global"), tracker.reserve(0.4):
        pytest.fail("A restarted process released an unsettled request")
    assert tracker.global_spend_usd == 0.0


@pytest.mark.parametrize("initial", ["unreadable JSON", '{"global_spend_usd": -1}'])
async def test_invalid_ledger_stops_dispatch(tmp_path: Path, initial: str) -> None:
    path = tmp_path / "spend.json"
    path.write_text(initial, encoding="utf-8")
    calls = 0

    def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_COMPLETION)

    client = _client(path, provider)
    client.spend_tracker.cap_per_run_usd = 2.0
    try:
        with pytest.raises(SpendLedgerError, match="spend ledger"):
            await client._make_request(_MODEL, _MESSAGES)
        assert calls == 0
        assert path.read_text(encoding="utf-8") == initial
    finally:
        await client.close()


async def test_known_rejection_releases_reservation_before_retry(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    calls = 0

    def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, json={"error": "Busy"})
        return httpx.Response(200, json=_COMPLETION)

    client = _client(path, provider)
    client.spend_tracker.cap_global_usd = 1.25
    client.spend_tracker.cap_per_run_usd = 1.25
    try:
        await client._make_request(_MODEL, _MESSAGES)
        assert calls == 2
        assert client.spend_tracker.global_spend_usd == pytest.approx(_ACTUAL_COST)
    finally:
        await client.close()


@pytest.mark.parametrize("fail_before_dispatch", [True, False])
async def test_ledger_write_error_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_before_dispatch: bool
) -> None:
    path = tmp_path / "spend.json"
    calls = 0
    original_replace = os.replace

    def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_COMPLETION)

    def replace(source: Path, target: Path) -> None:
        if target == path and (fail_before_dispatch or calls > 0):
            raise OSError("Storage unavailable")
        original_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)
    client = _client(path, provider)
    client.spend_tracker.cap_per_run_usd = 2.0
    try:
        with pytest.raises(SpendLedgerError, match="update the spend ledger"):
            await client._make_request(_MODEL, _MESSAGES)
        assert calls == (0 if fail_before_dispatch else 1)
        if fail_before_dispatch:
            assert not path.exists()
        else:
            saved = json.loads(path.read_text(encoding="utf-8"))
            assert saved["global_spend_usd"] == 0.0
            assert list(saved["reservations"].values()) == [
                client.estimate_call_cost(_MODEL, _MESSAGES, _MODEL.max_tokens)
            ]
        assert not list(tmp_path.glob(".spend.json.*"))
    finally:
        await client.close()


async def test_request_cancelled_after_dispatch_keeps_reserved_estimate(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    entered = asyncio.Event()

    async def provider(_request: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Future()
        raise AssertionError("The provider request should have been cancelled")

    client = _client(path, provider)
    client.spend_tracker.cap_per_run_usd = 2.0
    request = asyncio.create_task(client._make_request(_MODEL, _MESSAGES))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert client.spend_tracker.global_spend_usd == pytest.approx(
            client.estimate_call_cost(_MODEL, _MESSAGES, _MODEL.max_tokens)
        )
    finally:
        if not request.done():
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        await client.close()


async def test_ambiguous_provider_failure_keeps_estimate_for_next_retry(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    calls = 0

    def provider(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"error": "Service failed"})

    client = _client(path, provider)
    client.spend_tracker.cap_global_usd = 1.25
    client.spend_tracker.cap_per_run_usd = 2.5
    try:
        with pytest.raises(SpendCapExceededError, match="global"):
            await client._make_request(_MODEL, _MESSAGES)
        assert calls == 1
        assert client.spend_tracker.global_spend_usd == pytest.approx(
            client.estimate_call_cost(_MODEL, _MESSAGES, _MODEL.max_tokens)
        )
    finally:
        await client.close()


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"prompt_tokens": None, "completion_tokens": 100},
        {"prompt_tokens": -10, "completion_tokens": 100},
    ],
)
async def test_success_with_unusable_usage_keeps_estimate(tmp_path: Path, usage: dict) -> None:
    client = _client(
        tmp_path / "spend.json",
        lambda _request: httpx.Response(200, json={**_COMPLETION, "usage": usage}),
    )
    client.spend_tracker.cap_per_run_usd = 2.0
    try:
        await client._make_request(_MODEL, _MESSAGES)
        assert client.spend_tracker.global_spend_usd == pytest.approx(
            client.estimate_call_cost(_MODEL, _MESSAGES, _MODEL.max_tokens)
        )
    finally:
        await client.close()
