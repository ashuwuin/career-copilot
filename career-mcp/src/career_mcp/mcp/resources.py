"""Read-only MCP resources scoped strictly by server-verified Bearer PAT (zero user_id args)."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from career_mcp.auth.pat import get_current_user
from career_mcp.ports.agent import AgentPort


def register_resources(mcp: MCPServer, *, agent: AgentPort) -> None:
    """Register career://profile, career://preferences, and career://matches/latest."""

    @mcp.resource("career://profile", mime_type="application/json")
    async def get_profile_resource() -> str:
        """Authenticated user's active candidate_profiles.structured_json + fact_ledger."""
        user = get_current_user()
        profile = await agent.get_profile(user.user_id)
        return json.dumps(profile.model_dump(mode="json"), indent=2)

    @mcp.resource("career://preferences", mime_type="application/json")
    async def get_preferences_resource() -> str:
        """Authenticated user's active scalar/set preference_facts + compiled dealbreakers."""
        user = get_current_user()
        prefs = await agent.get_preferences(user.user_id)
        return json.dumps(prefs.model_dump(mode="json"), indent=2)

    @mcp.resource("career://matches/latest", mime_type="application/json")
    async def get_latest_matches_resource() -> str:
        """Authenticated user's most recent sent_matches and match_feedback."""
        user = get_current_user()
        matches = await agent.get_matches(user.user_id)
        return json.dumps(matches.model_dump(mode="json"), indent=2)
