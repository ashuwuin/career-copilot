"""Short-term conversational state & Telegram update deduplication (Upstash Redis or memory).

Strictly bounded to ~5-10 Redis commands per user message:
- tg:dedup:{update_id} (TTL 24h)
- ctx:{user_id}:state (TTL 2h)
- ctx:{user_id}:msg:{telegram_message_id} (TTL 2h)
- ctx:{user_id}:turns (TTL 2h, capped at last 6 turns)
"""

from __future__ import annotations

import json
import time
from typing import Any, Literal
from uuid import UUID

ContextState = Literal["IDLE", "AWAITING_RESUME_CONFIRM", "CLARIFY"]


class ShortTermContextStore:
    """Async context store backed by Redis when configured, or in-memory TTL dict for CI."""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        dedup_ttl_seconds: int = 86400,
        ctx_ttl_seconds: int = 7200,
        max_turns: int = 6,
    ) -> None:
        self._redis = redis_client
        self._dedup_ttl = dedup_ttl_seconds
        self._ctx_ttl = ctx_ttl_seconds
        self._max_turns = max_turns
        self._mem: dict[str, tuple[float, Any]] = {}

    def _mem_get(self, key: str) -> Any | None:
        entry = self._mem.get(key)
        if entry is None:
            return None
        expires_at, val = entry
        if time.monotonic() >= expires_at:
            self._mem.pop(key, None)
            return None
        return val

    def _mem_set(self, key: str, val: Any, ttl: int) -> None:
        self._mem[key] = (time.monotonic() + ttl, val)

    async def ping(self) -> bool:
        if self._redis is None:
            return True
        return bool(await self._redis.ping())

    async def claim_telegram_update(self, update_id: int) -> bool:
        """Return True if this update_id is new; False if duplicate retry."""
        key = f"tg:dedup:{update_id}"
        if self._redis is not None:
            created = await self._redis.set(key, "1", ex=self._dedup_ttl, nx=True)
            return bool(created)
        if self._mem_get(key) is not None:
            return False
        self._mem_set(key, "1", self._dedup_ttl)
        return True

    async def get_state(self, user_id: UUID) -> ContextState:
        key = f"ctx:{user_id}:state"
        raw = await self._redis.get(key) if self._redis is not None else self._mem_get(key)
        if raw == "AWAITING_RESUME_CONFIRM":
            return "AWAITING_RESUME_CONFIRM"
        if raw == "CLARIFY":
            return "CLARIFY"
        return "IDLE"

    async def set_state(self, user_id: UUID, state: ContextState) -> None:
        key = f"ctx:{user_id}:state"
        if self._redis is not None:
            await self._redis.set(key, state, ex=self._ctx_ttl)
        else:
            self._mem_set(key, state, self._ctx_ttl)

    async def bind_message_jobs(
        self, user_id: UUID, telegram_message_id: int, job_ids: list[UUID]
    ) -> None:
        key = f"ctx:{user_id}:msg:{telegram_message_id}"
        payload = json.dumps([str(j) for j in job_ids])
        if self._redis is not None:
            await self._redis.set(key, payload, ex=self._ctx_ttl)
        else:
            self._mem_set(key, payload, self._ctx_ttl)

    async def get_message_jobs(
        self, user_id: UUID, telegram_message_id: int
    ) -> list[UUID] | None:
        key = f"ctx:{user_id}:msg:{telegram_message_id}"
        raw = await self._redis.get(key) if self._redis is not None else self._mem_get(key)
        if not raw:
            return None
        return [UUID(s) for s in json.loads(raw)]

    async def append_turn(self, user_id: UUID, role: str, text: str) -> None:
        key = f"ctx:{user_id}:turns"
        turn = json.dumps({"role": role, "text": text[:1000]})
        if self._redis is not None:
            pipe = self._redis.pipeline()
            pipe.rpush(key, turn)
            pipe.ltrim(key, -self._max_turns, -1)
            pipe.expire(key, self._ctx_ttl)
            await pipe.execute()
        else:
            turns: list[str] = list(self._mem_get(key) or [])
            turns.append(turn)
            self._mem_set(key, turns[-self._max_turns :], self._ctx_ttl)

    async def get_turns(self, user_id: UUID) -> list[dict[str, str]]:
        key = f"ctx:{user_id}:turns"
        if self._redis is not None:
            raw_list = await self._redis.lrange(key, 0, -1)
        else:
            raw_list = list(self._mem_get(key) or [])
        return [json.loads(item) for item in raw_list]
