"""Deterministic fact_ledger generator for candidate_profiles.structured_json.

Produces canonical fact_ids (exp_0.b_0, proj_0.b_0, edu_0) and allowlists
(entities, skills, metrics) consumed by career-mcp's zero-fabrication diff verifier.
"""

from __future__ import annotations

import re
from typing import Any

METRIC_PATTERN = re.compile(
    r"(?:\$\d+(?:,\d{3})*(?:\.\d+)?[kKmMbB]?|\b\d+(?:\.\d+)?%|\b\d+(?:\.\d+)?x\b|"
    r"\bp\d{2}\b|\b\d+(?:,\d{3})+\+?|\b\d+\s*(?:ms|s|sec|mins?|hours?|req/s|rps|qps|TB|GB|MB)\b)",
    re.IGNORECASE,
)

KNOWN_SKILL_TOKENS: tuple[str, ...] = (
    "Python",
    "PostgreSQL",
    "Postgres",
    "pgvector",
    "FastAPI",
    "Redis",
    "Docker",
    "Kubernetes",
    "TypeScript",
    "JavaScript",
    "React",
    "Next.js",
    "Go",
    "Rust",
    "Java",
    "C++",
    "PyTorch",
    "TensorFlow",
    "AWS",
    "GCP",
    "Kafka",
    "GraphQL",
    "SQL",
    "OpenAI",
    "LangChain",
    "aiogram",
)


def extract_metrics(text: str) -> list[str]:
    """Extract quantitative tokens (percentages, currency, multipliers, latencies, counts)."""
    return list(dict.fromkeys(m.group(0) for m in METRIC_PATTERN.finditer(text)))


def extract_skills(text: str, explicit_skills: list[str] | None = None) -> list[str]:
    """Extract normalized technical skills present in confirmed profile text."""
    found: list[str] = list(explicit_skills or [])
    lower = text.lower()
    for skill in KNOWN_SKILL_TOKENS:
        if re.search(rf"\b{re.escape(skill.lower())}\b", lower) and skill not in found:
            found.append(skill)
    return found


def build_structured_profile_with_fact_ledger(
    *,
    experiences: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    education: list[dict[str, Any]],
    explicit_skills: list[str] | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Assign deterministic fact_ids and compile structured_json.fact_ledger."""
    fact_by_id: dict[str, str] = {}
    entities: list[str] = []
    all_text_chunks: list[str] = [summary] if summary else []

    norm_experiences: list[dict[str, Any]] = []
    for idx, exp in enumerate(experiences):
        exp_id = f"exp_{idx}"
        company = str(exp.get("company") or "").strip()
        title = str(exp.get("title") or "").strip()
        start_date = str(exp.get("start_date") or "").strip()
        end_date = str(exp.get("end_date") or "").strip()
        for ent in (company, title, start_date, end_date):
            if ent and ent not in entities:
                entities.append(ent)

        norm_bullets: list[dict[str, str]] = []
        for b_idx, bullet in enumerate(exp.get("bullets") or []):
            text = (
                str(bullet.get("text") if isinstance(bullet, dict) else bullet).strip()
            )
            if not text:
                continue
            fact_id = f"{exp_id}.b_{b_idx}"
            norm_bullets.append({"fact_id": fact_id, "text": text})
            fact_by_id[fact_id] = text
            all_text_chunks.append(text)

        norm_experiences.append(
            {
                "id": exp_id,
                "company": company,
                "title": title,
                "start_date": start_date,
                "end_date": end_date,
                "bullets": norm_bullets,
            }
        )

    norm_projects: list[dict[str, Any]] = []
    for idx, proj in enumerate(projects):
        proj_id = f"proj_{idx}"
        name = str(proj.get("name") or "").strip()
        if name and name not in entities:
            entities.append(name)

        norm_bullets = []
        for b_idx, bullet in enumerate(proj.get("bullets") or []):
            text = (
                str(bullet.get("text") if isinstance(bullet, dict) else bullet).strip()
            )
            if not text:
                continue
            fact_id = f"{proj_id}.b_{b_idx}"
            norm_bullets.append({"fact_id": fact_id, "text": text})
            fact_by_id[fact_id] = text
            all_text_chunks.append(text)

        norm_projects.append({"id": proj_id, "name": name, "bullets": norm_bullets})

    norm_education: list[dict[str, str]] = []
    for idx, edu in enumerate(education):
        fact_id = f"edu_{idx}"
        institution = str(edu.get("institution") or "").strip()
        degree = str(edu.get("degree") or "").strip()
        dates = str(edu.get("dates") or "").strip()
        for ent in (institution, degree, dates):
            if ent and ent not in entities:
                entities.append(ent)
        formatted = f"{degree}, {institution} ({dates})".strip(" ,()")
        fact_by_id[fact_id] = formatted
        all_text_chunks.append(formatted)
        norm_education.append(
            {
                "fact_id": fact_id,
                "institution": institution,
                "degree": degree,
                "dates": dates,
            }
        )

    full_text = "\n".join(all_text_chunks)
    skills = extract_skills(full_text, explicit_skills=explicit_skills)
    metrics = extract_metrics(full_text)

    return {
        "summary": summary,
        "experiences": norm_experiences,
        "projects": norm_projects,
        "education": norm_education,
        "fact_ledger": {
            "fact_by_id": fact_by_id,
            "entities": entities,
            "skills": skills,
            "metrics": metrics,
        },
    }
