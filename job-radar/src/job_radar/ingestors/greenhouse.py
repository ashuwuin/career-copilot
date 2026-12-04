"""Greenhouse public boards-api adapter with HTML entity unescaping."""

from __future__ import annotations

import html
from typing import Any

from bs4 import BeautifulSoup

from job_radar.ingestors.base import (
    BaseSourceAdapter,
    RawJob,
    fetch_json_with_backoff,
    normalize_whitespace,
)

GREENHOUSE_BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs"


def unescape_and_strip_html(raw_html: str) -> str:
    """Unescape Greenhouse double-escaped entities (&lt;p&gt;, &amp;#39;) then extract text."""
    if not raw_html:
        return ""
    # Greenhouse frequently returns HTML entities encoded inside JSON strings;
    # unescaping twice safely normalizes &amp;#39; -> &#39; -> ' as well as &lt;p&gt; -> <p>.
    unescaped = html.unescape(html.unescape(raw_html))
    soup = BeautifulSoup(unescaped, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    return normalize_whitespace(text)


def parse_greenhouse_job(item: dict[str, Any]) -> RawJob:
    """Convert a single Greenhouse JSON job object into a RawJob."""
    location_obj = item.get("location") or {}
    raw_location = str(location_obj.get("name") or "").strip()

    offices = item.get("offices") or []
    office_names = [
        str(o.get("name")).strip() for o in offices if isinstance(o, dict) and o.get("name")
    ]
    raw_locations = list(dict.fromkeys([loc for loc in [raw_location, *office_names] if loc]))

    departments = item.get("departments") or []
    department = (
        str(departments[0].get("name")).strip()
        if departments and isinstance(departments[0], dict) and departments[0].get("name")
        else None
    )

    description_plain = unescape_and_strip_html(str(item.get("content") or ""))

    return RawJob(
        external_id=str(item["id"]),
        url=str(item.get("absolute_url") or ""),
        title=str(item.get("title") or "").strip(),
        description_plain=description_plain,
        raw_location=raw_location,
        raw_locations=raw_locations,
        raw_workplace_type=None,
        raw_compensation="",
        department=department,
    )


class GreenhouseAdapter(BaseSourceAdapter):
    """Adapter for https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true."""

    provider_name = "greenhouse"

    async def fetch_jobs(self, board_slug: str) -> list[RawJob]:
        url = GREENHOUSE_BOARD_URL.format(board_token=board_slug)
        payload = await fetch_json_with_backoff(
            self.client,
            url,
            params={"content": "true"},
        )
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(jobs, list):
            raise ValueError(f"Unexpected Greenhouse payload shape for board '{board_slug}'")
        return [parse_greenhouse_job(item) for item in jobs if isinstance(item, dict)]
