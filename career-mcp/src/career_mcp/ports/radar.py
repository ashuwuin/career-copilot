"""RadarPort Protocol + HttpRadarClient + FixtureRadarClient (upstream: job-radar)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

DEFAULT_JOBS_FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "jobs.json"


class SearchFilters(BaseModel):
    workplace_types: list[Literal["onsite", "hybrid", "remote", "unknown"]] | None = None
    country_codes: list[str] | None = None
    locations: list[str] | None = None
    min_salary_usd: int | None = None
    include_undisclosed_salary: bool = False
    max_yoe: int | None = None
    management_required: bool | None = None
    excluded_industries: list[str] | None = None
    excluded_companies: list[str] | None = None
    exclude_job_ids: list[UUID] | None = None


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
    rrf_score: float = 0.0
    vector_rank: int | None = None
    fts_rank: int | None = None


class SearchResponse(BaseModel):
    results: list[SearchResultItem] = Field(default_factory=list)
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


class RadarPort(Protocol):
    async def healthcheck(self) -> bool: ...

    async def search(
        self, query: str, filters: SearchFilters, limit: int = 20
    ) -> SearchResponse: ...

    async def get_job(self, job_id: UUID) -> JobDetail: ...

    async def explain(
        self,
        job_ids: list[UUID],
        candidate_profile: dict[str, Any],
        preference_summary: dict[str, Any] | None = None,
    ) -> ExplainResponse: ...


class HttpRadarClient:
    """Authenticated HTTP client for job-radar (/v1/*) with 45s read timeout & 502/503 retry."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=45.0, write=10.0, pool=5.0)
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        for attempt in range(2):
            try:
                resp = await self._client.request(
                    method, url, headers=self._headers, **kwargs
                )
                if resp.status_code in (502, 503) and attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                resp.raise_for_status()
                return resp.json()
            except httpx.ConnectTimeout:
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                raise
        raise RuntimeError(f"Exhausted retries calling {url}")

    async def healthcheck(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/healthz")
            return resp.status_code == 200
        except Exception:
            return False

    async def search(
        self, query: str, filters: SearchFilters, limit: int = 20
    ) -> SearchResponse:
        data = await self._request(
            "POST",
            "/v1/search",
            json={
                "query": query,
                "filters": filters.model_dump(mode="json", exclude_none=True),
                "limit": limit,
            },
        )
        return SearchResponse.model_validate(data)

    async def get_job(self, job_id: UUID) -> JobDetail:
        data = await self._request("GET", f"/v1/jobs/{job_id}")
        return JobDetail.model_validate(data)

    async def explain(
        self,
        job_ids: list[UUID],
        candidate_profile: dict[str, Any],
        preference_summary: dict[str, Any] | None = None,
    ) -> ExplainResponse:
        data = await self._request(
            "POST",
            "/v1/explain",
            json={
                "job_ids": [str(j) for j in job_ids],
                "candidate_profile": candidate_profile,
                "preference_summary": preference_summary,
            },
        )
        return ExplainResponse.model_validate(data)


class FixtureRadarClient:
    """Deterministic in-memory RadarPort backed by fixtures/jobs.json."""

    def __init__(self, jobs_path: Path = DEFAULT_JOBS_FIXTURE) -> None:
        self._jobs: list[dict[str, Any]] = json.loads(jobs_path.read_text(encoding="utf-8"))

    async def healthcheck(self) -> bool:
        return True

    def _matches(self, job: dict[str, Any], filters: SearchFilters) -> bool:
        if not job.get("is_active", True):
            return False
        if filters.workplace_types and job.get("workplace_type") not in filters.workplace_types:
            return False
        if filters.locations and not (
            set(job.get("locations_normalized") or [])
            & {loc.lower() for loc in filters.locations}
        ):
            return False
        if filters.min_salary_usd is not None:
            sal = job.get("salary_max_usd")
            if sal is None or int(sal) < filters.min_salary_usd:
                return False
        if filters.excluded_industries:
            excl = {i.lower() for i in filters.excluded_industries}
            if set(t.lower() for t in (job.get("industry_tags") or [])) & excl:
                return False
        if filters.excluded_companies:
            excl_co = {c.lower() for c in filters.excluded_companies}
            if str(job.get("company_name_norm") or "").lower() in excl_co:
                return False
        return True

    async def search(
        self, query: str, filters: SearchFilters, limit: int = 20
    ) -> SearchResponse:
        tokens = [t.lower() for t in query.split() if len(t) > 2]
        scored: list[tuple[float, dict[str, Any]]] = []
        for job in self._jobs:
            if not self._matches(job, filters):
                continue
            hay = f"{job['title']} {job['description_plain']}".lower()
            hits = sum(1 for tok in tokens if tok in hay)
            scored.append((round(1.0 / 61.0 + hits * 0.004, 4), job))
        scored.sort(key=lambda pair: (-pair[0], str(pair[1]["job_id"])))
        items = [
            SearchResultItem(
                job_id=UUID(str(j["job_id"])),
                title=j["title"],
                company_name=j["company_name"],
                url=j["url"],
                workplace_type=j["workplace_type"],
                locations_normalized=list(j.get("locations_normalized") or []),
                industry_tags=list(j.get("industry_tags") or []),
                salary_min_usd=j.get("salary_min_usd"),
                salary_max_usd=j.get("salary_max_usd"),
                min_yoe=j.get("min_yoe"),
                rrf_score=score,
                vector_rank=idx + 1,
                fts_rank=idx + 1,
            )
            for idx, (score, j) in enumerate(scored[:limit])
        ]
        return SearchResponse(results=items, total_candidates=len(scored), latency_ms=1.1)

    async def get_job(self, job_id: UUID) -> JobDetail:
        for job in self._jobs:
            if UUID(str(job["job_id"])) == job_id:
                return JobDetail.model_validate(job)
        raise KeyError(f"Job {job_id} not found in fixture radar")

    async def explain(
        self,
        job_ids: list[UUID],
        candidate_profile: dict[str, Any],
        preference_summary: dict[str, Any] | None = None,
    ) -> ExplainResponse:
        explanations: list[JobExplanation] = []
        for jid in job_ids[:15]:
            job = await self.get_job(jid)
            explanations.append(
                JobExplanation(
                    job_id=jid,
                    fit_score=0.88,
                    fit_reasons=[
                        FitReason(
                            claim=f"Strong backend alignment for {job.title}",
                            jd_quote=job.description_plain[:110],
                        )
                    ],
                    open_questions=["Confirm on-call rotation and equity structure."],
                    dealbreaker_check=DealbreakerCheck(
                        passed=True, notes="All active user dealbreakers satisfied."
                    ),
                )
            )
        return ExplainResponse(explanations=explanations)
