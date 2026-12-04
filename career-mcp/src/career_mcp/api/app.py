"""FastAPI lifespan, /mcp mount, Bearer PAT auth middleware, and shallow/deep /healthz."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from openai import AsyncOpenAI

from career_mcp.auth.pat import PatAuthenticator, reset_current_user, set_current_user
from career_mcp.config import Settings, get_settings
from career_mcp.mcp.server import build_mcp_server
from career_mcp.ports.agent import AgentPort, FixtureAgentClient, HttpAgentClient
from career_mcp.ports.radar import FixtureRadarClient, HttpRadarClient, RadarPort

logger = logging.getLogger("career_mcp")


def _build_ports(settings: Settings) -> tuple[RadarPort, AgentPort]:
    if settings.mcp_backend == "http":
        return (
            HttpRadarClient(settings.job_radar_url, settings.job_radar_api_key),
            HttpAgentClient(settings.career_agent_url, settings.career_agent_api_key),
        )
    return FixtureRadarClient(), FixtureAgentClient()


def create_app(
    *,
    settings: Settings | None = None,
    radar: RadarPort | None = None,
    agent: AgentPort | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    default_radar, default_agent = _build_ports(cfg)
    radar_port: RadarPort = radar or default_radar
    agent_port: AgentPort = agent or default_agent
    openai_client = AsyncOpenAI(api_key=cfg.openai_api_key) if cfg.openai_api_key else None

    mcp = build_mcp_server(
        radar=radar_port,
        agent=agent_port,
        openai_client=openai_client,
        chat_model=cfg.openai_chat_model,
    )
    authenticator = PatAuthenticator(agent_port, ttl_seconds=cfg.pat_cache_ttl_seconds)
    mcp_asgi = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO))
        app.state.settings = cfg
        app.state.radar = radar_port
        app.state.agent = agent_port
        app.state.mcp = mcp
        async with mcp.session_manager.run():
            try:
                yield
            finally:
                if openai_client is not None:
                    await openai_client.close()
                if isinstance(radar_port, HttpRadarClient):
                    await radar_port.close()
                if isinstance(agent_port, HttpAgentClient):
                    await agent_port.close()

    app = FastAPI(
        title="career-mcp",
        version="0.1.0",
        description="Stateless Streamable-HTTP MCP gateway for job-radar & career-agent",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def pat_auth_and_logging_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = uuid4().hex[:12]
        t0 = time.perf_counter()

        if request.url.path.startswith("/mcp"):
            user = await authenticator.authenticate(request.headers.get("Authorization"))
            if user is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid Bearer PAT"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
            ctx_token = set_current_user(user)
            try:
                response = await call_next(request)
            finally:
                reset_current_user(ctx_token)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            user_hash = hashlib.sha256(str(user.user_id).encode()).hexdigest()[:12]
            logger.info(
                json.dumps(
                    {
                        "request_id": req_id,
                        "user_id_hash": user_hash,
                        "path": request.url.path,
                        "upstream_latency_ms": latency_ms,
                        "status": response.status_code,
                    }
                )
            )
            return response

        return await call_next(request)

    @app.get("/healthz", tags=["ops"])
    async def healthz(deep: bool = Query(default=False)) -> dict[str, Any]:
        """Shallow health check by default (avoids wake-cascading Render Free upstreams)."""
        if not deep:
            return {"status": "ok", "backend": cfg.mcp_backend}
        radar_ok, agent_ok = await asyncio.gather(
            radar_port.healthcheck(),
            agent_port.healthcheck(),
        )
        return {
            "status": "ok" if (radar_ok and agent_ok) else "degraded",
            "backend": cfg.mcp_backend,
            "upstreams": {"job_radar": radar_ok, "career_agent": agent_ok},
        }

    app.mount("/mcp", mcp_asgi)
    return app


app = create_app()
