"""Ingestion orchestrator: ATS fetch -> sha256 change gate -> enrichment -> safe soft-delete."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx

from job_radar.db.repository import RadarRepository
from job_radar.enrichment.mapper import map_deterministic_fields
from job_radar.enrichment.worker import EnrichmentWorker
from job_radar.ingestors.base import BaseSourceAdapter, RawJob, compute_content_hash
from job_radar.ingestors.greenhouse import GreenhouseAdapter
from job_radar.ingestors.lever import LeverAdapter

logger = logging.getLogger(__name__)


@dataclass
class IngestSummary:
    """Aggregated result returned by POST /v1/ingest/run."""

    run_id: UUID = field(default_factory=uuid4)
    companies_polled: int = 0
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    deactivated: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)


def build_adapters(
    client: httpx.AsyncClient, lever_rps: float = 8.0
) -> dict[str, BaseSourceAdapter]:
    """Instantiate all supported public ATS adapters."""
    return {
        "greenhouse": GreenhouseAdapter(client),
        "lever": LeverAdapter(client, max_rps=lever_rps),
    }


async def sync_company(
    company: dict[str, Any],
    adapter: BaseSourceAdapter,
    repo: RadarRepository,
    enricher: EnrichmentWorker | None = None,
    *,
    enrich: bool = True,
) -> tuple[int, int, int, int]:
    """Poll one company board with sha256 change gating and safe soft-deletion.

    Returns (fetched, inserted, updated, deactivated).
    """
    company_id = UUID(str(company["id"]))
    run_id = await repo.start_ingest_run(company_id)

    try:
        raw_jobs: list[RawJob] = await adapter.fetch_jobs(str(company["board_slug"]))
    except Exception as exc:
        logger.warning("ATS poll failed for %s: %s", company["slug"], exc)
        # Critical invariant: status='failed' NEVER touches consecutive_misses
        await repo.finish_ingest_run(
            run_id,
            company_id,
            status="failed",
            error_message=str(exc)[:1000],
        )
        raise

    existing_hashes = await repo.get_existing_hashes(company_id)
    unchanged_ids: list[UUID] = []
    changed_records: list[dict[str, Any]] = []
    seen_external_ids: list[str] = []

    for raw in raw_jobs:
        seen_external_ids.append(raw.external_id)
        content_hash = compute_content_hash(raw)
        existing = existing_hashes.get(raw.external_id)
        if existing is not None and existing[1] == content_hash:
            unchanged_ids.append(existing[0])
            continue

        mapped = map_deterministic_fields(
            raw=raw,
            company_id=company_id,
            company_name=str(company["name"]),
            company_name_norm=str(company["company_norm"]),
            company_industry_tags=list(company.get("industry_tags") or []),
            content_hash=content_hash,
        )
        changed_records.append(mapped)

    await repo.touch_unchanged_jobs(unchanged_ids)

    if enrich and enricher is not None and changed_records:
        changed_records = await enricher.enrich_batch(changed_records)

    inserted = 0
    updated = 0
    for rec in changed_records:
        _, was_inserted = await repo.upsert_job(rec)
        if was_inserted:
            inserted += 1
        else:
            updated += 1

    # Safe soft-delete: ONLY executed after a successful HTTP 200 parse
    deactivated = await repo.apply_safe_soft_deletes(company_id, seen_external_ids)

    await repo.finish_ingest_run(
        run_id,
        company_id,
        status="success",
        fetched_count=len(raw_jobs),
        new_count=inserted,
        updated_count=updated,
        deactivated_count=deactivated,
    )
    return len(raw_jobs), inserted, updated, deactivated


async def run_ingest(
    repo: RadarRepository,
    adapters: dict[str, BaseSourceAdapter],
    enricher: EnrichmentWorker | None = None,
    *,
    company_slugs: list[str] | None = None,
    enrich: bool = True,
) -> IngestSummary:
    """Sync all enabled companies (or a requested subset) and return an IngestSummary."""
    summary = IngestSummary()
    companies = await repo.list_enabled_companies(company_slugs)

    for company in companies:
        provider = str(company["ats_provider"])
        adapter = adapters.get(provider)
        if adapter is None:
            summary.errors.append(
                {"company": str(company["slug"]), "error": f"Unknown ATS provider: {provider}"}
            )
            continue

        summary.companies_polled += 1
        try:
            fetched, inserted, updated, deactivated = await sync_company(
                company,
                adapter,
                repo,
                enricher,
                enrich=enrich,
            )
            summary.fetched += fetched
            summary.inserted += inserted
            summary.updated += updated
            summary.deactivated += deactivated
        except Exception as exc:
            summary.errors.append({"company": str(company["slug"]), "error": str(exc)})

    return summary
