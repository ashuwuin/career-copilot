"""Idempotent SQL migration runner for migrations/*.sql."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


def _load_sql_files(migrations_dir: Path) -> list[tuple[str, str]]:
    return [
        (sql_file.name, sql_file.read_text(encoding="utf-8"))
        for sql_file in sorted(migrations_dir.glob("*.sql"))
    ]


async def apply_migrations(
    pool: AsyncConnectionPool[Any],
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> list[str]:
    """Execute all *.sql files in sorted order inside a transaction."""
    applied: list[str] = []
    sql_files = await asyncio.to_thread(_load_sql_files, migrations_dir)
    async with pool.connection() as conn:
        for name, sql in sql_files:
            await conn.execute(sql)
            applied.append(name)
        await conn.commit()
    return applied
