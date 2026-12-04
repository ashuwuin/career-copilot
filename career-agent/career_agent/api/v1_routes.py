"""Authenticated /v1/* REST endpoints consumed by career-mcp."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from career_agent.api.auth import require_service_key
from career_agent.db.models import MatchFeedbackRecord
from career_agent.db.repository import AgentRepository
from career_agent.memory.preference_store import PreferenceStore

router = APIRouter(prefix="/v1", dependencies=[Depends(require_service_key)], tags=["v1"])


class VerifyPatRequest(BaseModel):
    token: str


class VerifyPatResponse(BaseModel):
    user_id: UUID
    scopes: list[str]


class UpdatePreferencesRequest(BaseModel):
    instruction: str


class SubmitFeedbackRequest(BaseModel):
    job_id: UUID
    sentiment: Literal["up", "down"]
    source: Literal["telegram", "mcp"] = "mcp"
    reason_code: str | None = None
    notes: str | None = None


def _get_repo(request: Request) -> AgentRepository:
    return request.app.state.repo  # type: ignore[no-any-return]


def _get_pref_store(request: Request) -> PreferenceStore:
    return request.app.state.pref_store  # type: ignore[no-any-return]


@router.post("/auth/verify-pat", response_model=VerifyPatResponse)
async def verify_pat(body: VerifyPatRequest, request: Request) -> VerifyPatResponse:
    repo = _get_repo(request)
    identity = await repo.verify_pat(body.token)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Personal Access Token",
        )
    return VerifyPatResponse(user_id=identity.user_id, scopes=identity.scopes)


@router.get("/users/{user_id}/profile")
async def get_user_profile(user_id: UUID, request: Request) -> dict[str, Any]:
    repo = _get_repo(request)
    profile = await repo.get_active_profile(user_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active profile for user {user_id}",
        )
    return {
        "user_id": str(user_id),
        "version": profile.version,
        "structured_json": profile.structured_json,
    }


@router.get("/users/{user_id}/preferences")
async def get_user_preferences(user_id: UUID, request: Request) -> dict[str, Any]:
    repo = _get_repo(request)
    pref_store = _get_pref_store(request)
    facts = await repo.list_preference_facts(user_id)
    summary = pref_store.summarize_active(facts)
    dealbreakers = await pref_store.compile_dealbreakers(user_id)
    return {
        "user_id": str(user_id),
        "active": summary,
        "dealbreakers": dealbreakers.model_dump(exclude_none=True),
    }


@router.post("/users/{user_id}/preferences")
async def update_user_preferences(
    user_id: UUID, body: UpdatePreferencesRequest, request: Request
) -> dict[str, Any]:
    repo = _get_repo(request)
    pref_store = _get_pref_store(request)
    before = pref_store.summarize_active(await repo.list_preference_facts(user_id))
    outcome = await pref_store.apply_instruction(user_id, body.instruction)
    dealbreakers = await pref_store.compile_dealbreakers(user_id)
    return {
        "user_id": str(user_id),
        "before": before,
        "after": outcome.active_summary,
        "added_count": outcome.added_count,
        "superseded_count": outcome.superseded_count,
        "conflicts": outcome.conflicts,
        "dealbreakers": dealbreakers.model_dump(exclude_none=True),
    }


@router.get("/users/{user_id}/matches")
async def get_user_matches(user_id: UUID, request: Request) -> dict[str, Any]:
    repo = _get_repo(request)
    matches = await repo.list_sent_matches(user_id, limit=20)
    feedback = await repo.list_feedback(user_id)
    return {
        "user_id": str(user_id),
        "sent_matches": [m.model_dump(mode="json") for m in matches],
        "match_feedback": [f.model_dump(mode="json") for f in feedback],
    }


@router.post("/users/{user_id}/feedback")
async def submit_user_feedback(
    user_id: UUID, body: SubmitFeedbackRequest, request: Request
) -> dict[str, Any]:
    repo = _get_repo(request)
    rec = await repo.record_feedback(
        MatchFeedbackRecord(
            user_id=user_id,
            job_id=body.job_id,
            source=body.source,
            sentiment=body.sentiment,
            reason_code=body.reason_code,
            notes=body.notes,
        )
    )
    return rec.model_dump(mode="json")
