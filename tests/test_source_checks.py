from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from forensics import api, source_checks
from forensics.auth import AuthManager
from forensics.config import reset_settings
from forensics.source_checks import SourceText, preview_source_check
from forensics.source_publishers import python_release_date, python_releases, usgs_magnitude
from forensics.storage import Storage

PROMPT = "When was Python 3.13.0 released, and what is the latest patch in that series?"
RELEASE = "Python 3.13.0 was released October 1, 2024."
OFFICIAL_RELEASE = """
<h1 class="page-title">Python 3.13.0</h1>
<p><strong>Release date:</strong> Oct. 7, 2024</p>
"""
INDEX = """
<span class="release-number"><a href="/downloads/release/python-3131/">Python 3.13.1</a></span>
<span class="release-date">Dec. 3, 2024</span>
<span class="release-number"><a href="/downloads/release/python-3130/">Python 3.13.0</a></span>
<span class="release-date">Oct. 7, 2024</span>
"""


@pytest.fixture
def workspace(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, str], dict[str, str]]:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("SOURCE_CHECKS_ENABLED", "true")
    reset_settings()
    storage = Storage()
    auth = AuthManager(storage, prefix="ffk_", rounds=4)
    tenant = auth.create_tenant("source-test")
    _, writer = auth.create_api_key(tenant.tenant_id, name="writer", scopes=["read", "write"])
    _, reader = auth.create_api_key(tenant.tenant_id, name="reader", scopes=["read"])
    monkeypatch.setattr(api, "_storage", storage)
    monkeypatch.setattr(api, "_auth", auth)
    return (
        TestClient(api.app),
        {"Authorization": f"Bearer {writer}"},
        {"Authorization": f"Bearer {reader}"},
    )


def test_preview_offsets_and_coverage() -> None:
    reply = "🌍\n" + RELEASE
    preview = preview_source_check(SourceText(prompt=PROMPT, reply=reply))
    first, claim = preview.claims
    assert first.kind == "unsupported"
    assert claim.start == 3
    assert reply.encode("utf-16-le")[claim.start * 2 : claim.end * 2].decode("utf-16-le") == RELEASE
    assert preview.relevance.verdict == "partially_answered"
    assert preview.relevance.requirements[1].answer_span is None


@pytest.mark.parametrize(
    "reply",
    [
        "Python 3.13.0rc3 was released October 1, 2024.",
        'Someone claimed "Python 3.13.0 was released October 1, 2024."',
        "Python 3.13.0 was released October 1, 2024 on PyPI.",
        "USGS event us7000m9g4 had magnitude 7.4 MW.",
        "```\nPython 3.13.0 was released October 1, 2024.\n```",
    ],
)
def test_ambiguous_scope_abstains(reply: str) -> None:
    preview = preview_source_check(SourceText(prompt=PROMPT, reply=reply))
    assert all(claim.kind == "unsupported" for claim in preview.claims)


def test_auth_scopes_and_switch(
    workspace: tuple[TestClient, dict[str, str], dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, writer, reader = workspace
    body = {"prompt": PROMPT, "reply": RELEASE}
    assert client.get("/runtime", headers=reader).json()["source_checks_enabled"] is True
    assert client.post("/source-checks/preview", json=body).status_code == 401
    assert client.post("/source-checks/preview", json=body, headers=reader).status_code == 403
    assert client.post("/source-checks/preview", json=body, headers=writer).status_code == 200
    monkeypatch.setenv("AUTH_ENABLED", "false")
    reset_settings()
    assert client.get("/runtime").json()["source_checks_enabled"] is False
    assert client.post("/source-checks/preview", json=body).status_code == 404


@pytest.mark.parametrize(
    ("status", "reply", "expected"),
    [
        (200, RELEASE, "contradicted"),
        (200, RELEASE.replace("October 1", "October 7"), "supported"),
        (429, RELEASE, "insufficient_evidence"),
        (304, RELEASE, "insufficient_evidence"),
    ],
)
def test_release_end_to_end(
    workspace: tuple[TestClient, dict[str, str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    reply: str,
    expected: str,
) -> None:
    client, writer, _ = workspace
    requests = []

    async def fetch(inner: httpx.AsyncClient, version: str) -> source_checks.Evidence | None:
        def serve(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            return httpx.Response(
                status, text=OFFICIAL_RELEASE, headers={"content-type": "text/html"}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as publisher:
            return await python_release_date(publisher, version)

    monkeypatch.setattr(source_checks, "python_release_date", fetch)
    body = {"prompt": PROMPT, "reply": reply, "selected_claim_ids": ["claim-1"]}
    response = client.post("/source-checks", headers=writer, json=body)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["relevance"]["verdict"] == "partially_answered"
    assert report["claims"][0]["verdict"] == expected
    assert requests == ["https://www.python.org/downloads/release/python-3130/"]
    if status == 200:
        assert report["evidence"][0]["value"] == "2024-10-07"
        assert report["claims"][0]["evidence_ids"] == [report["evidence"][0]["id"]]
    else:
        assert report["evidence"] == []


def test_outdated_uses_two_dated_rows(
    workspace: tuple[TestClient, dict[str, str], dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, writer, _ = workspace

    async def fetch(inner: httpx.AsyncClient, checked_at: datetime) -> list[source_checks.Evidence]:
        def serve(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://www.python.org/downloads/"
            return httpx.Response(200, text=INDEX, headers={"content-type": "text/html"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as publisher:
            return await python_releases(publisher, checked_at)

    monkeypatch.setattr(source_checks, "python_releases", fetch)
    response = client.post(
        "/source-checks",
        headers=writer,
        json={
            "prompt": "What is the latest Python 3.13 patch?",
            "reply": "The latest Python 3.13 patch is 3.13.0.",
            "selected_claim_ids": ["claim-1"],
            "original_answer_at": "2024-11-01T12:00:00Z",
            "requested_as_of": "2024-12-04T12:00:00Z",
        },
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["claims"][0]["verdict"] == "outdated"
    assert len(report["claims"][0]["evidence_ids"]) == 2
    assert {row["source_date"] for row in report["evidence"]} == {"2024-10-07", "2024-12-03"}


@pytest.mark.asyncio
async def test_usgs_revisions_and_historical_cutoff() -> None:
    checked = datetime(2026, 1, 1, 12, tzinfo=UTC)
    data: dict[str, Any] = {
        "type": "Feature",
        "id": "us7000m9g4",
        "properties": {
            "mag": 7.4,
            "magType": "mww",
            "type": "earthquake",
            "time": int(checked.timestamp() - 60) * 1000,
            "updated": int(checked.timestamp() - 30) * 1000,
        },
    }

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "earthquake.usgs.gov"
        assert request.url.params["eventid"] == "us7000m9g4"
        return httpx.Response(200, json=data)

    claim = source_checks.extract("USGS event us7000m9g4 had magnitude 7.4.")[0][0]
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as publisher:
        first = await usgs_magnitude(publisher, "us7000m9g4")
        assert first
        data["properties"].update(mag=7.5, updated=int(checked.timestamp()) * 1000)
        second = await usgs_magnitude(publisher, "us7000m9g4")
        assert second
        assert first.id != second.id
        assert first.published_at is not None
        assert source_checks.compare(claim, [first], checked, None, checked).verdict == "supported"
        assert (
            source_checks.compare(claim, [second], checked, None, checked).verdict == "contradicted"
        )
        previous = source_checks.compare(claim, [second], first.published_at, None, checked)
        assert previous.verdict == "insufficient_evidence"
        assert await usgs_magnitude(publisher, "https://example.com") is None


def test_invalid_time_and_duplicate_selection(
    workspace: tuple[TestClient, dict[str, str], dict[str, str]],
) -> None:
    client, writer, _ = workspace
    body = {"prompt": PROMPT, "reply": RELEASE, "selected_claim_ids": ["claim-1"]}
    for override in (
        {"original_answer_at": "2024-11-01T00:00:00Z", "requested_as_of": "2024-10-01T00:00:00Z"},
        {"requested_as_of": "2024-11-01T00:00:00"},
        {"selected_claim_ids": ["claim-1", "claim-1"]},
        {"selected_claim_ids": ["claim-missing"]},
    ):
        result = client.post("/source-checks", headers=writer, json={**body, **override})
        assert result.status_code == 422


@pytest.mark.asyncio
async def test_release_index_rejects_stale_response() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        assert request.headers["cache-control"] == "no-cache"
        return httpx.Response(200, text=INDEX, headers={"content-type": "text/html", "age": "901"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as publisher:
        assert await python_releases(publisher, datetime.now(UTC)) == []


@pytest.mark.parametrize(
    ("prompt", "reply", "relevance", "kind"),
    [
        (PROMPT, "Python 3.12.0 was released October 2, 2023.", "off_topic", "python_release_date"),
        (PROMPT, "I prefer the newest version.", "unclear", "not_checkable"),
        (
            PROMPT,
            "The latest stable Python release is 3.13.0.",
            "off_topic",
            "python_latest_release",
        ),
        (
            "What is the latest Python release?",
            "Python 3.13.0 is the latest stable release.",
            "answered",
            "python_latest_release",
        ),
        (
            "What is the latest Python release and why should I upgrade?",
            "Python 3.13.0 is the latest stable release.",
            "partially_answered",
            "python_latest_release",
        ),
        (
            "What was the magnitude of USGS earthquake us7000m9g4?",
            "USGS earthquake us7000m9g4 had magnitude 7.4.",
            "answered",
            "usgs_magnitude",
        ),
        (
            "What was the magnitude of USGS earthquake us7000m9g4?",
            "USGS earthquake us7000m9g5 had magnitude 7.4.",
            "off_topic",
            "usgs_magnitude",
        ),
        (
            "What was the latest patch for FastAPI?",
            "FastAPI 0.100.0 was released June 15, 2023.",
            "unclear",
            "unsupported",
        ),
    ],
)
def test_coverage_is_independent(prompt: str, reply: str, relevance: str, kind: str) -> None:
    preview = preview_source_check(SourceText(prompt=prompt, reply=reply))
    assert preview.relevance.verdict == relevance
    assert preview.claims[0].kind == kind


def test_preview_counts_skipped_segments() -> None:
    preview = preview_source_check(SourceText(prompt=PROMPT, reply="\n".join([RELEASE] * 43)))
    assert len(preview.claims) == 40
    assert preview.omitted_segments == 3
