"""Load seed ATS company boards from seeds/boards.json into radar.companies."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from job_radar.config import get_settings
from job_radar.db.migrations import apply_migrations
from job_radar.db.pool import close_pool, get_pool, init_pool

SEEDS_FILE = Path(__file__).parent / "boards.json"


async def seed_companies(seeds_path: Path = SEEDS_FILE) -> int:
    """Upsert all boards from boards.json into radar.companies."""
    settings = get_settings()
    await init_pool(settings.database_url)
    try:
        pool = get_pool()
        await apply_migrations(pool)
        raw_text = await asyncio.to_thread(seeds_path.read_text, encoding="utf-8")
        boards = json.loads(raw_text)
        async with pool.connection() as conn, conn.cursor() as cur:
            for board in boards:
                await cur.execute(
                    """
                    INSERT INTO radar.companies (
                        slug, name, company_norm, ats_provider, board_slug,
                        industry_tags, poll_interval_mins
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (slug) DO UPDATE SET
                        name = EXCLUDED.name,
                        company_norm = EXCLUDED.company_norm,
                        ats_provider = EXCLUDED.ats_provider,
                        board_slug = EXCLUDED.board_slug,
                        industry_tags = EXCLUDED.industry_tags,
                        poll_interval_mins = EXCLUDED.poll_interval_mins
                    """,
                    (
                        board["slug"],
                        board["name"],
                        board["company_norm"],
                        board["ats_provider"],
                        board["board_slug"],
                        board.get("industry_tags", []),
                        board.get("poll_interval_mins", 60),
                    ),
                )
            await conn.commit()
        return len(boards)
    finally:
        await close_pool()


if __name__ == "__main__":
    count = asyncio.run(seed_companies())
    print(f"Seeded {count} ATS company boards into radar.companies.")
