"""EXPLAIN ANALYZE benchmark: hnsw.iterative_scan=off vs relaxed_order under selective filters.

Usage:
    DATABASE_URL=postgresql://radar:radar@localhost:5432/job_radar \
        uv run python benchmarks/hnsw_filter_check.py --runs 15
"""

from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import time
from typing import Any

from job_radar.config import get_settings
from job_radar.db.pool import close_pool, get_pool, init_pool
from job_radar.db.repository import format_vector

BENCHMARK_SQL = """
SELECT id, title, company_name, salary_max_usd, (embedding <=> %(q_vec)s::vector(512)) AS dist
FROM radar.jobs
WHERE is_active = true
  AND workplace_type = 'remote'
  AND salary_max_usd >= 150000
  AND embedding IS NOT NULL
ORDER BY embedding <=> %(q_vec)s::vector(512)
LIMIT 20
"""


def _unit_vector(dim: int = 512) -> list[float]:
    val = 1.0 / math.sqrt(dim)
    return [val] * dim


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1)
    return ordered[idx]


async def run_mode(
    mode: str,
    q_vec_literal: str,
    runs: int,
) -> dict[str, Any]:
    pool = get_pool()
    latencies_ms: list[float] = []
    row_counts: list[int] = []
    explain_lines: list[str] = []

    async with pool.connection() as conn, conn.cursor() as cur:
        for i in range(runs):
            if mode == "off":
                await cur.execute("SET LOCAL hnsw.iterative_scan = off")
                await cur.execute("SET LOCAL hnsw.ef_search = 40")
            else:
                await cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
                await cur.execute("SET LOCAL hnsw.max_scan_tuples = 20000")
                await cur.execute("SET LOCAL hnsw.scan_mem_multiplier = 2")

            t0 = time.perf_counter()
            await cur.execute(BENCHMARK_SQL, {"q_vec": q_vec_literal})
            rows = await cur.fetchall()
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            row_counts.append(len(rows))

            if i == 0:
                await cur.execute(
                    f"EXPLAIN (ANALYZE, BUFFERS) {BENCHMARK_SQL}",
                    {"q_vec": q_vec_literal},
                )
                plan_rows = await cur.fetchall()
                explain_lines = [str(r["QUERY PLAN"]) for r in plan_rows]

            await conn.commit()

    uses_hnsw = any("jobs_embedding_active_hnsw" in line for line in explain_lines)
    return {
        "mode": mode,
        "runs": runs,
        "avg_rows_returned": round(statistics.mean(row_counts), 2) if row_counts else 0,
        "min_rows_returned": min(row_counts) if row_counts else 0,
        "p50_ms": round(_percentile(latencies_ms, 50), 2),
        "p95_ms": round(_percentile(latencies_ms, 95), 2),
        "uses_hnsw_index": uses_hnsw,
        "explain_plan": "\n".join(explain_lines),
    }


async def main(runs: int) -> None:
    settings = get_settings()
    await init_pool(settings.database_url)
    try:
        pool = get_pool()
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    count(*) FILTER (
                        WHERE is_active = true AND embedding IS NOT NULL
                    ) AS total_active,
                    count(*) FILTER (
                        WHERE is_active = true
                          AND embedding IS NOT NULL
                          AND workplace_type = 'remote'
                          AND salary_max_usd >= 150000
                    ) AS matching_selective
                FROM radar.jobs
                """
            )
            stats = await cur.fetchone()
            assert stats is not None
            total = int(stats["total_active"])
            selective = int(stats["matching_selective"])
            pct = (selective / total * 100.0) if total else 0.0
            print(
                f"Dataset: {total} active embedded jobs | "
                f"selective filter matches: {selective} ({pct:.1f}%)"
            )

        q_vec_literal = format_vector(_unit_vector(settings.openai_embedding_dimensions))
        assert q_vec_literal is not None

        naive = await run_mode("off", q_vec_literal, runs)
        iterative = await run_mode("relaxed_order", q_vec_literal, runs)

        for res in (naive, iterative):
            print("\n" + "=" * 72)
            print(
                f"Mode: hnsw.iterative_scan={res['mode']} | "
                f"rows={res['avg_rows_returned']}/20 (min {res['min_rows_returned']}) | "
                f"p50={res['p50_ms']}ms | p95={res['p95_ms']}ms | "
                f"HNSW index used={res['uses_hnsw_index']}"
            )
            print("-" * 72)
            print(res["explain_plan"])
    finally:
        await close_pool()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Benchmark pgvector HNSW iterative_scan vs naive ef_search."
    )
    parser.add_argument("--runs", type=int, default=15, help="Number of timed queries per mode")
    args = parser.parse_args()
    asyncio.run(main(args.runs))
