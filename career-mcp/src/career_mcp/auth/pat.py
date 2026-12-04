"""Bearer PAT verification with sha256-keyed short TTL cache and ContextVar tenant binding."""

from __future__ import annotations

import hashlib
import time
from contextvars import ContextVar

from career_mcp.ports.agent import AgentPort, AuthenticatedUser

_current_user: ContextVar[AuthenticatedUser | None] = ContextVar("career_mcp_user", default=None)


def get_current_user() -> AuthenticatedUser:
    """Return the verified AuthenticatedUser for the current request or raise."""
    user = _current_user.get()
    if user is None:
        raise PermissionError("Unauthenticated MCP request: missing verified user context")
    return user


def set_current_user(user: AuthenticatedUser | None) -> object:
    """Bind verified user into the per-request ContextVar and return reset token."""
    return _current_user.set(user)


def reset_current_user(token: object) -> None:
    """Reset the ContextVar after the request completes."""
    _current_user.reset(token)  # type: ignore[arg-type]


def extract_bearer_token(auth_header: str | None) -> str | None:
    """Parse 'Authorization: Bearer <token>' header."""
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PatAuthenticator:
    """Verifies Bearer PATs via AgentPort with a short 30-60s in-memory TTL cache."""

    def __init__(self, agent_port: AgentPort, *, ttl_seconds: int = 45) -> None:
        self._agent = agent_port
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[float, AuthenticatedUser]] = {}

    async def authenticate(self, auth_header: str | None) -> AuthenticatedUser | None:
        raw_token = extract_bearer_token(auth_header)
        if not raw_token:
            return None

        key = hash_token(raw_token)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]

        verified = await self._agent.verify_pat(raw_token)
        if verified is None:
            self._cache.pop(key, None)
            return None

        self._cache[key] = (now + self._ttl, verified)
        return verified
