"""Exercise the live trace artifact path without making provider requests."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from forensics.config import get_settings
from forensics.llm import NIM_DEFAULT_BASE_URL
from tests import test_live as live_smoke


def test_live_smoke_ignores_credentials_for_other_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FORENSICS_LIVE_API_KEY", "sk-test-placeholder")
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-placeholder")
    monkeypatch.setattr(
        live_smoke,
        "dotenv_values",
        lambda _path: {"NVIDIA_API_KEY": "sk-test-placeholder"},  # pragma: allowlist secret
    )
    assert live_smoke._real_api_key() is None


async def test_live_smoke_persists_a_redacted_and_priced_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("JUDGE_ENABLED", "false")
    monkeypatch.setenv("PII_REDACTION_ENABLED", "true")
    monkeypatch.setenv("PIPELINE_MODEL_PRICE_IN", "0.20")
    monkeypatch.setenv("PIPELINE_MODEL_PRICE_OUT", "0.80")
    monkeypatch.setenv("PIPELINE_MODEL_MAX_TOKENS", "4096")
    monkeypatch.setenv("CHECK_PLUGINS", "")
    invoice_id = "INV-2024-001"
    email = "test-contact@example.com"
    responses = {
        "ExtractionOutput": {
            "entities": [
                {
                    "value": invoice_id,
                    "entity_type": "reference",
                    "start_offset": 0,
                    "end_offset": 12,
                }
            ],
            "raw_response": email,
        },
        "ClassificationOutput": {"document_type": "invoice", "confidence": 0.99},
        "SummaryOutput": {"summary": f"Invoice {invoice_id}."},
    }

    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.002)
        request_json = json.loads(request.content)
        schema = request_json["response_format"]["json_schema"]["name"]
        return httpx.Response(
            200,
            json={
                "model": request_json["model"],
                "choices": [{"message": {"content": json.dumps(responses[schema])}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200},
            },
        )

    transport = live_smoke.SmokeTransport(httpx.MockTransport(respond))
    await live_smoke._run_live_pipeline(transport)
    assert transport.request_count == 3

    (artifact,) = Path(get_settings().traces_dir).glob("*.json")
    raw = artifact.read_text()
    assert email not in raw
    trace = json.loads(raw)
    assert trace["document_id"] == "invoice_001"
    assert trace["root_cause_step"] == "none"
    assert trace["total_tokens"] == 600
    assert trace["total_cost_usd"] == pytest.approx(0.0003)


def test_only_supported_zero_price_models_can_opt_in_to_free_smoke() -> None:
    model = get_settings().pipeline_model
    free = model.model_copy(update={"model_id": live_smoke._FREE_MODEL})
    partial = free.model_copy(update={"price_in_per_1m": 0.20})
    paid = partial.model_copy(update={"price_out_per_1m": 0.80})
    assert live_smoke._priced_or_free((free, free), allow_free=True)
    assert live_smoke._priced_or_free((paid, paid), allow_free=False)
    assert not live_smoke._priced_or_free((free, free), allow_free=False)
    assert not live_smoke._priced_or_free((free, model), allow_free=True)
    assert not live_smoke._priced_or_free((partial, free), allow_free=True)


async def test_smoke_request_limits_stop_requests_before_sending() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    transport = live_smoke.SmokeTransport(httpx.MockTransport(respond))
    url = f"{NIM_DEFAULT_BASE_URL}/chat/completions"
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(RuntimeError, match="destination"):
            await client.post("https://example.com/v1/chat/completions", json={"max_tokens": 1})
        with pytest.raises(RuntimeError, match="input or output limit"):
            await client.post(url, json={"max_tokens": live_smoke._MAX_OUTPUT_TOKENS + 1})
        with pytest.raises(RuntimeError, match="input or output limit"):
            await client.post(url, json={"max_tokens": 1, "prompt": "x" * 65536})
        assert transport.request_count == 0
        for _ in range(live_smoke._MAX_REQUESTS):
            assert (await client.post(url, json={"max_tokens": 1})).status_code == 200
        with pytest.raises(RuntimeError, match="budget exhausted"):
            await client.post(url, json={"max_tokens": 1})
