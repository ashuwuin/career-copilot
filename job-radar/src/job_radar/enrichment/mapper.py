"""Deterministic ATS field normalization executed before touching any LLM."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from job_radar.ingestors.base import RawJob

COUNTRY_PATTERNS: list[tuple[str, str]] = [
    (
        r"\b(united states|usa|u\.s\.a\.|u\.s\.|california|new york|texas|seattle|"
        r"san francisco|austin|boston|chicago|remote\s*[-–—]?\s*us)\b",
        "US",
    ),
    (
        r"\b(india|bengaluru|bangalore|hyderabad|mumbai|pune|"
        r"gurugram|gurgaon|noida|delhi|chennai)\b",
        "IN",
    ),
    (r"\b(united kingdom|uk|london|manchester|edinburgh|cambridge)\b", "GB"),
    (r"\b(canada|toronto|vancouver|montreal|ottawa|waterloo)\b", "CA"),
    (r"\b(germany|berlin|munich|hamburg|frankfurt)\b", "DE"),
    (r"\b(france|paris|lyon)\b", "FR"),
    (r"\b(singapore)\b", "SG"),
    (r"\b(australia|sydney|melbourne)\b", "AU"),
    (r"\b(ireland|dublin)\b", "IE"),
    (r"\b(netherlands|amsterdam)\b", "NL"),
    (r"\b(japan|tokyo)\b", "JP"),
]


def normalize_company_name(name: str) -> str:
    """Lowercase, strip punctuation/whitespace for exact excluded_companies matching."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def infer_workplace_type(raw_workplace_type: str | None, raw_location: str, title: str) -> str:
    """Map ATS workplaceType or location/title heuristics to onsite|hybrid|remote|unknown."""
    if raw_workplace_type:
        val = raw_workplace_type.strip().lower()
        if val in ("remote", "hybrid", "onsite"):
            return val
        if val in ("on-site", "in-office", "office"):
            return "onsite"

    haystack = f"{raw_location} {title}".lower()
    if "hybrid" in haystack:
        return "hybrid"
    if "remote" in haystack or "distributed" in haystack or "anywhere" in haystack:
        return "remote"
    if "on-site" in haystack or "onsite" in haystack or "in-office" in haystack:
        return "onsite"
    return "unknown"


def infer_country_code(locations: list[str]) -> str | None:
    """Infer ISO-3166 alpha-2 country code from raw location strings."""
    joined = " | ".join(locations).lower()
    if not joined:
        return None
    for pattern, code in COUNTRY_PATTERNS:
        if re.search(pattern, joined):
            return code
    return None


def normalize_locations(raw_locations: list[str]) -> list[str]:
    """Normalize raw location strings into clean lowercase slugs for GIN array overlap."""
    slugs: list[str] = []
    for loc in raw_locations:
        for part in re.split(r"[;|/]", loc):
            cleaned = re.sub(r"[^a-z0-9]+", "_", part.strip().lower()).strip("_")
            if cleaned and cleaned not in slugs:
                slugs.append(cleaned)
    return slugs


def map_deterministic_fields(
    *,
    raw: RawJob,
    company_id: UUID,
    company_name: str,
    company_name_norm: str,
    company_industry_tags: list[str],
    content_hash: str,
) -> dict[str, Any]:
    """Build a radar.jobs DB record using deterministic Python rules (zero LLM calls)."""
    all_raw_locs = raw.raw_locations or ([raw.raw_location] if raw.raw_location else [])
    workplace_type = infer_workplace_type(raw.raw_workplace_type, raw.raw_location, raw.title)
    country_code = infer_country_code(all_raw_locs)
    locations_norm = normalize_locations(all_raw_locs)
    if workplace_type == "remote" and country_code:
        remote_slug = f"remote_{country_code.lower()}"
        if remote_slug not in locations_norm:
            locations_norm.append(remote_slug)

    return {
        "company_id": company_id,
        "external_id": raw.external_id,
        "url": raw.url,
        "title": raw.title,
        "company_name": company_name,
        "company_name_norm": company_name_norm or normalize_company_name(company_name),
        "description_plain": raw.description_plain,
        "content_hash": content_hash,
        "workplace_type": workplace_type,
        "country_code": country_code,
        "locations_normalized": locations_norm,
        "industry_tags": sorted({t.strip().lower() for t in company_industry_tags if t.strip()}),
        "min_yoe": None,
        "max_yoe": None,
        "salary_min": None,
        "salary_max": None,
        "currency": None,
        "salary_min_usd": None,
        "salary_max_usd": None,
        "management_required": None,
        "hard_requirements": [],
        "embedding": None,
        "enriched_at": None,
    }
