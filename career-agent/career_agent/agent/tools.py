"""Native LLM tools=[...] schemas with server-side user_id & dealbreaker injection."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from career_agent.db.repository import AgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.ports.search import SearchBackend

# OpenAI-compatible function-calling schemas (note: zero user_id or dealbreaker override params)
NATIVE_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_opportunities",
            "description": (
                "Search active jobs matching a semantic/keyword query. "
                "User dealbreakers and previously sent matches are enforced server-side."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Role/skills search query"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_job_details",
            "description": "Retrieve full normalized job details by job_id UUID.",
            "parameters": {
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "explain_job_fit",
            "description": "Get grounded fit explanation with verbatim JD quotes for a job_id.",
            "parameters": {
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_active_profile_and_prefs",
            "description": (
                "Return the authenticated user's verified fact_ledger and active preferences."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class ServerEnforcedToolExecutor:
    """Executes native LLM tool calls while injecting user_id & hard dealbreakers server-side."""

    def __init__(
        self,
        repo: AgentRepository,
        pref_store: PreferenceStore,
        search_backend: SearchBackend,
    ) -> None:
        self.repo = repo
        self.pref_store = pref_store
        self.search_backend = search_backend

    async def execute(
        self, user_id: UUID, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_name == "search_opportunities":
            query = str(arguments.get("query") or "")
            limit = min(max(int(arguments.get("limit", 10)), 1), 20)
            # Server-side injection: the LLM can NEVER relax or omit hard dealbreakers
            dealbreakers = await self.pref_store.compile_dealbreakers(user_id)
            sent = await self.repo.list_sent_matches(user_id, limit=200)
            exclude_ids = [m.job_id for m in sent]
            resp = await self.search_backend.search(
                query=query,
                dealbreakers=dealbreakers,
                exclude_job_ids=exclude_ids,
                limit=limit,
            )
            return resp.model_dump(mode="json")

        if tool_name == "get_job_details":
            job_id = UUID(str(arguments["job_id"]))
            detail = await self.search_backend.get_job(job_id)
            return detail.model_dump(mode="json")

        if tool_name == "explain_job_fit":
            job_id = UUID(str(arguments["job_id"]))
            profile = await self.repo.get_active_profile(user_id)
            facts = await self.repo.list_preference_facts(user_id)
            resp_exp = await self.search_backend.explain(
                job_ids=[job_id],
                profile_summary=profile.structured_json if profile else {},
                preference_summary=self.pref_store.summarize_active(facts),
            )
            return resp_exp.model_dump(mode="json")

        if tool_name == "get_active_profile_and_prefs":
            profile = await self.repo.get_active_profile(user_id)
            facts = await self.repo.list_preference_facts(user_id)
            return {
                "profile": profile.structured_json if profile else None,
                "preferences": self.pref_store.summarize_active(facts),
            }

        raise ValueError(f"Unknown tool: {tool_name}")
