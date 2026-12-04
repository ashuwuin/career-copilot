"""Deterministic zero-fabrication verifier (hard Python gate before rendering Markdown)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field

from career_mcp.diff_verifier.generator import ResumeEdit, ResumeGap, TailorDiffPayload

NUMERIC_TOKEN_RE = re.compile(
    r"(?:\$\d+(?:,\d{3})*(?:\.\d+)?[kKmMbB]?|\b\d+(?:,\d{3})*(?:\.\d+)?(?:%|x\b|\b))",
    re.IGNORECASE,
)

# Technical skill vocabulary checked whenever newly introduced in suggested_text
TRACKED_TECH_SKILLS: tuple[str, ...] = (
    "Python",
    "PostgreSQL",
    "Postgres",
    "pgvector",
    "FastAPI",
    "Redis",
    "Docker",
    "Kubernetes",
    "K8s",
    "TypeScript",
    "JavaScript",
    "React",
    "Next.js",
    "Go",
    "Golang",
    "Rust",
    "Java",
    "C++",
    "PyTorch",
    "TensorFlow",
    "AWS",
    "GCP",
    "Azure",
    "Kafka",
    "GraphQL",
    "Terraform",
    "Spark",
    "Airflow",
    "Snowflake",
    "SQL",
)

PROPER_ENTITY_RE = re.compile(r"\b([A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+)+)\b")


class EditViolation(BaseModel):
    target_fact_id: str
    reason: str


class VerificationResult(BaseModel):
    verified_edits: list[ResumeEdit] = Field(default_factory=list)
    gaps: list[ResumeGap] = Field(default_factory=list)
    violations: list[EditViolation] = Field(default_factory=list)


def _extract_numeric_tokens(text: str) -> set[str]:
    return {m.group(0).lower() for m in NUMERIC_TOKEN_RE.finditer(text)}


def _extract_tech_skills(text: str) -> set[str]:
    found: set[str] = set()
    lower = text.lower()
    for skill in TRACKED_TECH_SKILLS:
        if re.search(rf"(?<!\w){re.escape(skill.lower())}(?!\w)", lower):
            found.add(skill.lower())
    return found


def _extract_proper_entities(text: str) -> set[str]:
    return {m.group(1).strip() for m in PROPER_ENTITY_RE.finditer(text)}


def verify_single_edit(
    edit: ResumeEdit,
    fact_ledger: dict[str, Any],
    *,
    job_title: str = "",
) -> str | None:
    """Return None if edit passes all 3 invariants, or a specific violation reason string."""
    fact_by_id: dict[str, str] = fact_ledger.get("fact_by_id") or {}

    # 1. Citation Check
    if not edit.grounded_fact_ids:
        return "Citation violation: grounded_fact_ids must be non-empty."
    missing_ids = [fid for fid in edit.grounded_fact_ids if fid not in fact_by_id]
    if missing_ids:
        return f"Citation violation: unknown grounded_fact_ids {missing_ids}."
    if edit.target_fact_id not in fact_by_id:
        return f"Citation violation: unknown target_fact_id '{edit.target_fact_id}'."
    if fact_by_id[edit.target_fact_id].strip() != edit.original_text.strip():
        return (
            f"Citation violation: original_text does not match canonical text for "
            f"'{edit.target_fact_id}'."
        )

    grounded_corpus = " ".join(fact_by_id[fid] for fid in edit.grounded_fact_ids)

    # 2. Numeric / Metric Invariant
    suggested_nums = _extract_numeric_tokens(edit.suggested_text)
    grounded_nums = _extract_numeric_tokens(grounded_corpus)
    invented_nums = sorted(suggested_nums - grounded_nums)
    if invented_nums:
        return (
            f"Numeric/metric fabrication blocked: tokens {invented_nums} are not present "
            f"in grounded facts {edit.grounded_fact_ids}."
        )

    # 3. Entity & Skill Allowlist Check (for newly introduced tokens not in original_text)
    allowed_skills = {s.lower() for s in (fact_ledger.get("skills") or [])}
    orig_skills = _extract_tech_skills(edit.original_text)
    sugg_skills = _extract_tech_skills(edit.suggested_text)
    new_skills = sugg_skills - orig_skills
    unowned_skills = sorted(s for s in new_skills if s not in allowed_skills)
    if unowned_skills:
        return (
            f"Unowned skill injection blocked: {unowned_skills} not found in fact_ledger.skills."
        )

    allowed_entities_lower = {e.lower() for e in (fact_ledger.get("entities") or [])}
    if job_title:
        allowed_entities_lower.add(job_title.lower())
    orig_entities = _extract_proper_entities(edit.original_text)
    sugg_entities = _extract_proper_entities(edit.suggested_text)
    for ent in sorted(sugg_entities - orig_entities):
        ent_l = ent.lower()
        # Allow if present in grounded corpus, allowlist entities, or job title prefix
        if (
            ent_l in grounded_corpus.lower()
            or ent_l in allowed_entities_lower
            or any(ent_l in allowed for allowed in allowed_entities_lower)
        ):
            continue
        return (
            f"Hallucinated entity blocked: '{ent}' is not in "
            "fact_ledger.entities or grounded facts."
        )

    return None


def verify_diff_payload(
    payload: TailorDiffPayload,
    fact_ledger: dict[str, Any],
    *,
    job_title: str = "",
) -> VerificationResult:
    """Verify all edits in a TailorDiffPayload; collect violations for any failing edit."""
    verified: list[ResumeEdit] = []
    violations: list[EditViolation] = []

    for edit in payload.edits:
        err = verify_single_edit(edit, fact_ledger, job_title=job_title)
        if err is None:
            verified.append(edit)
        else:
            violations.append(EditViolation(target_fact_id=edit.target_fact_id, reason=err))

    return VerificationResult(
        verified_edits=verified,
        gaps=list(payload.gaps),
        violations=violations,
    )


async def verify_with_single_retry(
    initial_payload: TailorDiffPayload,
    fact_ledger: dict[str, Any],
    *,
    retry_generator: Callable[[str], Awaitable[TailorDiffPayload]] | None = None,
    job_title: str = "",
) -> VerificationResult:
    """Enforce max-1 retry on violation; downgrade still-failing edits into gaps[]."""
    first = verify_diff_payload(initial_payload, fact_ledger, job_title=job_title)
    if not first.violations:
        return first

    active_result = first
    if retry_generator is not None:
        feedback = "; ".join(v.reason for v in first.violations)
        retried_payload = await retry_generator(feedback)
        active_result = verify_diff_payload(retried_payload, fact_ledger, job_title=job_title)

    # Drop any remaining violating edits and surface them as gaps[]
    final_gaps = list(active_result.gaps)
    for v in active_result.violations:
        final_gaps.append(
            ResumeGap(
                jd_requirement=f"Unverified edit on {v.target_fact_id}",
                status="partial",
                nearest_fact_id=v.target_fact_id
                if v.target_fact_id in (fact_ledger.get("fact_by_id") or {})
                else None,
                question_for_user=(
                    f"Blocked an unverified rewrite ({v.reason}). "
                    "Please confirm any additional details you'd like included."
                ),
            )
        )

    return VerificationResult(
        verified_edits=active_result.verified_edits,
        gaps=final_gaps,
        violations=active_result.violations,
    )
