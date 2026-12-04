"""Stage B: PostgreSQL pgvector >= 0.8.0 iterative HNSW + FULL OUTER JOIN RRF (k=60)."""

from __future__ import annotations

import time
from typing import Any

from psycopg_pool import AsyncConnectionPool

from job_radar.db.repository import format_vector
from job_radar.search.filters import SearchFilters, build_stage_a_where

RRF_K = 60


def build_rrf_sql(stage_a_where: str) -> str:
    """Construct the Stage B Hybrid RRF SQL query embedding Stage A predicates in both CTEs."""
    return f"""
    WITH params AS (
        SELECT
            NULLIF(trim(%(raw_query)s), '') AS raw_query,
            websearch_to_tsquery('english', coalesce(%(raw_query)s, '')) AS q_ts,
            %(q_vec)s::vector(512) AS q_vec
    ),
    vector_relaxed AS MATERIALIZED (
        SELECT j.id, (j.embedding <=> p.q_vec) AS dist
        FROM radar.jobs j, params p
        WHERE p.q_vec IS NOT NULL
          AND j.embedding IS NOT NULL
          AND {stage_a_where}
        ORDER BY j.embedding <=> p.q_vec
        LIMIT 60
    ),
    vector_hits AS (
        SELECT id, ROW_NUMBER() OVER (ORDER BY dist + 0, id) AS rnk
        FROM vector_relaxed
    ),
    fts_hits AS (
        SELECT
            j.id,
            ROW_NUMBER() OVER (ORDER BY ts_rank_cd(j.search_tsv, p.q_ts) DESC, j.id) AS rnk
        FROM radar.jobs j, params p
        WHERE p.raw_query IS NOT NULL
          AND numnode(p.q_ts) > 0
          AND {stage_a_where}
          AND j.search_tsv @@ p.q_ts
        ORDER BY ts_rank_cd(j.search_tsv, p.q_ts) DESC, j.id
        LIMIT 60
    ),
    fused AS (
        SELECT
            COALESCE(v.id, t.id) AS id,
            COALESCE(1.0 / ({RRF_K} + v.rnk), 0.0)
                + COALESCE(1.0 / ({RRF_K} + t.rnk), 0.0) AS rrf_score,
            v.rnk AS vector_rank,
            t.rnk AS fts_rank
        FROM vector_hits v
        FULL OUTER JOIN fts_hits t ON v.id = t.id
    )
    SELECT
        j.id AS job_id,
        j.title,
        j.company_name,
        j.url,
        j.workplace_type,
        j.locations_normalized,
        j.industry_tags,
        j.salary_min_usd,
        j.salary_max_usd,
        j.min_yoe,
        f.rrf_score::double precision AS rrf_score,
        f.vector_rank,
        f.fts_rank,
        COUNT(*) OVER () AS total_candidates
    FROM fused f
    JOIN radar.jobs j ON j.id = f.id
    ORDER BY f.rrf_score DESC, j.id
    LIMIT %(limit)s
    """


async def execute_hybrid_search(
    pool: AsyncConnectionPool[Any],
    *,
    query: str,
    query_embedding: list[float] | None,
    filters: SearchFilters | None = None,
    limit: int = 20,
    max_scan_tuples: int = 20000,
    scan_mem_multiplier: int = 2,
) -> tuple[list[dict[str, Any]], int, float]:
    """Execute Stage A + Stage B RRF search inside a single iterative-scan transaction.

    Returns (rows, total_candidates, latency_ms).
    """
    where_sql, filter_params = build_stage_a_where(filters, table_alias="j")
    sql = build_rrf_sql(where_sql)

    params: dict[str, Any] = {
        **filter_params,
        "raw_query": query,
        "q_vec": format_vector(query_embedding),
        "limit": limit,
    }

    t0 = time.perf_counter()
    async with pool.connection() as conn, conn.cursor() as cur:
        # Enable pgvector >= 0.8.0 iterative HNSW scan strictly for this transaction
        await cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        await cur.execute(f"SET LOCAL hnsw.max_scan_tuples = {int(max_scan_tuples)}")
        await cur.execute(f"SET LOCAL hnsw.scan_mem_multiplier = {int(scan_mem_multiplier)}")
        await cur.execute(sql, params)
        rows = [dict(r) for r in await cur.fetchall()]
        await conn.commit()

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    total_candidates = int(rows[0]["total_candidates"]) if rows else 0
    for row in rows:
        row.pop("total_candidates", None)

    return rows, total_candidates, latency_ms
