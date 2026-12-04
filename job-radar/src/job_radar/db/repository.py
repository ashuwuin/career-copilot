"""Repository layer for radar.companies, radar.jobs, and radar.job_ingest_runs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg_pool import AsyncConnectionPool


def format_vector(vec: list[float] | None) -> str | None:
    """Serialize a Python float list into pgvector text literal '[0.1,0.2,...]'."""
    if vec is None:
        return None
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


class RadarRepository:
    """Database operations over the isolated radar.* schema."""

    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self.pool = pool

    async def check_health(self) -> tuple[bool, str | None]:
        """Verify DB connectivity and return installed pgvector version."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            )
            row = await cur.fetchone()
            version = str(row["extversion"]) if row else None
            return True, version

    async def list_enabled_companies(
        self, company_slugs: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Return enabled ATS company boards, optionally filtered by slug list."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            if company_slugs:
                await cur.execute(
                    """
                    SELECT * FROM radar.companies
                    WHERE is_enabled = true AND slug = ANY(%s)
                    ORDER BY slug
                    """,
                    (company_slugs,),
                )
            else:
                await cur.execute(
                    """
                    SELECT * FROM radar.companies
                    WHERE is_enabled = true
                    ORDER BY slug
                    """
                )
            return list(await cur.fetchall())

    async def start_ingest_run(self, company_id: UUID) -> UUID:
        """Create a 'running' audit record in radar.job_ingest_runs."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO radar.job_ingest_runs (company_id, status)
                VALUES (%s, 'running')
                RETURNING id
                """,
                (company_id,),
            )
            row = await cur.fetchone()
            await conn.commit()
            assert row is not None
            return UUID(str(row["id"]))

    async def finish_ingest_run(
        self,
        run_id: UUID,
        company_id: UUID,
        *,
        status: str,
        fetched_count: int = 0,
        new_count: int = 0,
        updated_count: int = 0,
        deactivated_count: int = 0,
        error_message: str | None = None,
    ) -> None:
        """Finalize an ingest run audit row and update last_polled_at on success."""
        now = datetime.now(UTC)
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE radar.job_ingest_runs
                SET finished_at = %s,
                    status = %s,
                    fetched_count = %s,
                    new_count = %s,
                    updated_count = %s,
                    deactivated_count = %s,
                    error_message = %s
                WHERE id = %s
                """,
                (
                    now,
                    status,
                    fetched_count,
                    new_count,
                    updated_count,
                    deactivated_count,
                    error_message,
                    run_id,
                ),
            )
            if status == "success":
                await cur.execute(
                    "UPDATE radar.companies SET last_polled_at = %s WHERE id = %s",
                    (now, company_id),
                )
            await conn.commit()

    async def get_existing_hashes(self, company_id: UUID) -> dict[str, tuple[UUID, str]]:
        """Map external_id -> (job_id, content_hash) for a company."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, external_id, content_hash
                FROM radar.jobs
                WHERE company_id = %s
                """,
                (company_id,),
            )
            rows = await cur.fetchall()
            return {
                str(r["external_id"]): (UUID(str(r["id"])), str(r["content_hash"]))
                for r in rows
            }

    async def touch_unchanged_jobs(self, job_ids: list[UUID]) -> None:
        """Refresh last_seen_at and reset consecutive_misses for hash-identical jobs."""
        if not job_ids:
            return
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE radar.jobs
                SET last_seen_at = now(),
                    consecutive_misses = 0,
                    is_active = true
                WHERE id = ANY(%s)
                """,
                (job_ids,),
            )
            await conn.commit()

    async def upsert_job(self, record: dict[str, Any]) -> tuple[UUID, bool]:
        """Insert or update a normalized/enriched job. Returns (job_id, is_new)."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO radar.jobs (
                    company_id, external_id, url, title, company_name, company_name_norm,
                    description_plain, content_hash, workplace_type, country_code,
                    locations_normalized, industry_tags, min_yoe, max_yoe,
                    salary_min, salary_max, currency, salary_min_usd, salary_max_usd,
                    management_required, hard_requirements, embedding,
                    is_active, consecutive_misses, last_seen_at, enriched_at
                )
                VALUES (
                    %(company_id)s, %(external_id)s, %(url)s, %(title)s,
                    %(company_name)s, %(company_name_norm)s, %(description_plain)s,
                    %(content_hash)s, %(workplace_type)s, %(country_code)s,
                    %(locations_normalized)s, %(industry_tags)s, %(min_yoe)s, %(max_yoe)s,
                    %(salary_min)s, %(salary_max)s, %(currency)s,
                    %(salary_min_usd)s, %(salary_max_usd)s, %(management_required)s,
                    %(hard_requirements)s, %(embedding)s::vector,
                    true, 0, now(), %(enriched_at)s
                )
                ON CONFLICT (company_id, external_id) DO UPDATE SET
                    url = EXCLUDED.url,
                    title = EXCLUDED.title,
                    company_name = EXCLUDED.company_name,
                    company_name_norm = EXCLUDED.company_name_norm,
                    description_plain = EXCLUDED.description_plain,
                    content_hash = EXCLUDED.content_hash,
                    workplace_type = EXCLUDED.workplace_type,
                    country_code = EXCLUDED.country_code,
                    locations_normalized = EXCLUDED.locations_normalized,
                    industry_tags = EXCLUDED.industry_tags,
                    min_yoe = EXCLUDED.min_yoe,
                    max_yoe = EXCLUDED.max_yoe,
                    salary_min = EXCLUDED.salary_min,
                    salary_max = EXCLUDED.salary_max,
                    currency = EXCLUDED.currency,
                    salary_min_usd = EXCLUDED.salary_min_usd,
                    salary_max_usd = EXCLUDED.salary_max_usd,
                    management_required = EXCLUDED.management_required,
                    hard_requirements = EXCLUDED.hard_requirements,
                    embedding = COALESCE(EXCLUDED.embedding, radar.jobs.embedding),
                    is_active = true,
                    consecutive_misses = 0,
                    last_seen_at = now(),
                    enriched_at = COALESCE(EXCLUDED.enriched_at, radar.jobs.enriched_at)
                RETURNING id, (xmax = 0) AS inserted
                """,
                {
                    **record,
                    "embedding": format_vector(record.get("embedding")),
                },
            )
            row = await cur.fetchone()
            await conn.commit()
            assert row is not None
            return UUID(str(row["id"])), bool(row["inserted"])

    async def apply_safe_soft_deletes(
        self, company_id: UUID, seen_external_ids: list[str]
    ) -> int:
        """Increment consecutive_misses for active unseen jobs and deactivate at >= 2.

        MUST only be invoked when the ATS poll completed with status='success'.
        """
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                WITH bumped AS (
                    UPDATE radar.jobs
                    SET consecutive_misses = consecutive_misses + 1,
                        is_active = CASE
                            WHEN consecutive_misses + 1 >= 2 THEN false
                            ELSE true
                        END
                    WHERE company_id = %s
                      AND is_active = true
                      AND NOT (external_id = ANY(%s))
                    RETURNING is_active
                )
                SELECT count(*) AS deactivated
                FROM bumped
                WHERE is_active = false
                """,
                (company_id, seen_external_ids),
            )
            row = await cur.fetchone()
            await conn.commit()
            return int(row["deactivated"]) if row else 0

    async def get_job_by_id(self, job_id: UUID) -> dict[str, Any] | None:
        """Fetch full normalized job record by UUID."""
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id AS job_id, company_name, title, url, workplace_type,
                       country_code, locations_normalized, industry_tags,
                       min_yoe, max_yoe, salary_min_usd, salary_max_usd,
                       hard_requirements, description_plain, is_active, last_seen_at
                FROM radar.jobs
                WHERE id = %s
                """,
                (job_id,),
            )
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_jobs_by_ids(self, job_ids: list[UUID]) -> list[dict[str, Any]]:
        """Fetch up to 15 normalized job records for Stage C explanation."""
        if not job_ids:
            return []
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id AS job_id, company_name, title, url, workplace_type,
                       country_code, locations_normalized, industry_tags,
                       min_yoe, max_yoe, salary_min_usd, salary_max_usd,
                       hard_requirements, description_plain, is_active, last_seen_at
                FROM radar.jobs
                WHERE id = ANY(%s)
                """,
                (job_ids,),
            )
            return [dict(r) for r in await cur.fetchall()]
