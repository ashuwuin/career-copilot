"""Async psycopg v3 connection pool lifecycle helpers."""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

_pool: AsyncConnectionPool[Any] | None = None


async def init_pool(
    database_url: str, min_size: int = 1, max_size: int = 10
) -> AsyncConnectionPool[Any]:
    """Initialize and open the module-level AsyncConnectionPool."""
    global _pool
    if _pool is not None:
        return _pool
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo=database_url,
        min_size=min_size,
        max_size=max_size,
        open=False,
        kwargs={"row_factory": dict_row},
    )
    await pool.open(wait=True)
    _pool = pool
    return pool


def get_pool() -> AsyncConnectionPool[Any]:
    """Return the active AsyncConnectionPool or raise if uninitialized."""
    if _pool is None:
        raise RuntimeError("Database pool is not initialized. Call init_pool() first.")
    return _pool


async def close_pool() -> None:
    """Close and clear the module-level AsyncConnectionPool."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
