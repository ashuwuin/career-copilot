"""AgentPort Protocol + HttpAgentClient + FixtureAgentClient (upstream: career-agent)."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, Field

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "fixtures"


class AuthenticatedUser(BaseModel):
    user_id: UUID
    scopes: list[str] = Field(default_factory=lambda: ["read", "write"])


class CandidateProfile(BaseModel):
    user_id: UUID
    version: int = 1
    structured_json: dict[str, Any]


class UserPreferences(BaseModel):
    user_id: UUID
    active: dict[str, Any]
    dealbreakers: dict[str, Any] = Field(default_factory=dict)


class PreferenceUpdateResult(BaseModel):
    user_id: UUID
    before: dict[str, Any]
    after: dict[str, Any]
    added_count: int = 0
    superseded_count: int = 0
    conflicts: list[str] = Field(default_factory=list)
    dealbreakers: dict[str, Any] = Field(default_factory=dict)


class MatchList(BaseModel):
    user_id: UUID
    sent_matches: list[dict[str, Any]] = Field(default_factory=list)
    match_feedback: list[dict[str, Any]] = Field(default_factory=list)


class FeedbackRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    job_id: UUID
    source: Literal["mcp", "telegram"] = "mcp"
    sentiment: Literal["up", "down"]
    reason_code: str | None = None
    notes: str | None = None


class AgentPort(Protocol):
    async def healthcheck(self) -> bool: ...

    async def verify_pat(self, token: str) -> AuthenticatedUser | None: ...

    async def get_profile(self, user_id: UUID) -> CandidateProfile: ...

    async def get_preferences(self, user_id: UUID) -> UserPreferences: ...

    async def update_preferences(
        self, user_id: UUID, instruction: str
    ) -> PreferenceUpdateResult: ...

    async def get_matches(self, user_id: UUID) -> MatchList: ...

    async def submit_feedback(
        self,
        user_id: UUID,
        job_id: UUID,
        sentiment: Literal["up", "down"],
        reason_code: str | None = None,
        notes: str | None = None,
    ) -> FeedbackRecord: ...


class HttpAgentClient:
    """Authenticated HTTP client for career-agent (/v1/*) with 45s timeout & 502/503 retry."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=45.0, write=10.0, pool=5.0)
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self.base_url}{path}"
        for attempt in range(2):
            try:
                resp = await self._client.request(
                    method, url, headers=self._headers, **kwargs
                )
                if resp.status_code in (502, 503) and attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                return resp
            except httpx.ConnectTimeout:
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                raise
        raise RuntimeError(f"Exhausted retries calling {url}")

    async def healthcheck(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/healthz")
            return resp.status_code == 200
        except Exception:
            return False

    async def verify_pat(self, token: str) -> AuthenticatedUser | None:
        resp = await self._request("POST", "/v1/auth/verify-pat", json={"token": token})
        if resp.status_code == 401:
            return None
        resp.raise_for_status()
        return AuthenticatedUser.model_validate(resp.json())

    async def get_profile(self, user_id: UUID) -> CandidateProfile:
        resp = await self._request("GET", f"/v1/users/{user_id}/profile")
        resp.raise_for_status()
        return CandidateProfile.model_validate(resp.json())

    async def get_preferences(self, user_id: UUID) -> UserPreferences:
        resp = await self._request("GET", f"/v1/users/{user_id}/preferences")
        resp.raise_for_status()
        return UserPreferences.model_validate(resp.json())

    async def update_preferences(
        self, user_id: UUID, instruction: str
    ) -> PreferenceUpdateResult:
        resp = await self._request(
            "POST",
            f"/v1/users/{user_id}/preferences",
            json={"instruction": instruction},
        )
        resp.raise_for_status()
        return PreferenceUpdateResult.model_validate(resp.json())

    async def get_matches(self, user_id: UUID) -> MatchList:
        resp = await self._request("GET", f"/v1/users/{user_id}/matches")
        resp.raise_for_status()
        return MatchList.model_validate(resp.json())

    async def submit_feedback(
        self,
        user_id: UUID,
        job_id: UUID,
        sentiment: Literal["up", "down"],
        reason_code: str | None = None,
        notes: str | None = None,
    ) -> FeedbackRecord:
        resp = await self._request(
            "POST",
            f"/v1/users/{user_id}/feedback",
            json={
                "job_id": str(job_id),
                "sentiment": sentiment,
                "source": "mcp",
                "reason_code": reason_code,
                "notes": notes,
            },
        )
        resp.raise_for_status()
        return FeedbackRecord.model_validate(resp.json())


class FixtureAgentClient:
    """Deterministic multi-tenant in-memory AgentPort backed by fixtures/*.json."""

    def __init__(self, fixtures_dir: Path = FIXTURES_DIR) -> None:
        prof_data = json.loads((fixtures_dir / "profile.json").read_text(encoding="utf-8"))
        self._tokens: dict[str, dict[str, Any]] = prof_data["tokens"]
        self._profiles: dict[str, dict[str, Any]] = prof_data["profiles"]
        self._preferences: dict[str, dict[str, Any]] = json.loads(
            (fixtures_dir / "preferences.json").read_text(encoding="utf-8")
        )
        self._matches: dict[str, dict[str, Any]] = json.loads(
            (fixtures_dir / "matches.json").read_text(encoding="utf-8")
        )

    async def healthcheck(self) -> bool:
        return True

    async def verify_pat(self, token: str) -> AuthenticatedUser | None:
        rec = self._tokens.get(token)
        if rec is None:
            return None
        return AuthenticatedUser(user_id=UUID(rec["user_id"]), scopes=list(rec["scopes"]))

    async def get_profile(self, user_id: UUID) -> CandidateProfile:
        rec = self._profiles[str(user_id)]
        return CandidateProfile.model_validate(copy.deepcopy(rec))

    async def get_preferences(self, user_id: UUID) -> UserPreferences:
        rec = self._preferences[str(user_id)]
        return UserPreferences.model_validate(copy.deepcopy(rec))

    async def update_preferences(
        self, user_id: UUID, instruction: str
    ) -> PreferenceUpdateResult:
        rec = self._preferences[str(user_id)]
        before = copy.deepcopy(rec["active"])
        lower = instruction.lower()
        added = 0
        if "bengaluru" in lower:
            locs = rec["active"]["set"].setdefault("allowed_location", [])
            if "bengaluru_in" not in locs:
                locs.append("bengaluru_in")
                locs.sort()
                rec["dealbreakers"]["locations"] = list(locs)
                added += 1
        if "exclude crypto" in lower or "no crypto" in lower:
            excl = rec["active"]["set"].setdefault("excluded_industry", [])
            if "crypto" not in excl:
                excl.append("crypto")
                excl.sort()
                rec["dealbreakers"]["excluded_industries"] = list(excl)
                added += 1
        return PreferenceUpdateResult(
            user_id=user_id,
            before=before,
            after=copy.deepcopy(rec["active"]),
            added_count=added,
            superseded_count=0,
            conflicts=[],
            dealbreakers=copy.deepcopy(rec["dealbreakers"]),
        )

    async def get_matches(self, user_id: UUID) -> MatchList:
        rec = self._matches[str(user_id)]
        return MatchList.model_validate(copy.deepcopy(rec))

    async def submit_feedback(
        self,
        user_id: UUID,
        job_id: UUID,
        sentiment: Literal["up", "down"],
        reason_code: str | None = None,
        notes: str | None = None,
    ) -> FeedbackRecord:
        fb = FeedbackRecord(
            user_id=user_id,
            job_id=job_id,
            source="mcp",
            sentiment=sentiment,
            reason_code=reason_code,
            notes=notes,
        )
        self._matches[str(user_id)]["match_feedback"].append(fb.model_dump(mode="json"))
        return fb
