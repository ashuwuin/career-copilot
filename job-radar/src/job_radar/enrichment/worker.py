"""Bounded async enrichment worker (gpt-4o-mini structured JSON + 512-dim embeddings)."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar

from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from job_radar.enrichment.fx import normalize_salary_to_usd

T = TypeVar("T")
logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """You extract structured job metadata from job descriptions.
Return ONLY valid JSON matching the exact schema. Do not invent salary or YOE if absent (use null).
- workplace_type: one of "onsite", "hybrid", "remote", "unknown"
- country_code: 2-letter ISO code (e.g. "US", "IN", "GB") or null
- locations_normalized: lowercase underscore slugs (e.g. ["san_francisco_us", "remote_us"])
- industry_tags: lowercase tags (e.g. ["fintech", "payments", "ai"])
- min_yoe / max_yoe: integer years of experience or null
- salary_min / salary_max: integer numbers as stated in posting or null
- currency: 3-letter ISO currency code (e.g. "USD", "EUR", "INR") or null
- salary_interval: "annual", "monthly", or "hourly"
- management_required: true if role requires people management, false if IC, null if unclear
- hard_requirements: up to 8 concise mandatory requirements quoted or directly grounded in the JD
"""


class ExtractedJobFields(BaseModel):
    """Structured JSON output from gpt-4o-mini enrichment."""

    workplace_type: Literal["onsite", "hybrid", "remote", "unknown"] = "unknown"
    country_code: str | None = None
    locations_normalized: list[str] = Field(default_factory=list)
    industry_tags: list[str] = Field(default_factory=list)
    min_yoe: int | None = None
    max_yoe: int | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    currency: str | None = None
    salary_interval: Literal["annual", "monthly", "hourly"] = "annual"
    management_required: bool | None = None
    hard_requirements: list[str] = Field(default_factory=list)


def build_embedding_input(record: dict[str, Any]) -> str:
    """Build compact text input for text-embedding-3-small (dimensions=512)."""
    locs = ", ".join(record.get("locations_normalized") or [])
    desc = str(record.get("description_plain") or "")[:4000]
    return (
        f"Title: {record.get('title', '')}\n"
        f"Workplace: {record.get('workplace_type', 'unknown')}\n"
        f"Locations: {locs}\n"
        f"Description:\n{desc}"
    )


class EnrichmentWorker:
    """Runs bounded concurrent LLM extraction + 512-dim embedding generation."""

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        chat_model: str = "gpt-4o-mini",
        embedding_model: str = "text-embedding-3-small",
        embedding_dimensions: int = 512,
        concurrency: int = 5,
    ) -> None:
        self.client = client
        self.chat_model = chat_model
        self.embedding_model = embedding_model
        self.embedding_dimensions = embedding_dimensions
        self.semaphore = asyncio.Semaphore(concurrency)

    async def _with_retry(
        self, coro_fn: Callable[[], Awaitable[T]], max_attempts: int = 3
    ) -> T:
        for attempt in range(max_attempts):
            try:
                return await coro_fn()
            except Exception as exc:
                if attempt == max_attempts - 1:
                    raise
                delay = (0.5 * (2**attempt)) + random.uniform(0.0, 0.3)
                logger.warning("OpenAI call failed (attempt %d): %s", attempt + 1, exc)
                await asyncio.sleep(delay)
        raise RuntimeError("Retry loop exhausted unexpectedly")

    async def extract_fields(self, record: dict[str, Any]) -> ExtractedJobFields:
        """Extract missing metadata from description_plain[:6000] in JSON mode."""
        user_prompt = (
            f"Company: {record['company_name']}\n"
            f"Title: {record['title']}\n"
            f"Known Workplace: {record['workplace_type']}\n"
            f"Known Locations: {record['locations_normalized']}\n"
            f"Description:\n{str(record['description_plain'])[:6000]}"
        )

        async def _call() -> ExtractedJobFields:
            resp = await self.client.chat.completions.create(
                model=self.chat_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            )
            content = resp.choices[0].message.content or "{}"
            return ExtractedJobFields.model_validate(json.loads(content))

        return await self._with_retry(_call)

    async def embed_text(self, text: str) -> list[float]:
        """Generate a 512-dim embedding using text-embedding-3-small."""

        async def _call() -> list[float]:
            resp = await self.client.embeddings.create(
                model=self.embedding_model,
                input=text,
                dimensions=self.embedding_dimensions,
            )
            return list(resp.data[0].embedding)

        return await self._with_retry(_call)

    async def enrich_one(self, record: dict[str, Any]) -> dict[str, Any]:
        """Enrich a single job record under the concurrency semaphore."""
        async with self.semaphore:
            extracted, embedding = await asyncio.gather(
                self.extract_fields(record),
                self.embed_text(build_embedding_input(record)),
            )

        merged = dict(record)
        if merged.get("workplace_type") == "unknown" and extracted.workplace_type != "unknown":
            merged["workplace_type"] = extracted.workplace_type
        if not merged.get("country_code") and extracted.country_code:
            merged["country_code"] = extracted.country_code.upper()[:2]

        merged["locations_normalized"] = sorted(
            set(merged.get("locations_normalized") or [])
            | {loc.strip().lower() for loc in extracted.locations_normalized if loc.strip()}
        )
        merged["industry_tags"] = sorted(
            set(merged.get("industry_tags") or [])
            | {tag.strip().lower() for tag in extracted.industry_tags if tag.strip()}
        )

        ann_min, ann_max, min_usd, max_usd, curr = normalize_salary_to_usd(
            extracted.salary_min,
            extracted.salary_max,
            extracted.currency,
            extracted.salary_interval,
        )
        merged["min_yoe"] = extracted.min_yoe
        merged["max_yoe"] = extracted.max_yoe
        merged["salary_min"] = ann_min
        merged["salary_max"] = ann_max
        merged["currency"] = curr
        merged["salary_min_usd"] = min_usd
        merged["salary_max_usd"] = max_usd
        merged["management_required"] = extracted.management_required
        merged["hard_requirements"] = extracted.hard_requirements[:8]
        merged["embedding"] = embedding
        merged["enriched_at"] = datetime.now(UTC)
        return merged

    async def enrich_batch(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Enrich a batch of new/changed jobs concurrently (bounded by Semaphore)."""
        if not records:
            return []
        tasks = [self.enrich_one(rec) for rec in records]
        return list(await asyncio.gather(*tasks))
