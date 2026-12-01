"""Bounded lookups against the pilot's two official publishers."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from html import unescape

import httpx
from pydantic import AwareDatetime, BaseModel

PYTHON_DOWNLOADS = "https://www.python.org/downloads/"
USGS = "https://earthquake.usgs.gov"
VERSION = r"[1-9][0-9]?\.(?:0|[1-9][0-9]?)\.(?:0|[1-9][0-9]{0,3})"
EVENT_ID = r"[a-z][a-z0-9]{2,31}"
PAGE_LIMIT = 4 * 1024 * 1024
PYTHON_ROW = re.compile(
    rf'<span class="release-number"><a href="(/downloads/release/python-[0-9]+/)">'
    rf'Python ({VERSION})</a></span>\s*<span class="release-date">([^<]+)</span>'
)
MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


class Evidence(BaseModel):
    id: str
    url: str
    title: str
    publisher: str
    locator: str
    value: str
    source_date: date | None = None
    published_at: AwareDatetime | None = None
    effective_at: AwareDatetime | None = None
    retrieved_at: AwareDatetime
    revision: str | None = None
    measurement_type: str | None = None


def parse_date(value: str) -> date:
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    match = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s+(\d{4})", value)
    if match is None:
        raise ValueError("Unrecognized date")
    month, day, year = match.groups()
    month = month.lower()
    month_index = next((i for i, full in enumerate(MONTHS, 1) if month in {full, full[:3]}), None)
    if month_index is None and month != "sept":
        raise ValueError("Unrecognized month")
    return date(int(year), month_index or 9, int(day))


async def read_source(
    client: httpx.AsyncClient, url: str, media: str, max_age: int | None = None
) -> bytes | None:
    try:
        async with client.stream(
            "GET", url, headers={"Cache-Control": "no-cache"}, follow_redirects=False
        ) as response:
            if response.status_code != 200 or media not in response.headers.get("content-type", ""):
                return None
            age = response.headers.get("age")
            if (
                max_age is not None
                and age is not None
                and (not re.fullmatch(r"[0-9]{1,10}", age) or int(age) > max_age)
            ):
                return None
            content = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16384):
                content.extend(chunk)
                if len(content) > PAGE_LIMIT:
                    return None
            return bytes(content)
    except httpx.HTTPError:
        return None


async def python_releases(client: httpx.AsyncClient, checked_at: datetime) -> list[Evidence]:
    body = await read_source(client, PYTHON_DOWNLOADS, "text/html", max_age=900)
    if body is None:
        return []
    html = body.decode("utf-8", errors="replace")
    releases = []
    for path, version, date_text in PYTHON_ROW.findall(html):
        try:
            release_date = parse_date(unescape(date_text))
        except ValueError:
            # An incomplete index cannot establish which version was latest.
            return []
        if release_date > checked_at.date():
            continue
        releases.append(
            Evidence(
                id=f"python-{version}",
                url=PYTHON_DOWNLOADS + "#:~:text=Python%20" + version,
                title=f"Python {version} in the official release index",
                publisher="Python Software Foundation",
                locator=f"Python releases by version number · Python {version} row · Release date",
                value=version,
                retrieved_at=datetime.now(UTC),
                source_date=release_date,
            )
        )
        if path != f"/downloads/release/python-{version.replace('.', '')}/":
            return []
    return releases


async def python_release_date(client: httpx.AsyncClient, version: str) -> Evidence | None:
    if re.fullmatch(VERSION, version) is None:
        return None
    url = f"{PYTHON_DOWNLOADS}release/python-{version.replace('.', '')}/"
    body = await read_source(client, url, "text/html")
    if body is None:
        return None
    html = body.decode("utf-8", errors="replace")
    if f'<h1 class="page-title">Python {version}</h1>' not in html:
        return None
    match = re.search(r"<strong>Release date:</strong>\s*([^<]+)</p>", html)
    if match is None:
        return None
    try:
        day = parse_date(unescape(match[1]))
    except ValueError:
        return None
    return Evidence(
        id=f"python-date-{version}",
        url=url,
        title=f"Python {version}",
        publisher="Python Software Foundation",
        locator="Release date",
        value=day.isoformat(),
        source_date=day,
        retrieved_at=datetime.now(UTC),
    )


async def usgs_magnitude(client: httpx.AsyncClient, event_id: str) -> Evidence | None:
    if re.fullmatch(EVENT_ID, event_id) is None:
        return None
    url = f"{USGS}/fdsnws/event/1/query?format=geojson&eventid={event_id}"
    body = await read_source(client, url, "json", max_age=120)
    if body is None:
        return None
    try:
        data = json.loads(body, parse_float=Decimal)
        if data["type"] != "Feature" or data["id"] != event_id:
            return None
        properties = data["properties"]
        magnitude = properties["mag"]
        scale = properties["magType"]
        if (
            properties["type"] != "earthquake"
            or type(magnitude) not in {Decimal, int}
            or not Decimal(magnitude).is_finite()
            or not -10 <= Decimal(magnitude) <= 15
            or not isinstance(scale, str)
            or not re.fullmatch(r"[a-zA-Z0-9]{1,12}", scale)
            or type(properties["time"]) is not int
            or type(properties["updated"]) is not int
        ):
            return None
        event_at = datetime.fromtimestamp(properties["time"] / 1000, UTC)
        revision_at = datetime.fromtimestamp(properties["updated"] / 1000, UTC)
        if revision_at < event_at:
            return None
    except (TypeError, ValueError, KeyError, OverflowError, OSError):
        return None
    return Evidence(
        id=f"usgs-{event_id}-{properties['updated']}",
        url=f"{USGS}/earthquakes/eventpage/{event_id}/executive",
        title=f"USGS event {event_id}",
        publisher="U.S. Geological Survey",
        locator="Preferred magnitude (properties.mag and properties.magType)",
        value=str(magnitude),
        published_at=revision_at,
        effective_at=event_at,
        retrieved_at=datetime.now(UTC),
        revision=str(properties["updated"]),
        measurement_type=scale,
    )
