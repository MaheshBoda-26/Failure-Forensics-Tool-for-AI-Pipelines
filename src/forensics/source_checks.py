"""Conservative claim extraction and evidence comparison for the source-check pilot."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from forensics.source_publishers import (
    EVENT_ID,
    VERSION,
    Evidence,
    parse_date,
    python_release_date,
    python_releases,
    usgs_magnitude,
)

Kind = Literal[
    "python_release_date", "python_latest_release", "usgs_magnitude", "unsupported", "not_checkable"
]
Verdict = Literal[
    "supported",
    "contradicted",
    "sources_disagree",
    "insufficient_evidence",
    "not_checkable",
    "not_checked",
    "outdated",
]
DATE = r"(?:\d{4}-\d{2}-\d{2}|[A-Za-z]+\.? \d{1,2}, \d{4})"
RELEASE_DATE = re.compile(
    rf"(?:CPython|Python) v?({VERSION}) (?:was released|came out) (?:on )?({DATE})", re.I
)
LATEST_RELEASE = re.compile(
    rf"(?:The )?latest (?:stable )?(?:CPython|Python)(?: ([1-9]\d?\.\d{{1,2}}))? "
    rf"(?:patch(?: release)?|release|version) is (?:Python )?v?({VERSION})",
    re.I,
)
REVERSE_LATEST = re.compile(
    rf"(?:CPython|Python) v?({VERSION}) is the latest (?:stable )?"
    r"(?:(?:CPython|Python) )?(?:release|version)",
    re.I,
)
MAGNITUDE = re.compile(
    rf"USGS (?:earthquake|event) ({EVENT_ID}) (?:had|has|was) "
    r"(?:a )?(?:preferred )?magnitude (-?\d{1,2}(?:\.\d{1,3})?)",
    re.I,
)
SENTENCE_BREAK = re.compile(
    r"(?<!\bOct)(?<!\bSep)(?<!\bSept)(?<!\bNov)(?<!\bDec)"
    r"(?<!\bJan)(?<!\bFeb)(?<!\bMar)(?<!\bApr)(?<!\bJun)"
    r"(?<!\bJul)(?<!\bAug)(?<!\bMay)(?<=[.!?])\s+|\n+",
    re.I,
)


class SourceText(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)
    reply: str = Field(min_length=1, max_length=24000)

    @field_validator("prompt", "reply")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter both the prompt and reply")
        try:
            value.encode("utf-16-le")
        except UnicodeEncodeError as exc:
            raise ValueError("Text contains an invalid Unicode character") from exc
        return value


class SourceRequest(SourceText):
    requested_as_of: AwareDatetime | None = None
    original_answer_at: AwareDatetime | None = None
    selected_claim_ids: list[str] = Field(max_length=5)


class Claim(BaseModel):
    id: str
    text: str
    start: int
    end: int
    kind: Kind
    identifier: str = ""
    value: str = ""


class Finding(Claim):
    verdict: Verdict
    reason: str
    evidence_ids: list[str]


class Requirement(BaseModel):
    text: str
    answer_span: str | None = None


class Relevance(BaseModel):
    verdict: Literal["answered", "partially_answered", "off_topic", "unclear"]
    requirements: list[Requirement]


class Preview(BaseModel):
    claims: list[Claim]
    relevance: Relevance
    omitted_segments: int
    original_citation_detected: bool


class SourceReport(BaseModel):
    check_id: str
    policy_version: str = "pilot-1"
    checked_at: AwareDatetime
    requested_as_of: AwareDatetime
    original_answer_at: AwareDatetime | None
    relevance: Relevance
    claims: list[Finding]
    evidence: list[Evidence]
    omitted_segments: int
    original_citation_detected: bool


def classify(text: str) -> tuple[Kind, str, str]:
    statement = text.removesuffix(".")
    if match := RELEASE_DATE.fullmatch(statement):
        try:
            return "python_release_date", match[1], parse_date(match[2]).isoformat()
        except ValueError:
            pass
    if match := LATEST_RELEASE.fullmatch(statement):
        series, version = match.groups()
        if not series or version.rsplit(".", 1)[0] == series:
            return "python_latest_release", series or "", version
    if match := REVERSE_LATEST.fullmatch(statement):
        return "python_latest_release", "", match[1]
    if match := MAGNITUDE.fullmatch(statement):
        return "usgs_magnitude", match[1].lower(), match[2]
    if text.endswith("?") or re.match(r"(?:I (?:think|prefer|hope)|Please)\b", text, re.I):
        return "not_checkable", "", ""
    return "unsupported", "", ""


def extract(reply: str) -> tuple[list[Claim], int]:
    claims: list[Claim] = []
    offset = 0
    utf16 = 0
    overflow = 0
    unparsed: tuple[Kind, str, str] = ("unsupported", "", "")
    fenced = False
    for separator in (*SENTENCE_BREAK.finditer(reply), None):
        stop = separator.start() if separator else len(reply)
        next_offset = separator.end() if separator else stop
        segment = reply[offset:stop]
        text = segment.strip()
        if text.startswith("```"):
            fenced = not fenced
        if text and len(claims) < 40:
            kind, identifier, value = unparsed if fenced else classify(text)
            leading = segment[: len(segment) - len(segment.lstrip())]
            start = utf16 + len(leading.encode("utf-16-le")) // 2
            claims.append(
                Claim(
                    id=f"claim-{len(claims) + 1}",
                    text=text,
                    start=start,
                    end=start + len(text.encode("utf-16-le")) // 2,
                    kind=kind,
                    identifier=identifier,
                    value=value,
                )
            )
        elif text:
            overflow += 1
        utf16 += len(reply[offset:next_offset].encode("utf-16-le")) // 2
        offset = next_offset
    return claims, overflow


def check_relevance(prompt: str, claims: list[Claim]) -> Relevance:
    requirements: list[Requirement] = []
    python = bool(re.search(r"\b(?:c?python)\b", prompt, re.I))
    versions = re.findall(rf"\b{VERSION}\b", prompt) if python else []
    if versions and re.search(r"\b(?:release date|when|what date)\b", prompt, re.I):
        version = versions[0]
        requirements.append(
            requirement(
                f"Release date for Python {version}", claims, "python_release_date", version
            )
        )
    if python and re.search(r"\b(?:latest|current|newest)\b", prompt, re.I):
        series = re.search(r"\b(?:Python|series) (\d+\.\d+)(?![\d.])", prompt, re.I)
        target = series[1] if series else None
        if target is None and versions and re.search(r"\b(?:patch|series)\b", prompt, re.I):
            target = versions[0].rsplit(".", 1)[0]
        requirements.append(
            requirement(
                f"Latest Python release{' in ' + target if target else ''}",
                claims,
                "python_latest_release",
                target or "",
            )
        )
    if re.search(r"\b(?:USGS|earthquake)\b", prompt, re.I) and re.search(
        r"\bmagnitude\b", prompt, re.I
    ):
        ids = re.findall(r"\b[a-z]{1,6}\d[a-z0-9]{2,24}\b", prompt.lower())
        if len(set(ids)) == 1:
            requirements.append(
                requirement(f"Magnitude of USGS event {ids[0]}", claims, "usgs_magnitude", ids[0])
            )
    # Prompts can ask for additional deliverables outside the recognized vocabulary.
    if not requirements:
        return Relevance(verdict="unclear", requirements=[])
    if re.search(r"\b(?:why|explain|compare|how (?:many|long|does|did|to))\b", prompt, re.I):
        requirements.append(Requirement(text="Additional question requires manual review"))
    answered = sum(item.answer_span is not None for item in requirements)
    if answered == len(requirements):
        return Relevance(verdict="answered", requirements=requirements)
    if answered:
        return Relevance(verdict="partially_answered", requirements=requirements)
    has_other_claims = any(c.kind not in {"unsupported", "not_checkable"} for c in claims)
    has_unparsed = any(c.kind == "unsupported" for c in claims)
    return Relevance(
        verdict="off_topic" if has_other_claims and not has_unparsed else "unclear",
        requirements=requirements,
    )


def requirement(text: str, claims: list[Claim], kind: Kind, identifier: str) -> Requirement:
    span = next((c.text for c in claims if c.kind == kind and c.identifier == identifier), None)
    return Requirement(text=text, answer_span=span)


def preview_source_check(body: SourceText) -> Preview:
    claims, omitted = extract(body.reply)
    return Preview(
        claims=claims,
        relevance=check_relevance(body.prompt, claims),
        omitted_segments=omitted,
        original_citation_detected=bool(re.search(r"https?://", body.reply)),
    )


def result(claim: Claim, verdict: Verdict, reason: str, *records: Evidence) -> Finding:
    return Finding(
        **claim.model_dump(), verdict=verdict, reason=reason, evidence_ids=[r.id for r in records]
    )


def latest(records: list[Evidence], series: str, cutoff: date) -> Evidence | None:
    eligible = [
        record
        for record in records
        if record.source_date is not None
        and record.source_date <= cutoff
        and (not series or record.value.rsplit(".", 1)[0] == series)
    ]
    return max(eligible, key=lambda r: tuple(map(int, r.value.split("."))), default=None)


def compare(
    claim: Claim,
    records: list[Evidence],
    requested: datetime,
    original: datetime | None,
    checked: datetime,
) -> Finding:
    if claim.kind == "python_latest_release":
        current = latest(records, claim.identifier, requested.date())
        if current is not None:
            if current.value == claim.value:
                return result(
                    claim,
                    "supported",
                    f"Publisher lists {current.value} as the highest final release by that date.",
                    current,
                )
            earlier = latest(records, claim.identifier, original.date()) if original else None
            if earlier and earlier.value == claim.value and earlier.id != current.id:
                return result(
                    claim,
                    "outdated",
                    f"The final release changed from {earlier.value} to {current.value}.",
                    earlier,
                    current,
                )
            return result(
                claim,
                "contradicted",
                f"Publisher lists {current.value} for that date. Earlier status is unknown.",
                current,
            )
    elif claim.kind == "python_release_date" and records:
        current = records[0]
        if current.source_date is not None and current.source_date <= requested.date():
            verdict: Verdict = "supported" if current.value == claim.value else "contradicted"
            return result(
                claim,
                verdict,
                f"Publisher gives {current.value} as the final release date.",
                current,
            )
    elif claim.kind == "usgs_magnitude" and records:
        current = records[0]
        if requested < checked - timedelta(minutes=2):
            return result(
                claim,
                "insufficient_evidence",
                "A historical snapshot of the preferred magnitude is required for that time.",
                current,
            )
        if current.published_at is not None and current.published_at <= requested:
            claimed = Decimal(claim.value)
            published = Decimal(current.value)
            # Only compare at precision available from both the claim and the source.
            claim_exponent = claimed.as_tuple().exponent
            source_exponent = published.as_tuple().exponent
            if (
                not isinstance(claim_exponent, int)
                or not isinstance(source_exponent, int)
                or claim_exponent < source_exponent
            ):
                return result(
                    claim,
                    "insufficient_evidence",
                    "The USGS record has less precision than the claim.",
                    current,
                )
            rounded = published.quantize(Decimal(1).scaleb(claim_exponent))
            verdict = "supported" if claimed == rounded else "contradicted"
            return result(
                claim,
                verdict,
                f"USGS reports preferred magnitude {current.value} ({current.measurement_type}).",
                current,
            )
    return result(
        claim,
        "insufficient_evidence",
        "No eligible publisher evidence was available for this claim and date.",
    )


async def run_source_check(body: SourceRequest) -> SourceReport:
    checked = datetime.now(UTC)
    requested = body.requested_as_of or checked
    original = body.original_answer_at
    if requested > checked or (original is not None and original > requested):
        raise ValueError(
            "Choose an original answer time and check time in chronological order, "
            "at or before now."
        )
    preview = preview_source_check(body)
    selected = set(body.selected_claim_ids)
    if len(selected) != len(body.selected_claim_ids) or not selected <= {
        c.id for c in preview.claims
    }:
        raise ValueError("Select distinct claims from the preview of this reply.")

    async def lookup(claim: Claim, client: httpx.AsyncClient) -> list[Evidence]:
        try:
            async with asyncio.timeout(5):
                if claim.kind == "python_latest_release":
                    return await python_releases(client, checked)
                record = (
                    await python_release_date(client, claim.identifier)
                    if claim.kind == "python_release_date"
                    else await usgs_magnitude(client, claim.identifier)
                )
                return [record] if record else []
        except TimeoutError:
            return []

    lookups: dict[tuple[Kind, str], asyncio.Task[list[Evidence]]] = {}
    async with (
        httpx.AsyncClient(timeout=4, follow_redirects=False, trust_env=False) as client,
        asyncio.TaskGroup() as group,
    ):
        for claim in preview.claims:
            if claim.id in selected and claim.kind not in {"unsupported", "not_checkable"}:
                key = (
                    claim.kind,
                    "" if claim.kind == "python_latest_release" else claim.identifier,
                )
                if key not in lookups:
                    lookups[key] = group.create_task(lookup(claim, client))

    findings: list[Finding] = []
    evidence: dict[str, Evidence] = {}
    for claim in preview.claims:
        key = (claim.kind, "" if claim.kind == "python_latest_release" else claim.identifier)
        if claim.kind == "not_checkable":
            findings.append(
                result(
                    claim,
                    "not_checkable",
                    "This statement is a question, request, or subjective view.",
                )
            )
        elif claim.kind == "unsupported":
            findings.append(
                result(claim, "not_checked", "Outside pilot coverage or phrased ambiguously.")
            )
        elif claim.id not in selected:
            findings.append(result(claim, "not_checked", "You did not select this claim."))
        else:
            records = lookups[key].result()
            finding = compare(claim, records, requested, original, checked)
            findings.append(finding)
            evidence.update((r.id, r) for r in records if r.id in finding.evidence_ids)
    return SourceReport(
        check_id=str(uuid4()),
        checked_at=checked,
        requested_as_of=requested,
        original_answer_at=original,
        relevance=preview.relevance,
        claims=findings,
        evidence=list(evidence.values()),
        omitted_segments=preview.omitted_segments,
        original_citation_detected=preview.original_citation_detected,
    )
