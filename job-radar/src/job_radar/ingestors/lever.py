"""Lever public postings API adapter (?mode=json) with rate-limit pacing."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from job_radar.ingestors.base import (
    BaseSourceAdapter,
    RawJob,
    fetch_json_with_backoff,
    normalize_whitespace,
)

LEVER_BOARD_URL = "https://api.lever.co/v0/postings/{company}"


def _format_lever_salary(salary_range: dict[str, Any] | None) -> str:
    if not isinstance(salary_range, dict):
        return ""
    s_min = salary_range.get("min")
    s_max = salary_range.get("max")
    currency = salary_range.get("currency") or ""
    interval = salary_range.get("interval") or ""
    if s_min is None and s_max is None:
        return ""
    return f"{currency} {s_min or ''}-{s_max or ''} {interval}".strip()


def parse_lever_job(item: dict[str, Any]) -> RawJob:
    """Convert a single Lever JSON posting into a RawJob."""
    categories = item.get("categories") or {}
    raw_location = str(categories.get("location") or "").strip()
    all_locations = categories.get("allLocations") or []
    raw_locations = list(
        dict.fromkeys(
            [
                loc
                for loc in [raw_location, *[str(x).strip() for x in all_locations if x]]
                if loc
            ]
        )
    )

    parts: list[str] = []
    desc_plain = str(item.get("descriptionPlain") or "").strip()
    if desc_plain:
        parts.append(desc_plain)
    for section in item.get("lists") or []:
        if isinstance(section, dict):
            header = str(section.get("text") or "").strip()
            content = str(section.get("content") or "").strip()
            if header:
                parts.append(header)
            if content:
                parts.append(content)
    additional_plain = str(item.get("additionalPlain") or "").strip()
    if additional_plain:
        parts.append(additional_plain)

    workplace_raw = item.get("workplaceType")
    workplace_str = str(workplace_raw).strip().lower() if workplace_raw else None

    return RawJob(
        external_id=str(item["id"]),
        url=str(item.get("hostedUrl") or item.get("applyUrl") or ""),
        title=str(item.get("text") or "").strip(),
        description_plain=normalize_whitespace("\n\n".join(parts)),
        raw_location=raw_location,
        raw_locations=raw_locations,
        raw_workplace_type=workplace_str,
        raw_compensation=_format_lever_salary(item.get("salaryRange")),
        department=str(categories.get("department")).strip()
        if categories.get("department")
        else None,
        team=str(categories.get("team")).strip() if categories.get("team") else None,
        commitment=str(categories.get("commitment")).strip()
        if categories.get("commitment")
        else None,
        level=str(categories.get("level")).strip() if categories.get("level") else None,
    )


class LeverAdapter(BaseSourceAdapter):
    """Adapter for https://api.lever.co/v0/postings/{company}?mode=json."""

    provider_name = "lever"

    def __init__(self, client: httpx.AsyncClient, max_rps: float = 8.0) -> None:
        super().__init__(client)
        self._min_interval = 1.0 / max(max_rps, 0.1)
        self._last_request_ts = 0.0
        self._pace_lock = asyncio.Lock()

    async def _pace(self) -> None:
        async with self._pace_lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_request_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request_ts = time.monotonic()

    async def fetch_jobs(self, board_slug: str) -> list[RawJob]:
        await self._pace()
        url = LEVER_BOARD_URL.format(company=board_slug)
        payload = await fetch_json_with_backoff(
            self.client,
            url,
            params={"mode": "json"},
        )
        if not isinstance(payload, list):
            raise ValueError(f"Unexpected Lever payload shape for company '{board_slug}'")
        return [parse_lever_job(item) for item in payload if isinstance(item, dict)]
