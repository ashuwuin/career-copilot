"""MCPServer (mcp 2.x) factory for stateless Streamable-HTTP gateway."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from openai import AsyncOpenAI

from career_mcp.mcp.resources import register_resources
from career_mcp.mcp.tools import register_tools
from career_mcp.ports.agent import AgentPort
from career_mcp.ports.radar import RadarPort


def build_mcp_server(
    *,
    radar: RadarPort,
    agent: AgentPort,
    openai_client: AsyncOpenAI | None = None,
    chat_model: str = "gpt-4o-mini",
) -> MCPServer:
    """Create an MCPServer instance wired with all 3 resources and 5 tools."""
    mcp = MCPServer("career-mcp")
    register_resources(mcp, agent=agent)
    register_tools(
        mcp,
        radar=radar,
        agent=agent,
        openai_client=openai_client,
        chat_model=chat_model,
    )
    return mcp
