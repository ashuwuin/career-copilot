"""Structured JSON resume diff schema and LLM/deterministic generator."""

from __future__ import annotations

import json
from typing import Any, Literal

from openai import AsyncOpenAI
from pydantic import BaseModel, Field


class ResumeEdit(BaseModel):
    section: str
    target_fact_id: str
    original_text: str
    suggested_text: str
    grounded_fact_ids: list[str] = Field(default_factory=list)
    change_type: Literal["rephrase", "reorder", "emphasize"] = "rephrase"
    rationale: str = ""


class ResumeGap(BaseModel):
    jd_requirement: str
    status: Literal["missing", "partial"] = "missing"
    nearest_fact_id: str | None = None
    question_for_user: str


class TailorDiffPayload(BaseModel):
    edits: list[ResumeEdit] = Field(default_factory=list)
    gaps: list[ResumeGap] = Field(default_factory=list)


DIFF_SYSTEM_PROMPT = """You tailor resume bullets strictly from a verified fact_ledger.
Return ONLY valid JSON: {"edits": [...], "gaps": [...]}.
Rules:
1. Every edit MUST cite valid grounded_fact_ids from fact_ledger.fact_by_id.
2. NEVER invent numbers, percentages, latencies, or scales absent from grounded_fact_ids.
3. NEVER introduce employers, titles, or technical skills absent from fact_ledger.entities/skills.
4. Put any JD requirement missing from the candidate's profile into gaps[] with a question_for_user.
"""


async def generate_tailor_diff(
    *,
    profile: dict[str, Any],
    job: dict[str, Any],
    openai_client: AsyncOpenAI | None = None,
    model: str = "gpt-4o-mini",
    retry_feedback: str | None = None,
) -> TailorDiffPayload:
    """Generate structured edits[] + gaps[] via LLM, or deterministically in fixture mode."""
    if openai_client is None:
        return generate_deterministic_diff(profile=profile, job=job)

    user_content: dict[str, Any] = {
        "fact_ledger": profile.get("fact_ledger") or {},
        "job": {
            "title": job.get("title"),
            "company_name": job.get("company_name"),
            "hard_requirements": job.get("hard_requirements") or [],
            "description_plain": str(job.get("description_plain") or "")[:3000],
        },
    }
    if retry_feedback:
        user_content["previous_verification_violation"] = retry_feedback

    resp = await openai_client.chat.completions.create(
        model=model,
        temperature=0.0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": DIFF_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_content)},
        ],
    )
    raw = resp.choices[0].message.content or '{"edits": [], "gaps": []}'
    return TailorDiffPayload.model_validate(json.loads(raw))


def generate_deterministic_diff(
    *, profile: dict[str, Any], job: dict[str, Any]
) -> TailorDiffPayload:
    """Zero-LLM deterministic diff generator for standalone fixture/CI mode."""
    ledger = profile.get("fact_ledger") or {}
    fact_by_id: dict[str, str] = ledger.get("fact_by_id") or {}
    owned_skills_lower = {s.lower() for s in (ledger.get("skills") or [])}

    edits: list[ResumeEdit] = []
    for fid, text in list(fact_by_id.items())[:2]:
        if fid.startswith("exp_"):
            edits.append(
                ResumeEdit(
                    section="Experience",
                    target_fact_id=fid,
                    original_text=text,
                    suggested_text=f"Highlighted for {job.get('title', 'target role')}: {text}",
                    grounded_fact_ids=[fid],
                    change_type="emphasize",
                    rationale=(
                        "Emphasizes directly relevant confirmed experience without altering facts."
                    ),
                )
            )

    gaps: list[ResumeGap] = []
    for req in job.get("hard_requirements") or []:
        if str(req).lower() not in owned_skills_lower:
            gaps.append(
                ResumeGap(
                    jd_requirement=str(req),
                    status="missing",
                    nearest_fact_id=next(iter(fact_by_id.keys()), None),
                    question_for_user=(
                        f"The job requires '{req}', which is not in your confirmed profile. "
                        f"Do you have hands-on experience with {req} to add?"
                    ),
                )
            )

    return TailorDiffPayload(edits=edits, gaps=gaps)
