"""Redaction and retry-equality helpers for stored chat reviews.

Two concerns live here rather than in a storage backend, because both backends
must agree on them exactly:

* **Redaction.** A saved case carries user text that never touched the document
  pipeline, so it is scrubbed at the storage boundary with the same policy the
  rest of the application uses. Only indicators are stored, never the originals
  the redactor matched.
* **Retry equality.** `PUT` is retried after a timeout, so "the same case again"
  and "a different case under the same ID" must be distinguishable. The
  fingerprint is computed from the *saved* (post-redaction) representation, so a
  retry of the same request compares equal even when redaction rewrote it.
"""

import copy
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from forensics.models import (
    ChatAttempt,
    ChatCase,
    ChatRedaction,
    ChatRule,
    SourceCheckRecord,
)
from forensics.pii import PIIRedactor, create_redactor_from_settings


class ChatCaseConflictError(Exception):
    """The same case ID was reused for different content.

    Maps to HTTP 409: a client retrying a lost response must not be told its
    write succeeded while the stored evidence is something else.
    """


def _redact_text(
    redactor: PIIRedactor,
    text: str,
    field: str,
    indicators: list[ChatRedaction],
) -> str:
    redacted, matches = redactor.redact(text)
    if matches:
        indicators.append(
            ChatRedaction(field=field, entity_types=sorted({m.entity_type for m in matches}))
        )
    return redacted


def redact_chat_case(case: ChatCase, redactor: PIIRedactor | None = None) -> ChatCase:
    """Return `case` with every user-supplied string scrubbed.

    Rule values are redacted individually and reported as `rules[i].value`, so a
    client can keep exactly the affected check unassessable instead of blanking
    the whole review. A `valid_json` rule has no value and never gains one.
    """
    redactor = redactor or create_redactor_from_settings()
    if not redactor.enabled:
        return case.model_copy(update={"redactions": []})

    indicators: list[ChatRedaction] = []
    prompt = _redact_text(redactor, case.prompt, "prompt", indicators)
    reply = _redact_text(redactor, case.reply, "reply", indicators)
    reference = case.reference
    if reference is not None:
        reference = _redact_text(redactor, reference, "reference", indicators)
    note = case.note
    if note is not None:
        note = _redact_text(redactor, note, "note", indicators)

    rules: list[ChatRule] = []
    for index, rule in enumerate(case.rules):
        value = _redact_text(redactor, rule.value, f"rules[{index}].value", indicators)
        rules.append(rule.model_copy(update={"value": value}))

    return case.model_copy(
        update={
            "prompt": prompt,
            "reply": reply,
            "reference": reference,
            "note": note,
            "rules": rules,
            "redactions": indicators,
        }
    )


def redact_chat_attempt(attempt: ChatAttempt, redactor: PIIRedactor | None = None) -> ChatAttempt:
    """Return `attempt` with its reply and optional revised prompt scrubbed."""
    redactor = redactor or create_redactor_from_settings()
    if not redactor.enabled:
        return attempt.model_copy(update={"redactions": []})

    indicators: list[ChatRedaction] = []
    reply = _redact_text(redactor, attempt.reply, "reply", indicators)
    prompt = attempt.prompt
    if prompt is not None:
        prompt = _redact_text(redactor, prompt, "prompt", indicators)
    return attempt.model_copy(update={"reply": reply, "prompt": prompt, "redactions": indicators})


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chat_case_fingerprint(case: ChatCase) -> str:
    """Stable digest of the saved representation, excluding server-owned fields."""
    payload = {
        "case_id": case.case_id,
        "schema_version": case.schema_version,
        "rule_engine_version": case.rule_engine_version,
        "source": case.source.value,
        "prompt": case.prompt,
        "reply": case.reply,
        "reference": case.reference,
        "rules": [rule.model_dump(mode="json") for rule in case.rules],
        "disposition": case.disposition.value,
        "note": case.note,
        "redactions": [item.model_dump(mode="json") for item in case.redactions],
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def chat_attempt_fingerprint(attempt: ChatAttempt) -> str:
    payload = {
        "attempt_id": attempt.attempt_id,
        "case_id": attempt.case_id,
        "reply": attempt.reply,
        "prompt": attempt.prompt,
        "same_prompt": attempt.same_prompt,
        "source": attempt.source.value,
        "redactions": [item.model_dump(mode="json") for item in attempt.redactions],
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def redact_source_check_record(
    record: SourceCheckRecord, redactor: PIIRedactor | None = None
) -> SourceCheckRecord:
    """Return `record` with claim and requirement text scrubbed when PII redaction is enabled."""
    redactor = redactor or create_redactor_from_settings()
    if not redactor.enabled:
        return record.model_copy(update={"redactions": []})

    indicators: list[ChatRedaction] = []
    report = copy.deepcopy(record.report_json)

    claims = report.get("claims")
    if isinstance(claims, list):
        for index, claim in enumerate(claims):
            if isinstance(claim, dict) and isinstance(claim.get("text"), str):
                claim["text"] = _redact_text(
                    redactor, claim["text"], f"claims[{index}].text", indicators
                )

    relevance = report.get("relevance")
    if isinstance(relevance, dict):
        requirements = relevance.get("requirements")
        if isinstance(requirements, list):
            for index, req in enumerate(requirements):
                if isinstance(req, dict):
                    if isinstance(req.get("text"), str):
                        req["text"] = _redact_text(
                            redactor, req["text"], f"requirements[{index}].text", indicators
                        )
                    if isinstance(req.get("answer_span"), str):
                        req["answer_span"] = _redact_text(
                            redactor,
                            req["answer_span"],
                            f"requirements[{index}].answer_span",
                            indicators,
                        )

    return record.model_copy(update={"report_json": report, "redactions": indicators})


def source_check_fingerprint(record: SourceCheckRecord) -> str:
    """Stable digest of the saved source-check representation, excluding server timestamps."""
    payload = {
        "check_id": record.check_id,
        "case_id": record.case_id,
        "policy_version": record.policy_version,
        "checked_at": _utc_iso(record.checked_at),
        "requested_as_of": _utc_iso(record.requested_as_of),
        "report_json": record.report_json,
        "redactions": [item.model_dump(mode="json") for item in record.redactions],
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _utc_iso(value: datetime) -> str:
    """Normalize a datetime to UTC ISO-8601 so SQLite string order matches time order."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC).isoformat()
    return value.astimezone(UTC).isoformat()


__all__ = [
    "ChatCaseConflictError",
    "chat_attempt_fingerprint",
    "chat_case_fingerprint",
    "redact_chat_attempt",
    "redact_chat_case",
    "redact_source_check_record",
    "source_check_fingerprint",
]
