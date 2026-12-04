"""Tests for Stage A 0% dealbreaker leak, Stage B RRF SQL, Bearer auth, and Postgres integration."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from job_radar.api.auth import require_service_key
from job_radar.config import Settings
from job_radar.search.filters import SearchFilters, build_stage_a_where
from job_radar.search.rrf import build_rrf_sql


def test_stage_a_compiles_all_dealbreakers_with_zero_leak_predicates() -> None:
    excluded_id = uuid4()
    filters = SearchFilters(
        workplace_types=["remote", "hybrid"],
        country_codes=["us", "in"],
        locations=["bengaluru_in"],
        min_salary_usd=160000,
        include_undisclosed_salary=False,
        max_yoe=6,
        management_required=False,
        excluded_industries=["crypto", "fintech"],
        excluded_companies=["coinbase"],
        exclude_job_ids=[excluded_id],
    )
    where_sql, params = build_stage_a_where(filters)

    assert "j.is_active = true" in where_sql
    assert "j.workplace_type = ANY(%(workplace_types)s::text[])" in where_sql
    assert "j.salary_max_usd >= %(min_salary_usd)s" in where_sql
    assert "IS NULL" not in where_sql.split("salary_max_usd")[1].split("AND")[0]
    assert "NOT (j.industry_tags && %(excluded_industries)s::text[])" in where_sql
    assert "j.company_name_norm != ALL(%(excluded_companies)s::text[])" in where_sql
    assert "j.id != ALL(%(exclude_job_ids)s::uuid[])" in where_sql
    assert "(j.management_required IS NOT TRUE)" in where_sql
    assert params["country_codes"] == ["US", "IN"]
    assert params["excluded_industries"] == ["crypto", "fintech"]
    assert params["exclude_job_ids"] == [excluded_id]


def test_stage_b_rrf_sql_contains_full_outer_join_and_stopword_guard() -> None:
    where_sql, _ = build_stage_a_where(SearchFilters(workplace_types=["remote"]))
    sql = build_rrf_sql(where_sql)

    assert "FULL OUTER JOIN fts_hits" in sql
    assert "numnode(p.q_ts) > 0" in sql
    assert "1.0 / (60 + v.rnk)" in sql
    assert "1.0 / (60 + t.rnk)" in sql
    # Stage A predicates must be enforced in BOTH vector and FTS branches
    assert sql.count("j.workplace_type = ANY(%(workplace_types)s::text[])") == 2


@pytest.mark.asyncio
async def test_bearer_auth_rejects_missing_or_wrong_token() -> None:
    settings = Settings(service_api_key="super-secret-key")

    with pytest.raises(HTTPException) as exc_missing:
        await require_service_key(credentials=None, settings=settings)
    assert exc_missing.value.status_code == 401

    with pytest.raises(HTTPException) as exc_wrong:
        await require_service_key(
            credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong-key"),
            settings=settings,
        )
    assert exc_wrong.value.status_code == 401

    # Valid token passes silently
    await require_service_key(
        credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="super-secret-key"),
        settings=settings,
    )


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="Set TEST_DATABASE_URL (PostgreSQL 17 + pgvector >= 0.8.0) to run DB integration tests",
)
async def test_postgres_stage_a_zero_leak_and_stage_b_rrf_degradation() -> None:
    from job_radar.db.migrations import apply_migrations
    from job_radar.db.pool import close_pool, init_pool
    from job_radar.db.repository import RadarRepository
    from job_radar.search.rrf import execute_hybrid_search

    pool = await init_pool(os.environ["TEST_DATABASE_URL"])
    try:
        await apply_migrations(pool)
        repo = RadarRepository(pool)

        # Insert 1 test company + 3 jobs (1 crypto excluded, 1 low-salary excluded, 1 qualifying)
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO radar.companies (
                    slug, name, company_norm, ats_provider, board_slug, industry_tags
                )
                VALUES ('test-co', 'TestCo', 'testco', 'greenhouse', 'test-co', ARRAY['ai'])
                ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
                """
            )
            row = await cur.fetchone()
            assert row is not None
            company_id = row["id"]
            await cur.execute("DELETE FROM radar.jobs WHERE company_id = %s", (company_id,))
            await conn.commit()

        vec_match = [0.05] * 512
        base = {
            "company_id": company_id,
            "url": "https://example.com/j",
            "company_name": "TestCo",
            "company_name_norm": "testco",
            "content_hash": "h",
            "workplace_type": "remote",
            "country_code": "US",
            "locations_normalized": ["remote_us"],
            "min_yoe": 3,
            "max_yoe": 6,
            "salary_min": 180000,
            "salary_max": 220000,
            "currency": "USD",
            "salary_min_usd": 180000,
            "salary_max_usd": 220000,
            "management_required": False,
            "hard_requirements": ["PostgreSQL"],
            "embedding": vec_match,
            "enriched_at": None,
        }

        good_id, _ = await repo.upsert_job(
            {
                **base,
                "external_id": "good-1",
                "title": "Distributed Systems Engineer",
                "description_plain": "Rare keyword: zyxwvut999 high-throughput Postgres indexing.",
                "industry_tags": ["ai", "infrastructure"],
            }
        )
        await repo.upsert_job(
            {
                **base,
                "external_id": "bad-crypto",
                "title": "Distributed Systems Engineer",
                "description_plain": "Crypto exchange backend.",
                "industry_tags": ["crypto"],
            }
        )
        await repo.upsert_job(
            {
                **base,
                "external_id": "bad-low-sal",
                "title": "Distributed Systems Engineer",
                "description_plain": "Low salary role.",
                "industry_tags": ["ai"],
                "salary_min_usd": 90000,
                "salary_max_usd": 110000,
            }
        )

        # 1. Stage A 0% dealbreaker leak
        filters = SearchFilters(
            workplace_types=["remote"],
            min_salary_usd=160000,
            excluded_industries=["crypto"],
        )
        rows, _, _ = await execute_hybrid_search(
            pool,
            query="distributed systems",
            query_embedding=vec_match,
            filters=filters,
            limit=20,
        )
        returned_ids = [r["job_id"] for r in rows]
        assert returned_ids == [good_id]

        # 2. Stopword-only query gracefully degrades to vector + filter hits (no 0-row crash)
        stop_rows, _, _ = await execute_hybrid_search(
            pool,
            query="the and of to",
            query_embedding=vec_match,
            filters=filters,
            limit=20,
        )
        assert [r["job_id"] for r in stop_rows] == [good_id]

        # 3. Exact rare-keyword query survives via FULL OUTER JOIN even without query_embedding
        rare_rows, _, _ = await execute_hybrid_search(
            pool,
            query="zyxwvut999",
            query_embedding=None,
            filters=filters,
            limit=20,
        )
        assert [r["job_id"] for r in rare_rows] == [good_id]
        assert rare_rows[0]["fts_rank"] == 1
        assert rare_rows[0]["vector_rank"] is None
    finally:
        await close_pool()
