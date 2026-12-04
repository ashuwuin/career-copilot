"""HTTP port contract tests: Bearer headers, 502/503 retries, and shallow vs deep /healthz."""

from __future__ import annotations

from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from career_mcp.api.app import create_app
from career_mcp.config import Settings
from career_mcp.ports.agent import FixtureAgentClient, HttpAgentClient
from career_mcp.ports.radar import FixtureRadarClient, HttpRadarClient, SearchFilters


@pytest.mark.asyncio
async def test_http_radar_client_sends_bearer_header_and_retries_once_on_503() -> None:
    attempts = 0
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_auth.append(request.headers.get("Authorization"))
        if attempts == 1:
            return httpx.Response(503, json={"detail": "Cold start waking up"})
        return httpx.Response(200, json={"results": [], "total_candidates": 0, "latency_ms": 12.5})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as async_client:
        radar = HttpRadarClient(
            "https://radar.test", "radar-secret-key", client=async_client
        )
        resp = await radar.search("python", SearchFilters(), limit=5)

    assert attempts == 2
    assert seen_auth == ["Bearer radar-secret-key", "Bearer radar-secret-key"]
    assert resp.total_candidates == 0


@pytest.mark.asyncio
async def test_http_agent_client_sends_bearer_header_and_retries_once_on_502() -> None:
    attempts = 0
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_auth.append(request.headers.get("Authorization"))
        if attempts == 1:
            return httpx.Response(502, json={"detail": "Bad gateway"})
        return httpx.Response(
            200,
            json={
                "user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
                "scopes": ["read", "write"],
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as async_client:
        agent = HttpAgentClient(
            "https://agent.test", "agent-secret-key", client=async_client
        )
        user = await agent.verify_pat("pat_demo")

    assert attempts == 2
    assert seen_auth == ["Bearer agent-secret-key", "Bearer agent-secret-key"]
    assert user is not None
    assert user.user_id == UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")


def test_healthz_is_shallow_by_default_and_probes_upstreams_when_deep() -> None:
    class _CountingRadar(FixtureRadarClient):
        def __init__(self) -> None:
            super().__init__()
            self.health_calls = 0

        async def healthcheck(self) -> bool:
            self.health_calls += 1
            return True

    class _CountingAgent(FixtureAgentClient):
        def __init__(self) -> None:
            super().__init__()
            self.health_calls = 0

        async def healthcheck(self) -> bool:
            self.health_calls += 1
            return True

    radar = _CountingRadar()
    agent = _CountingAgent()
    app = create_app(settings=Settings(mcp_backend="fixture"), radar=radar, agent=agent)

    with TestClient(app) as client:
        # Shallow /healthz must NOT wake upstreams
        r_shallow = client.get("/healthz")
        assert r_shallow.status_code == 200
        assert r_shallow.json() == {"status": "ok", "backend": "fixture"}
        assert radar.health_calls == 0
        assert agent.health_calls == 0

        # ?deep=true probes both upstreams
        r_deep = client.get("/healthz?deep=true")
        assert r_deep.status_code == 200
        assert r_deep.json()["upstreams"] == {"job_radar": True, "career_agent": True}
        assert radar.health_calls == 1
        assert agent.health_calls == 1
