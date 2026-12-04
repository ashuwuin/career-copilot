"""5 core MCP tools scoped strictly via Bearer PAT contextvar (zero user_id args)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from uuid import UUID

from mcp.server.mcpserver import MCPServer
from openai import AsyncOpenAI

from career_mcp.auth.pat import get_current_user
from career_mcp.diff_verifier.generator import TailorDiffPayload, generate_tailor_diff
from career_mcp.diff_verifier.renderer import render_resume_diff_markdown
from career_mcp.diff_verifier.verifier import verify_with_single_retry
from career_mcp.ports.agent import AgentPort
from career_mcp.ports.radar import RadarPort, SearchFilters


def register_tools(
    mcp: MCPServer,
    *,
    radar: RadarPort,
    agent: AgentPort,
    openai_client: AsyncOpenAI | None = None,
    chat_model: str = "gpt-4o-mini",
) -> None:
    """Register all 5 core MCP tools on the FastMCP server."""

    @mcp.tool()
    async def search_opportunities(
        query: str,
        limit: int = 10,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Search active jobs with user dealbreakers enforced from career-agent."""
        user = get_current_user()
        prefs = await agent.get_preferences(user.user_id)
        merged_filters: dict[str, Any] = dict(prefs.dealbreakers)
        if overrides:
            # Allow narrowing (e.g. workplace_types, locations) without dropping hard exclusions
            for key, val in overrides.items():
                if key in ("excluded_industries", "excluded_companies"):
                    existing = list(merged_filters.get(key) or [])
                    extra = list(val) if isinstance(val, list) else [val]
                    merged_filters[key] = sorted(set(existing + extra))
                elif key in ("workplace_types", "locations", "country_codes", "max_yoe"):
                    merged_filters[key] = val
                elif key == "min_salary_usd" and isinstance(val, int):
                    curr = merged_filters.get("min_salary_usd")
                    merged_filters[key] = max(int(curr), val) if curr is not None else val

        filters = SearchFilters.model_validate(merged_filters)
        bounded_limit = min(max(limit, 1), 25)
        resp = await radar.search(query=query, filters=filters, limit=bounded_limit)
        return resp.model_dump(mode="json")

    @mcp.tool()
    async def explain_fit(job_id: str) -> dict[str, Any]:
        """Return grounded fit reasons (with JD quotes), dealbreaker check, and open questions."""
        user = get_current_user()
        jid = UUID(job_id)
        # Concurrent upstream calls avoid sequential cold-start cascades
        profile, prefs = await asyncio.gather(
            agent.get_profile(user.user_id),
            agent.get_preferences(user.user_id),
        )
        resp = await radar.explain(
            job_ids=[jid],
            candidate_profile=profile.structured_json,
            preference_summary=prefs.active,
        )
        return resp.model_dump(mode="json")

    @mcp.tool()
    async def update_preferences(instruction: str) -> dict[str, Any]:
        """Apply natural-language ADD|REMOVE|REPLACE preference updates and return before/after."""
        user = get_current_user()
        result = await agent.update_preferences(user.user_id, instruction)
        return result.model_dump(mode="json")

    @mcp.tool()
    async def submit_feedback(
        job_id: str,
        sentiment: Literal["up", "down"],
        reason_code: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Record match feedback with source='mcp' in career-agent."""
        user = get_current_user()
        record = await agent.submit_feedback(
            user_id=user.user_id,
            job_id=UUID(job_id),
            sentiment=sentiment,
            reason_code=reason_code,
            notes=notes,
        )
        return record.model_dump(mode="json")

    @mcp.tool()
    async def tailor_resume_diff(job_id: str) -> dict[str, Any]:
        """Generate a verified zero-fabrication Markdown resume diff + flagged gaps[]."""
        user = get_current_user()
        jid = UUID(job_id)
        profile, job = await asyncio.gather(
            agent.get_profile(user.user_id),
            radar.get_job(jid),
        )
        job_dict = job.model_dump(mode="json")
        fact_ledger = profile.structured_json.get("fact_ledger") or {}

        initial = await generate_tailor_diff(
            profile=profile.structured_json,
            job=job_dict,
            openai_client=openai_client,
            model=chat_model,
        )

        async def _retry(feedback: str) -> TailorDiffPayload:
            return await generate_tailor_diff(
                profile=profile.structured_json,
                job=job_dict,
                openai_client=openai_client,
                model=chat_model,
                retry_feedback=feedback,
            )

        verified = await verify_with_single_retry(
            initial,
            fact_ledger,
            retry_generator=_retry if openai_client is not None else None,
            job_title=job.title,
        )
        markdown = render_resume_diff_markdown(
            job_title=job.title,
            company_name=job.company_name,
            result=verified,
        )
        return {
            "job_id": str(job.job_id),
            "markdown": markdown,
            "verified_edits_count": len(verified.verified_edits),
            "gaps_count": len(verified.gaps),
            "blocked_violations": [v.model_dump(mode="json") for v in verified.violations],
        }
