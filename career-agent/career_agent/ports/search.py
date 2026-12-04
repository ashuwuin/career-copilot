"""SearchBackend Protocol and typed DTOs shared by HTTP and Fixture backends."""

from __future__ import annotations

from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class CompiledDealbreakers(BaseModel):
    workplace_types: list[Literal["onsite", "hybrid", "remote", "unknown"]] | None = None
    country_codes: list[str] | None = None
    locations: list[str] | None = None
    min_salary_usd: int | None = None
    include_undisclosed_salary: bool = False
    max_yoe: int | None = None
    management_required: bool | None = None
    excluded_industries: list[str] | None = None
    excluded_companies: list[str] | None = None


class JobSummary(BaseModel):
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
    rrf_score: float = 0.0
    vector_rank: int | None = None
    fts_rank: int | None = None


class SearchResponse(BaseModel):
    results: list[JobSummary] = Field(default_factory=list)
    total_candidates: int = 0
    latency_ms: float = 0.0


class JobDetail(BaseModel):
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
    is_active: bool = True


class FitReason(BaseModel):
    claim: str
    jd_quote: str


class DealbreakerCheck(BaseModel):
    passed: bool
    notes: str


class JobExplanation(BaseModel):
    job_id: UUID
    fit_score: float
    fit_reasons: list[FitReason] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    dealbreaker_check: DealbreakerCheck


class ExplainResponse(BaseModel):
    explanations: list[JobExplanation] = Field(default_factory=list)


class SearchBackend(Protocol):
    """Typed contract decoupling career-agent from job-radar's database."""

    async def search(
        self,
        query: str,
        dealbreakers: CompiledDealbreakers,
        exclude_job_ids: list[UUID],
        limit: int = 20,
    ) -> SearchResponse: ...

    async def get_job(self, job_id: UUID) -> JobDetail: ...

    async def explain(
        self,
        job_ids: list[UUID],
        profile_summary: dict[str, Any],
        preference_summary: dict[str, Any],
    ) -> ExplainResponse: ...
