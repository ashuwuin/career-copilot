"""FixtureSearchBackend: deterministic $0 local/CI implementation of SearchBackend."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from career_agent.ports.search import (
    CompiledDealbreakers,
    DealbreakerCheck,
    ExplainResponse,
    FitReason,
    JobDetail,
    JobExplanation,
    JobSummary,
    SearchResponse,
)

DEFAULT_FIXTURES_PATH = Path(__file__).resolve().parents[2] / "evals" / "fixtures" / "jobs.json"


class FixtureSearchBackend:
    """Filters local fixture jobs deterministically enforcing 0% dealbreaker leak."""

    def __init__(self, fixtures_path: Path = DEFAULT_FIXTURES_PATH) -> None:
        raw = json.loads(fixtures_path.read_text(encoding="utf-8"))
        self._jobs: list[dict[str, Any]] = list(raw)

    def _passes_dealbreakers(
        self, job: dict[str, Any], db: CompiledDealbreakers, excluded_ids: set[UUID]
    ) -> bool:
        if not job.get("is_active", True):
            return False
        if UUID(str(job["job_id"])) in excluded_ids:
            return False
        if db.workplace_types and job.get("workplace_type") not in db.workplace_types:
            return False
        if db.country_codes or db.locations:
            country_ok = bool(
                db.country_codes
                and str(job.get("country_code") or "").upper()
                in {c.upper() for c in db.country_codes}
            )
            loc_ok = bool(
                db.locations
                and set(job.get("locations_normalized") or [])
                & {loc.lower() for loc in db.locations}
            )
            if not (country_ok or loc_ok):
                return False
        if db.min_salary_usd is not None:
            sal_max = job.get("salary_max_usd")
            if sal_max is None:
                if not db.include_undisclosed_salary:
                    return False
            elif int(sal_max) < db.min_salary_usd:
                return False
        if (
            db.max_yoe is not None
            and job.get("min_yoe") is not None
            and int(job["min_yoe"]) > db.max_yoe
        ):
            return False
        if db.management_required is False and job.get("management_required") is True:
            return False
        if db.management_required is True and job.get("management_required") is not True:
            return False
        if db.excluded_industries:
            excl_ind = {i.lower() for i in db.excluded_industries}
            if set(t.lower() for t in (job.get("industry_tags") or [])) & excl_ind:
                return False
        if db.excluded_companies:
            excl_co = {c.lower() for c in db.excluded_companies}
            if str(job.get("company_name_norm") or "").lower() in excl_co:
                return False
        return True

    async def search(
        self,
        query: str,
        dealbreakers: CompiledDealbreakers,
        exclude_job_ids: list[UUID],
        limit: int = 20,
    ) -> SearchResponse:
        excluded_set = set(exclude_job_ids)
        tokens = [t.lower() for t in query.split() if len(t) > 2]

        scored: list[tuple[float, dict[str, Any]]] = []
        for job in self._jobs:
            if not self._passes_dealbreakers(job, dealbreakers, excluded_set):
                continue
            haystack = (
                f"{job['title']} {job['description_plain']} "
                f"{' '.join(job.get('hard_requirements') or [])}"
            ).lower()
            hits = sum(1 for tok in tokens if tok in haystack)
            score = round(1.0 / (60 + 1) + (hits * 0.005), 4)
            scored.append((score, job))

        scored.sort(key=lambda pair: (-pair[0], str(pair[1]["job_id"])))
        top = scored[:limit]
        results = [
            JobSummary(
                job_id=UUID(str(job["job_id"])),
                title=job["title"],
                company_name=job["company_name"],
                url=job["url"],
                workplace_type=job["workplace_type"],
                locations_normalized=list(job.get("locations_normalized") or []),
                industry_tags=list(job.get("industry_tags") or []),
                salary_min_usd=job.get("salary_min_usd"),
                salary_max_usd=job.get("salary_max_usd"),
                min_yoe=job.get("min_yoe"),
                rrf_score=score,
                vector_rank=idx + 1,
                fts_rank=idx + 1,
            )
            for idx, (score, job) in enumerate(top)
        ]
        return SearchResponse(results=results, total_candidates=len(scored), latency_ms=1.2)

    async def get_job(self, job_id: UUID) -> JobDetail:
        for job in self._jobs:
            if UUID(str(job["job_id"])) == job_id:
                return JobDetail.model_validate(job)
        raise KeyError(f"Job {job_id} not found in fixture backend")

    async def explain(
        self,
        job_ids: list[UUID],
        profile_summary: dict[str, Any],
        preference_summary: dict[str, Any],
    ) -> ExplainResponse:
        explanations: list[JobExplanation] = []
        for jid in job_ids[:15]:
            job = await self.get_job(jid)
            explanations.append(
                JobExplanation(
                    job_id=jid,
                    fit_score=0.86,
                    fit_reasons=[
                        FitReason(
                            claim=f"Matches {job.title} technical scope",
                            jd_quote=job.description_plain[:120],
                        )
                    ],
                    open_questions=["Confirm equity refresh policy and timezone overlap."],
                    dealbreaker_check=DealbreakerCheck(
                        passed=True, notes="All compiled Stage A dealbreakers satisfied."
                    ),
                )
            )
        return ExplainResponse(explanations=explanations)
