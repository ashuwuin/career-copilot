"""FastAPI application for job-radar (/healthz and Bearer-protected /v1/* routes)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from openai import AsyncOpenAI

from job_radar.api.auth import require_service_key
from job_radar.api.schemas import (
    ExplainRequest,
    ExplainResponse,
    HealthResponse,
    IngestRunRequest,
    IngestRunResponse,
    JobDetailResponse,
    SearchRequest,
    SearchResponse,
    SearchResultItem,
)
from job_radar.config import Settings, get_settings
from job_radar.db.migrations import apply_migrations
from job_radar.db.pool import close_pool, get_pool, init_pool
from job_radar.db.repository import RadarRepository
from job_radar.enrichment.worker import EnrichmentWorker
from job_radar.ingestors.pipeline import build_adapters, run_ingest
from job_radar.search.explainer import StageCExplainer
from job_radar.search.rrf import execute_hybrid_search

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize async psycopg pool and ensure radar.* migrations exist on startup."""
    settings = get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    pool = await init_pool(settings.database_url)
    try:
        await apply_migrations(pool)
    except Exception as exc:
        logger.warning("Startup migration check skipped or failed: %s", exc)
    app.state.openai_client = (
        AsyncOpenAI(api_key=settings.openai_api_key) if settings.openai_api_key else None
    )
    try:
        yield
    finally:
        if app.state.openai_client is not None:
            await app.state.openai_client.close()
        await close_pool()


def create_app() -> FastAPI:
    app = FastAPI(
        title="job-radar",
        version="0.1.0",
        description="Hybrid Opportunity Search Engine (PostgreSQL 17 + pgvector >= 0.8.0)",
        lifespan=lifespan,
    )

    @app.get("/healthz", response_model=HealthResponse, tags=["ops"])
    async def healthz() -> HealthResponse:
        try:
            repo = RadarRepository(get_pool())
            ok, pgvector_version = await repo.check_health()
            return HealthResponse(
                status="ok" if ok else "degraded",
                db="ok" if ok else "error",
                pgvector_version=pgvector_version,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Database health check failed: {exc}",
            ) from exc

    @app.post(
        "/v1/search",
        response_model=SearchResponse,
        dependencies=[Depends(require_service_key)],
        tags=["search"],
    )
    async def search_jobs(
        body: SearchRequest,
        settings: Settings = Depends(get_settings),
    ) -> SearchResponse:
        pool = get_pool()
        query_embedding: list[float] | None = None
        if body.query.strip() and app.state.openai_client is not None:
            worker = EnrichmentWorker(
                app.state.openai_client,
                chat_model=settings.openai_chat_model,
                embedding_model=settings.openai_embedding_model,
                embedding_dimensions=settings.openai_embedding_dimensions,
            )
            query_embedding = await worker.embed_text(body.query.strip())

        rows, total_candidates, latency_ms = await execute_hybrid_search(
            pool,
            query=body.query,
            query_embedding=query_embedding,
            filters=body.filters,
            limit=body.limit,
            max_scan_tuples=settings.hnsw_max_scan_tuples,
            scan_mem_multiplier=settings.hnsw_scan_mem_multiplier,
        )

        explanations_by_id = {}
        if body.include_rerank and rows and app.state.openai_client is not None:
            repo = RadarRepository(pool)
            full_jobs = await repo.get_jobs_by_ids([r["job_id"] for r in rows[:15]])
            explainer = StageCExplainer(
                app.state.openai_client, model=settings.openai_chat_model
            )
            explanations = await explainer.explain_jobs(
                full_jobs,
                candidate_profile=body.candidate_context or {},
            )
            explanations_by_id = {e.job_id: e for e in explanations}

        items = [
            SearchResultItem(
                **row,
                explanation=explanations_by_id.get(row["job_id"]),
            )
            for row in rows
        ]
        return SearchResponse(
            results=items,
            total_candidates=total_candidates,
            latency_ms=latency_ms,
        )

    @app.get(
        "/v1/jobs/{job_id}",
        response_model=JobDetailResponse,
        dependencies=[Depends(require_service_key)],
        tags=["jobs"],
    )
    async def get_job(job_id: UUID) -> JobDetailResponse:
        repo = RadarRepository(get_pool())
        job = await repo.get_job_by_id(job_id)
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Job {job_id} not found",
            )
        return JobDetailResponse.model_validate(job)

    @app.post(
        "/v1/explain",
        response_model=ExplainResponse,
        dependencies=[Depends(require_service_key)],
        tags=["search"],
    )
    async def explain_jobs(
        body: ExplainRequest,
        settings: Settings = Depends(get_settings),
    ) -> ExplainResponse:
        if app.state.openai_client is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OPENAI_API_KEY is not configured for Stage C explanation",
            )
        repo = RadarRepository(get_pool())
        jobs = await repo.get_jobs_by_ids(body.job_ids)
        explainer = StageCExplainer(app.state.openai_client, model=settings.openai_chat_model)
        explanations = await explainer.explain_jobs(
            jobs,
            candidate_profile=body.candidate_profile,
            preference_summary=body.preference_summary,
        )
        return ExplainResponse(explanations=explanations)

    @app.post(
        "/v1/ingest/run",
        response_model=IngestRunResponse,
        dependencies=[Depends(require_service_key)],
        tags=["ingest"],
    )
    async def trigger_ingest(
        body: IngestRunRequest,
        settings: Settings = Depends(get_settings),
    ) -> IngestRunResponse:
        repo = RadarRepository(get_pool())
        enricher = (
            EnrichmentWorker(
                app.state.openai_client,
                chat_model=settings.openai_chat_model,
                embedding_model=settings.openai_embedding_model,
                embedding_dimensions=settings.openai_embedding_dimensions,
                concurrency=settings.enrichment_concurrency,
            )
            if (body.enrich and app.state.openai_client is not None)
            else None
        )
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
            adapters = build_adapters(client, lever_rps=settings.lever_rate_limit_rps)
            summary = await run_ingest(
                repo,
                adapters,
                enricher,
                company_slugs=body.company_slugs,
                enrich=body.enrich,
            )
        return IngestRunResponse(
            run_id=summary.run_id,
            companies_polled=summary.companies_polled,
            fetched=summary.fetched,
            inserted=summary.inserted,
            updated=summary.updated,
            deactivated=summary.deactivated,
            errors=summary.errors,
        )

    return app


app = create_app()
