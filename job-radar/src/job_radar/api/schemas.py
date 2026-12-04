"""Pydantic v2 request and response schemas for job-radar REST /v1/* contract."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from job_radar.search.explainer import JobExplanation
from job_radar.search.filters import SearchFilters


class HealthResponse(BaseModel):
    status: str
    db: str
    pgvector_version: str | None = None


class SearchRequest(BaseModel):
    query: str = ""
    filters: SearchFilters | None = None
    limit: int = Field(default=20, ge=1, le=50)
    include_rerank: bool = False
    candidate_context: dict[str, Any] | None = None


class SearchResultItem(BaseModel):
    job_id: UUID
    title: str
    company_name: str
    url: str
    workplace_type: str
    locations_normalized: list[str] = Field(default_factory=list)
    industry_tags: list[str] = Field(default_factory=list)
    salary_min_usd: int | None = None
    salary_max_usd: int | None = None
    min_yoe: int | None = None
    rrf_score: float
    vector_rank: int | None = None
    fts_rank: int | None = None
    explanation: JobExplanation | None = None


class SearchResponse(BaseModel):
    results: list[SearchResultItem]
    total_candidates: int
    latency_ms: float


class JobDetailResponse(BaseModel):
    job_id: UUID
    company_name: str
    title: str
    url: str
    workplace_type: str
    country_code: str | None = None
    locations_normalized: list[str] = Field(default_factory=list)
    industry_tags: list[str] = Field(default_factory=list)
    min_yoe: int | None = None
    max_yoe: int | None = None
    salary_min_usd: int | None = None
    salary_max_usd: int | None = None
    hard_requirements: list[str] = Field(default_factory=list)
    description_plain: str
    is_active: bool
    last_seen_at: datetime


class ExplainRequest(BaseModel):
    job_ids: list[UUID] = Field(min_length=1, max_length=15)
    candidate_profile: dict[str, Any]
    preference_summary: dict[str, Any] | None = None


class ExplainResponse(BaseModel):
    explanations: list[JobExplanation]


class IngestRunRequest(BaseModel):
    company_slugs: list[str] | None = None
    enrich: bool = True


class IngestRunResponse(BaseModel):
    run_id: UUID
    companies_polled: int
    fetched: int
    inserted: int
    updated: int
    deactivated: int
    errors: list[dict[str, str]] = Field(default_factory=list)
