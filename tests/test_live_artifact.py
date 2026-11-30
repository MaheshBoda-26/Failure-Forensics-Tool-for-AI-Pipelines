"""Exercise the live trace artifact path without making provider requests."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from forensics.config import get_settings
from forensics.llm import NIMClient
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

    transport = httpx.MockTransport(respond)
    original_init = NIMClient.__init__

    def inject_transport(client: NIMClient, **kwargs: object) -> None:
        original_init(client, **kwargs, transport=transport)  # type: ignore[arg-type]

    monkeypatch.setattr(NIMClient, "__init__", inject_transport)
    await live_smoke.test_live_pipeline_run_is_grounded_and_diagnosable()

    (artifact,) = Path(get_settings().traces_dir).glob("*.json")
    raw = artifact.read_text()
    assert email not in raw
    trace = json.loads(raw)
    assert trace["document_id"] == "invoice_001"
    assert trace["root_cause_step"] == "none"
    assert trace["total_tokens"] == 600
    assert trace["total_cost_usd"] == pytest.approx(0.0003)
