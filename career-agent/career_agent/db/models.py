"""Typed Pydantic domain models mirroring the agent.* PostgreSQL schema."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class UserRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    telegram_user_id: int | None = None
    telegram_chat_id: int | None = None
    digest_enabled: bool = False
    timezone: str = "UTC"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AuthIdentityRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    provider: Literal["pat", "telegram", "oauth"]
    external_subject: str | None = None
    token_hash: str | None = None
    scopes: list[str] = Field(default_factory=lambda: ["read", "write"])
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CandidateProfileRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    version: int = 1
    raw_resume_text: str
    structured_json: dict[str, Any]
    is_active: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PreferenceFactRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    category: Literal["goal", "dealbreaker", "constraint"]
    cardinality: Literal["scalar", "set"]
    key: str
    item_norm: str
    value_json: dict[str, Any]
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_message_id: str | None = None
    status: Literal["active", "superseded"] = "active"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    superseded_at: datetime | None = None
    superseded_by_fact_id: UUID | None = None


class SentMatchRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    job_id: UUID
    job_snapshot: dict[str, Any]
    telegram_message_id: int | None = None
    rank: int
    match_run_id: UUID = Field(default_factory=uuid4)
    fit_reasons: list[dict[str, Any]] = Field(default_factory=list)
    sent_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class MatchFeedbackRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: UUID
    job_id: UUID
    source: Literal["telegram", "mcp"]
    sentiment: Literal["up", "down"]
    reason_code: str | None = None
    notes: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class EvalRunRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    git_sha: str
    tier: Literal["mock", "live"]
    metrics_json: dict[str, Any]
    krippendorff_alpha: float | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class JobQueueRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    task_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "running", "done", "failed"] = "pending"
    run_after: datetime = Field(default_factory=lambda: datetime.now(UTC))
    locked_at: datetime | None = None
