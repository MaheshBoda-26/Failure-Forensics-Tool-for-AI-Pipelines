"""Chat review contract tests (browser extension, plan phases 3-4).

A chat review is evidence the user copied out of somebody else's chatbot, so the
properties that matter are the ones a *stored* review needs: an idempotent
`PUT` that a timed-out client can safely retry, a conflict when the same ID is
reused for different content, tenant isolation, the workspace redaction policy,
and a capability that is inert without authentication.

Every test drives the HTTP surface through `TestClient`, because the behaviour
under test includes FastAPI's path validation, header handling, and status
codes — a direct call to the endpoint function would prove none of it.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from forensics import api
from forensics.auth import AuthManager
from forensics.chat_reviews import ChatCaseConflictError
from forensics.config import reset_settings
from forensics.models import ChatCase, ChatRule, ChatRuleType, ChatSource
from forensics.storage import Storage
from forensics.tracing import init_db

API_PREFIX = "ffk_"
ROUNDS = 4  # bcrypt cost 4: the cost is configuration, not the logic under test.

SAMPLE_REPLY = '{"invoice_id": "INV-1042", "amount": 480.0, "currency": "USD"}'


def _case_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "rule_engine_version": 1,
        "source": "chatgpt",
        "prompt": "Return the invoice as JSON with a total key.",
        "reply": SAMPLE_REPLY,
        "reference": "Total due: $480.00",
        "rules": [
            {"rule_id": "json", "type": "valid_json", "value": ""},
            {"rule_id": "total", "type": "required_json_key", "value": "total"},
        ],
        "disposition": "mistaken",
        "note": "The amount is under `amount`, not `total`.",
    }
    body.update(overrides)
    return body


def _attempt_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "reply": '{"total": 480.0, "currency": "USD"}',
        "prompt": None,
        "same_prompt": True,
        "source": "gemini",
    }
    body.update(overrides)
    return body


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> Storage:
    """A Storage on the test's isolated database, wired into the API module."""
    reset_settings()
    instance = Storage()
    manager = AuthManager(instance, prefix=API_PREFIX, rounds=ROUNDS)
    monkeypatch.setattr(api, "_storage", instance)
    monkeypatch.setattr(api, "_auth", manager)
    return instance


@pytest.fixture
def auth_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_BCRYPT_ROUNDS", str(ROUNDS))
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def chat_on(auth_on: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CHAT_REVIEWS_ENABLED", "true")
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def client() -> TestClient:
    return TestClient(api.app)


def _tenant_key(
    storage: Storage, name: str, scopes: list[str] | None = None
) -> tuple[str, dict[str, str]]:
    manager = AuthManager(storage, prefix=API_PREFIX, rounds=ROUNDS)
    tenant = manager.create_tenant(name)
    _, plaintext = manager.create_api_key(tenant.tenant_id, name=f"{name}-key", scopes=scopes)
    return tenant.tenant_id, {"Authorization": f"Bearer {plaintext}"}


# ─── Create / read / list / delete ──────────────────────────────────────────


def test_case_round_trip_and_attempts(chat_on: None, storage: Storage, client: TestClient) -> None:
    tenant_id, headers = _tenant_key(storage, "acme")

    created = client.put("/chat/cases/case-1", json=_case_body(), headers=headers)
    assert created.status_code == 200, created.text
    stored = created.json()
    assert stored["case_id"] == "case-1"
    assert stored["tenant_id"] == tenant_id
    assert stored["disposition"] == "mistaken"
    assert [rule["rule_id"] for rule in stored["rules"]] == ["json", "total"]
    assert stored["redactions"] == []
    assert stored["created_at"]

    attempt = client.put(
        "/chat/cases/case-1/attempts/attempt-1", json=_attempt_body(), headers=headers
    )
    assert attempt.status_code == 200, attempt.text
    assert attempt.json()["same_prompt"] is True

    detail = client.get("/chat/cases/case-1", headers=headers)
    assert detail.status_code == 200
    payload = detail.json()
    assert [item["attempt_id"] for item in payload["attempts"]] == ["attempt-1"]
    assert payload["attempts"][0]["reply"] == '{"total": 480.0, "currency": "USD"}'

    listed = client.get("/chat/cases", headers=headers)
    assert listed.status_code == 200
    assert [item["case_id"] for item in listed.json()] == ["case-1"]
    # The list is a summary: a workspace with many reviews must not ship every
    # full transcript to render one line per row.
    summary = listed.json()[0]
    assert summary["prompt_excerpt"].startswith("Return the invoice")
    assert summary["rule_count"] == 2
    assert "reply" not in summary
    assert "prompt" not in summary

    assert client.delete("/chat/cases/case-1", headers=headers).json() == {"deleted": True}
    assert client.get("/chat/cases/case-1", headers=headers).status_code == 404
    # Deleting again answers like an unknown ID rather than reporting success.
    assert client.delete("/chat/cases/case-1", headers=headers).status_code == 404

    with storage._conn() as conn:
        remaining = conn.execute("SELECT COUNT(*) FROM chat_attempts").fetchone()[0]
    assert remaining == 0, "attempts must be deleted with their case"


def test_identical_retry_returns_the_stored_record(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, headers = _tenant_key(storage, "acme")

    first = client.put("/chat/cases/case-1", json=_case_body(), headers=headers)
    second = client.put("/chat/cases/case-1", json=_case_body(), headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json()["created_at"] == second.json()["created_at"]

    with storage._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_cases").fetchone()[0] == 1


def test_changed_content_under_the_same_id_conflicts(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, headers = _tenant_key(storage, "acme")
    assert client.put("/chat/cases/case-1", json=_case_body(), headers=headers).status_code == 200

    conflict = client.put(
        "/chat/cases/case-1", json=_case_body(reply="A different reply"), headers=headers
    )

    assert conflict.status_code == 409
    assert "different content" in conflict.json()["detail"]


def test_attempt_retry_is_idempotent_and_conflicts_on_change(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, headers = _tenant_key(storage, "acme")
    client.put("/chat/cases/case-1", json=_case_body(), headers=headers)

    first = client.put(
        "/chat/cases/case-1/attempts/attempt-1", json=_attempt_body(), headers=headers
    )
    again = client.put(
        "/chat/cases/case-1/attempts/attempt-1", json=_attempt_body(), headers=headers
    )
    changed = client.put(
        "/chat/cases/case-1/attempts/attempt-1",
        json=_attempt_body(reply="third reply"),
        headers=headers,
    )

    assert first.status_code == again.status_code == 200
    assert first.json()["created_at"] == again.json()["created_at"]
    assert changed.status_code == 409


def test_attempt_under_an_unknown_case_is_rejected(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, headers = _tenant_key(storage, "acme")

    response = client.put(
        "/chat/cases/missing/attempts/attempt-1", json=_attempt_body(), headers=headers
    )

    assert response.status_code == 404


# ─── Tenant isolation ───────────────────────────────────────────────────────


def test_a_foreign_case_is_indistinguishable_from_absent(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, acme = _tenant_key(storage, "acme")
    _, globex = _tenant_key(storage, "globex")
    client.put("/chat/cases/case-1", json=_case_body(), headers=acme)

    assert client.get("/chat/cases/case-1", headers=globex).status_code == 404
    assert client.get("/chat/cases", headers=globex).json() == []
    assert (
        client.put(
            "/chat/cases/case-1/attempts/attempt-1", json=_attempt_body(), headers=globex
        ).status_code
        == 404
    )
    assert client.delete("/chat/cases/case-1", headers=globex).status_code == 404
    # The owner's case is untouched by the failed foreign delete.
    assert client.get("/chat/cases/case-1", headers=acme).status_code == 200


def test_the_same_case_id_may_exist_in_two_tenants(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    _, acme = _tenant_key(storage, "acme")
    _, globex = _tenant_key(storage, "globex")

    assert client.put("/chat/cases/case-1", json=_case_body(), headers=acme).status_code == 200
    other = client.put("/chat/cases/case-1", json=_case_body(reply="globex reply"), headers=globex)

    assert other.status_code == 200
    assert other.json()["reply"] == "globex reply"


# ─── Auth and capability ────────────────────────────────────────────────────


def test_auth_off_rejects_chat_routes_even_with_the_flag_on(
    monkeypatch: pytest.MonkeyPatch, storage: Storage, client: TestClient
) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("CHAT_REVIEWS_ENABLED", "true")
    reset_settings()

    response = client.put("/chat/cases/case-1", json=_case_body())

    assert response.status_code == 403
    assert "AUTH_ENABLED" in response.json()["detail"]
    assert api.chat_reviews_capability() is False


def test_flag_off_answers_not_found(chat_on: None, storage: Storage, client: TestClient) -> None:
    monkeypatch_flag = pytest.MonkeyPatch()
    monkeypatch_flag.setenv("CHAT_REVIEWS_ENABLED", "false")
    reset_settings()
    try:
        _, headers = _tenant_key(storage, "acme")
        response = client.get("/chat/cases", headers=headers)
        assert response.status_code == 404
        assert api.chat_reviews_capability() is False
    finally:
        monkeypatch_flag.undo()
        reset_settings()


def test_a_read_only_key_can_read_but_not_write(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    tenant_id, writer = _tenant_key(storage, "acme")
    client.put("/chat/cases/case-1", json=_case_body(), headers=writer)

    manager = AuthManager(storage, prefix=API_PREFIX, rounds=ROUNDS)
    _, reader = manager.create_api_key(tenant_id, name="reader", scopes=["read"])
    reader_headers = {"Authorization": f"Bearer {reader}"}

    assert client.get("/chat/cases", headers=reader_headers).status_code == 200
    assert client.get("/chat/cases/case-1", headers=reader_headers).status_code == 200
    assert (
        client.put("/chat/cases/case-2", json=_case_body(), headers=reader_headers).status_code
        == 403
    )
    assert client.delete("/chat/cases/case-1", headers=reader_headers).status_code == 403


def test_missing_credentials_answer_401(
    chat_on: None, storage: Storage, client: TestClient
) -> None:
    assert client.get("/chat/cases").status_code == 401


# ─── Redaction ──────────────────────────────────────────────────────────────


def test_saved_case_carries_indicators_instead_of_originals(
    chat_on: None, monkeypatch: pytest.MonkeyPatch, storage: Storage, client: TestClient
) -> None:
    monkeypatch.setenv("PII_REDACTION_ENABLED", "true")
    reset_settings()
    _, headers = _tenant_key(storage, "acme")
    secret = "billing@example.com"  # pragma: allowlist secret

    created = client.put(
        "/chat/cases/case-1",
        json=_case_body(
            reply=f'{{"total": 480.0, "contact": "{secret}"}}',
            reference=f"Contact {secret} for questions",
            rules=[
                {"rule_id": "total", "type": "required_json_key", "value": "total"},
                {"rule_id": "contact", "type": "required_text", "value": secret},
            ],
        ),
        headers=headers,
    )

    assert created.status_code == 200, created.text
    saved = created.json()
    assert secret not in saved["reply"]
    assert secret not in saved["reference"]
    assert secret not in saved["rules"][1]["value"]
    fields = {item["field"]: item["entity_types"] for item in saved["redactions"]}
    assert "email" in fields["reply"]
    assert "email" in fields["reference"]
    assert "email" in fields["rules[1].value"]

    with storage._conn() as conn:
        rows = conn.execute("SELECT prompt, reply, reference, rules, note FROM chat_cases")
        dump = " ".join(str(value) for row in rows.fetchall() for value in row)
    assert secret not in dump, "the original match must never be persisted"


def test_redacted_retry_compares_equal_to_the_first_write(
    chat_on: None, monkeypatch: pytest.MonkeyPatch, storage: Storage, client: TestClient
) -> None:
    """Redaction rewrites the payload, so equality has to be post-redaction."""
    monkeypatch.setenv("PII_REDACTION_ENABLED", "true")
    reset_settings()
    _, headers = _tenant_key(storage, "acme")
    body = _case_body(reply="Write to billing@example.com for the invoice.")

    first = client.put("/chat/cases/case-1", json=body, headers=headers)
    second = client.put("/chat/cases/case-1", json=body, headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


# ─── Validation ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_case_body(schema_version=99), "schema_version"),
        (_case_body(rule_engine_version=99), "rule_engine_version"),
        (_case_body(source="not-a-source"), "source"),
        (_case_body(disposition="maybe"), "disposition"),
        (_case_body(rules=[{"rule_id": "x", "type": "required_text", "value": "  "}]), "value"),
        (_case_body(rules=[{"rule_id": "x", "type": "valid_json", "value": "no"}]), "value"),
        (
            _case_body(
                rules=[
                    {"rule_id": "same", "type": "required_text", "value": "a"},
                    {"rule_id": "same", "type": "required_text", "value": "b"},
                ]
            ),
            "duplicate",
        ),
        (
            _case_body(
                rules=[
                    {"rule_id": f"r{i}", "type": "required_text", "value": "x"} for i in range(11)
                ]
            ),
            "rules",
        ),
        (_case_body(prompt=""), "prompt"),
        (_case_body(reply="é" * 40_000), "UTF-8 bytes"),
    ],
)
def test_invalid_payloads_are_rejected(
    chat_on: None, storage: Storage, client: TestClient, body: dict[str, Any], reason: str
) -> None:
    _, headers = _tenant_key(storage, "acme")

    response = client.put("/chat/cases/case-1", json=body, headers=headers)

    assert response.status_code == 422, response.text
    assert reason in response.text


def test_case_id_path_is_validated(chat_on: None, storage: Storage, client: TestClient) -> None:
    _, headers = _tenant_key(storage, "acme")

    response = client.put("/chat/cases/not a valid id", json=_case_body(), headers=headers)

    assert response.status_code == 422


# ─── Storage-level guarantees ───────────────────────────────────────────────


def test_storage_conflict_is_raised_for_a_direct_reuse(storage: Storage) -> None:
    case = ChatCase(
        case_id="case-1",
        source=ChatSource.OTHER,
        prompt="p",
        reply="r",
        rules=[ChatRule(rule_id="json", type=ChatRuleType.VALID_JSON)],
        disposition="uncertain",
    )
    storage.create_chat_case(case)

    with pytest.raises(ChatCaseConflictError):
        storage.create_chat_case(case.model_copy(update={"reply": "different"}))


def test_stored_rows_survive_a_schema_upgrade(
    chat_on: None,
    storage: Storage,
    client: TestClient,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database written before chat tables existed gains them on open."""
    legacy = tmp_path / "legacy.sqlite"
    # `tracing.init_db` is the historical writer: it creates traces and spans
    # only, so everything else here has to be added on open.
    init_db(db_path=legacy)

    reopened = Storage(db_path=legacy, traces_dir=tmp_path / "traces")
    manager = AuthManager(reopened, prefix=API_PREFIX, rounds=ROUNDS)
    monkeypatch.setattr(api, "_storage", reopened)
    monkeypatch.setattr(api, "_auth", manager)
    _, headers = _tenant_key(reopened, "acme")
    try:
        response = client.put("/chat/cases/case-1", json=_case_body(), headers=headers)
        assert response.status_code == 200, response.text
        assert reopened.get_chat_case("case-1") is not None
    finally:
        reopened.close()
