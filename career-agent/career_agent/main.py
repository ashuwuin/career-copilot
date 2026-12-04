"""FastAPI entrypoint for career-agent (/healthz, /telegram/webhook, /v1/*, /internal/*)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI
from openai import AsyncOpenAI

from career_agent.agent.qa_loop import BoundedQALoop
from career_agent.agent.tools import ServerEnforcedToolExecutor
from career_agent.api.auth import verify_telegram_secret
from career_agent.api.internal_routes import router as internal_router
from career_agent.api.v1_routes import router as v1_router
from career_agent.config import Settings, get_settings
from career_agent.db.repository import AgentRepository, InMemoryAgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.memory.redis_ctx import ShortTermContextStore
from career_agent.ports.fixture_radar import FixtureSearchBackend
from career_agent.ports.http_radar import HttpJobRadarClient
from career_agent.ports.search import SearchBackend
from career_agent.router.dispatcher import DeterministicDispatcher

logger = logging.getLogger(__name__)


def _build_search_backend(settings: Settings) -> SearchBackend:
    if settings.search_backend == "http":
        return HttpJobRadarClient(
            base_url=settings.job_radar_url,
            api_key=settings.job_radar_api_key,
        )
    return FixtureSearchBackend()


def create_app(
    *,
    settings: Settings | None = None,
    repo: AgentRepository | None = None,
    search_backend: SearchBackend | None = None,
    ctx_store: ShortTermContextStore | None = None,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO))
        app.state.settings = cfg
        app.state.repo = repo or InMemoryAgentRepository()
        app.state.search_backend = search_backend or _build_search_backend(cfg)
        app.state.ctx_store = ctx_store or ShortTermContextStore(
            dedup_ttl_seconds=cfg.redis_dedup_ttl_seconds,
            ctx_ttl_seconds=cfg.redis_ctx_ttl_seconds,
        )
        app.state.pref_store = PreferenceStore(app.state.repo)
        app.state.openai_client = (
            AsyncOpenAI(api_key=cfg.openai_api_key) if cfg.openai_api_key else None
        )
        app.state.tool_executor = ServerEnforcedToolExecutor(
            app.state.repo, app.state.pref_store, app.state.search_backend
        )
        app.state.qa_loop = BoundedQALoop(
            app.state.tool_executor,
            openai_client=app.state.openai_client,
            model=cfg.openai_chat_model,
            max_steps=4,
        )
        app.state.dispatcher = DeterministicDispatcher(
            app.state.repo,
            app.state.pref_store,
            app.state.ctx_store,
            app.state.qa_loop,
        )
        try:
            yield
        finally:
            if app.state.openai_client is not None:
                await app.state.openai_client.close()
            if isinstance(app.state.search_backend, HttpJobRadarClient):
                await app.state.search_backend.close()

    app = FastAPI(
        title="career-agent",
        version="0.1.0",
        description="Conversational career agent with versioned cross-session memory",
        lifespan=lifespan,
    )
    app.include_router(v1_router)
    app.include_router(internal_router)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, Any]:
        redis_ok = await app.state.ctx_store.ping()
        return {
            "status": "ok" if redis_ok else "degraded",
            "search_backend": cfg.search_backend,
            "storage_backend": cfg.storage_backend,
            "redis": "ok" if redis_ok else "error",
        }

    @app.post(
        "/telegram/webhook",
        dependencies=[Depends(verify_telegram_secret)],
        tags=["telegram"],
    )
    async def telegram_webhook(
        update: dict[str, Any], background_tasks: BackgroundTasks
    ) -> dict[str, Any]:
        """Verify secret, dedup update_id in Redis, enqueue background work, return 200 <1s."""
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            is_new = await app.state.ctx_store.claim_telegram_update(update_id)
            if not is_new:
                return {"ok": True, "deduplicated": True}

        message = update.get("message")
        if isinstance(message, dict) and message.get("text"):
            from_user = message.get("from") or {}
            chat = message.get("chat") or {}
            tg_uid = from_user.get("id")
            tg_cid = chat.get("id")
            if isinstance(tg_uid, int):
                async def _process() -> None:
                    user = await app.state.repo.get_or_create_telegram_user(tg_uid, tg_cid)
                    await app.state.dispatcher.handle_message(
                        user.id,
                        str(message["text"]),
                        source_message_id=str(message.get("message_id", "")),
                    )

                background_tasks.add_task(_process)
        return {"ok": True, "deduplicated": False}

    return app


app = create_app()
