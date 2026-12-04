"""Stage C: Grounded LLM reranker & fit explainer (on-demand, decoupled from Stage B)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from openai import AsyncOpenAI
from pydantic import BaseModel, Field

EXPLAINER_SYSTEM_PROMPT = """You are a strict, evidence-grounded job fit evaluator.
Given a candidate profile, optional preference summary, and up to 15 job records, evaluate each job.
Return ONLY valid JSON of the form: {"explanations": [...]}.
For each job return:
- job_id: exact UUID string from input
- fit_score: float between 0.0 and 1.0
- fit_reasons: array of {"claim": str, "jd_quote": str} with verbatim quotes from description_plain
- open_questions: array of concise ambiguities to probe (e.g. equity, timezone overlap)
- dealbreaker_check: {"passed": bool, "notes": str}
Never fabricate skills or quotes not present in the provided description_plain.
"""


class FitReason(BaseModel):
    claim: str
    jd_quote: str


class DealbreakerCheck(BaseModel):
    passed: bool
    notes: str


class JobExplanation(BaseModel):
    job_id: UUID
    fit_score: float = Field(ge=0.0, le=1.0)
    fit_reasons: list[FitReason] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    dealbreaker_check: DealbreakerCheck


class ExplainPayload(BaseModel):
    explanations: list[JobExplanation] = Field(default_factory=list)


class StageCExplainer:
    """On-demand gpt-4o-mini grounded reranker & explainer."""

    def __init__(self, client: AsyncOpenAI, *, model: str = "gpt-4o-mini") -> None:
        self.client = client
        self.model = model

    async def explain_jobs(
        self,
        jobs: list[dict[str, Any]],
        candidate_profile: dict[str, Any],
        preference_summary: dict[str, Any] | None = None,
    ) -> list[JobExplanation]:
        if not jobs:
            return []

        trimmed_jobs = [
            {
                "job_id": str(j["job_id"]),
                "title": j["title"],
                "company_name": j["company_name"],
                "workplace_type": j.get("workplace_type"),
                "locations_normalized": j.get("locations_normalized", []),
                "salary_min_usd": j.get("salary_min_usd"),
                "salary_max_usd": j.get("salary_max_usd"),
                "min_yoe": j.get("min_yoe"),
                "description_plain": str(j.get("description_plain", ""))[:3500],
            }
            for j in jobs[:15]
        ]

        user_payload = {
            "candidate_profile": candidate_profile,
            "preference_summary": preference_summary or {},
            "jobs": trimmed_jobs,
        }

        resp = await self.client.chat.completions.create(
            model=self.model,
            temperature=0.0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": EXPLAINER_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_payload)},
            ],
        )
        raw = resp.choices[0].message.content or '{"explanations": []}'
        parsed = ExplainPayload.model_validate(json.loads(raw))
        return parsed.explanations
