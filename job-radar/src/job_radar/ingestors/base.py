"""Base ATS adapter protocol, RawJob model, sha256 hash gate, and HTTP retry helper."""

from __future__ import annotations

import asyncio
import hashlib
import re
from abc import ABC, abstractmethod
from typing import Any

import httpx
from pydantic import BaseModel, Field


class RawJob(BaseModel):
    """Normalized pre-enrichment payload returned by any BaseSourceAdapter."""

    external_id: str
    url: str
    title: str
    description_plain: str
    raw_location: str = ""
    raw_locations: list[str] = Field(default_factory=list)
    raw_workplace_type: str | None = None
    raw_compensation: str = ""
    department: str | None = None
    team: str | None = None
    commitment: str | None = None
    level: str | None = None


def normalize_whitespace(text: str) -> str:
    """Collapse repeated whitespace while preserving readable line breaks."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned.strip()


def compute_content_hash(job: RawJob) -> str:
    """Compute deterministic sha256 content hash for change gating.

    Per SPEC 4.3:
    sha256(normalized_title || '|' || raw_location || '|' || description_plain || '|' || raw_comp)
    """
    norm_title = re.sub(r"\s+", " ", job.title.strip().lower())
    norm_location = re.sub(r"\s+", " ", job.raw_location.strip().lower())
    norm_desc = normalize_whitespace(job.description_plain)
    norm_comp = re.sub(r"\s+", " ", job.raw_compensation.strip().lower())
    payload = f"{norm_title}|{norm_location}|{norm_desc}|{norm_comp}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def fetch_json_with_backoff(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    max_attempts: int = 4,
    base_delay: float = 0.5,
) -> Any:
    """GET JSON with exponential backoff on HTTP 429, 5xx, or transient transport errors."""
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            response = await client.get(url, params=params)
            if response.status_code == 200:
                return response.json()
            if response.status_code in (429, 500, 502, 503, 504):
                retry_after = response.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.isdigit()
                    else base_delay * (2**attempt)
                )
                last_exc = httpx.HTTPStatusError(
                    f"Transient HTTP {response.status_code} for {url}",
                    request=response.request,
                    response=response,
                )
                if attempt < max_attempts - 1:
                    await asyncio.sleep(delay)
                    continue
                raise last_exc
            response.raise_for_status()
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < max_attempts - 1:
                await asyncio.sleep(base_delay * (2**attempt))
                continue
            raise
    assert last_exc is not None
    raise last_exc


class BaseSourceAdapter(ABC):
    """Abstract base class for all public ATS job board adapters."""

    provider_name: str

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    @abstractmethod
    async def fetch_jobs(self, board_slug: str) -> list[RawJob]:
        """Fetch and normalize all active postings for a company's board slug."""
