"""Repository protocol and in-memory implementation for standalone $0 CI & quickstart."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from career_agent.db.models import (
    AuthIdentityRecord,
    CandidateProfileRecord,
    EvalRunRecord,
    JobQueueRecord,
    MatchFeedbackRecord,
    PreferenceFactRecord,
    SentMatchRecord,
    UserRecord,
)


def hash_pat(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a Bearer PAT."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AgentRepository(Protocol):
    """Storage contract implemented by InMemoryAgentRepository (and Postgres backend)."""

    async def get_or_create_telegram_user(
        self, telegram_user_id: int, telegram_chat_id: int | None = None
    ) -> UserRecord: ...

    async def create_user(self, user: UserRecord) -> UserRecord: ...

    async def get_user(self, user_id: UUID) -> UserRecord | None: ...

    async def list_digest_users(self) -> list[UserRecord]: ...

    async def issue_pat(
        self, user_id: UUID, scopes: list[str] | None = None, expires_at: datetime | None = None
    ) -> tuple[str, AuthIdentityRecord]: ...

    async def verify_pat(self, raw_token: str) -> AuthIdentityRecord | None: ...

    async def save_profile(
        self,
        user_id: UUID,
        raw_resume_text: str,
        structured_json: dict[str, Any],
        *,
        activate: bool = True,
    ) -> CandidateProfileRecord: ...

    async def activate_profile(
        self, user_id: UUID, profile_id: UUID
    ) -> CandidateProfileRecord | None: ...

    async def get_active_profile(self, user_id: UUID) -> CandidateProfileRecord | None: ...

    async def list_preference_facts(
        self, user_id: UUID, *, include_superseded: bool = False
    ) -> list[PreferenceFactRecord]: ...

    async def insert_preference_fact(
        self, fact: PreferenceFactRecord
    ) -> PreferenceFactRecord: ...

    async def supersede_preference_fact(
        self, fact_id: UUID, *, superseded_by_fact_id: UUID | None = None
    ) -> None: ...

    async def record_sent_matches(self, matches: list[SentMatchRecord]) -> None: ...

    async def list_sent_matches(self, user_id: UUID, limit: int = 20) -> list[SentMatchRecord]: ...

    async def record_feedback(self, feedback: MatchFeedbackRecord) -> MatchFeedbackRecord: ...

    async def list_feedback(self, user_id: UUID) -> list[MatchFeedbackRecord]: ...

    async def save_eval_run(self, run: EvalRunRecord) -> EvalRunRecord: ...

    async def claim_pending_jobs(self, limit: int = 10) -> list[JobQueueRecord]: ...

    async def mark_job_status(
        self, job_id: UUID, status: Literal["pending", "running", "done", "failed"]
    ) -> None: ...


class InMemoryAgentRepository:
    """Fast, deterministic in-memory store mirroring every agent.* constraint."""

    def __init__(self) -> None:
        self.users: dict[UUID, UserRecord] = {}
        self.identities: dict[str, AuthIdentityRecord] = {}  # token_hash -> record
        self.profiles: dict[UUID, list[CandidateProfileRecord]] = {}
        self.preferences: dict[UUID, list[PreferenceFactRecord]] = {}
        self.sent_matches: dict[UUID, list[SentMatchRecord]] = {}
        self.feedback: dict[UUID, list[MatchFeedbackRecord]] = {}
        self.eval_runs: list[EvalRunRecord] = []
        self.job_queue: dict[UUID, JobQueueRecord] = {}

    async def get_or_create_telegram_user(
        self, telegram_user_id: int, telegram_chat_id: int | None = None
    ) -> UserRecord:
        for user in self.users.values():
            if user.telegram_user_id == telegram_user_id:
                if telegram_chat_id is not None:
                    user.telegram_chat_id = telegram_chat_id
                return user
        user = UserRecord(
            telegram_user_id=telegram_user_id,
            telegram_chat_id=telegram_chat_id,
            digest_enabled=telegram_chat_id is not None,
        )
        self.users[user.id] = user
        return user

    async def create_user(self, user: UserRecord) -> UserRecord:
        if user.digest_enabled and user.telegram_chat_id is None:
            raise ValueError("digest_enabled=true requires telegram_chat_id IS NOT NULL")
        self.users[user.id] = user
        return user

    async def get_user(self, user_id: UUID) -> UserRecord | None:
        return self.users.get(user_id)

    async def list_digest_users(self) -> list[UserRecord]:
        return [
            u
            for u in self.users.values()
            if u.digest_enabled and u.telegram_chat_id is not None
        ]

    async def issue_pat(
        self, user_id: UUID, scopes: list[str] | None = None, expires_at: datetime | None = None
    ) -> tuple[str, AuthIdentityRecord]:
        raw_token = f"ca_pat_{secrets.token_urlsafe(32)}"
        digest = hash_pat(raw_token)
        rec = AuthIdentityRecord(
            user_id=user_id,
            provider="pat",
            token_hash=digest,
            scopes=scopes or ["read", "write"],
            expires_at=expires_at,
        )
        self.identities[digest] = rec
        return raw_token, rec

    async def verify_pat(self, raw_token: str) -> AuthIdentityRecord | None:
        rec = self.identities.get(hash_pat(raw_token))
        if rec is None:
            return None
        if rec.expires_at is not None and rec.expires_at <= datetime.now(UTC):
            return None
        return rec

    async def save_profile(
        self,
        user_id: UUID,
        raw_resume_text: str,
        structured_json: dict[str, Any],
        *,
        activate: bool = True,
    ) -> CandidateProfileRecord:
        history = self.profiles.setdefault(user_id, [])
        next_version = (max(p.version for p in history) + 1) if history else 1
        if activate:
            for existing in history:
                existing.is_active = False
        rec = CandidateProfileRecord(
            user_id=user_id,
            version=next_version,
            raw_resume_text=raw_resume_text,
            structured_json=structured_json,
            is_active=activate,
        )
        history.append(rec)
        return rec

    async def activate_profile(
        self, user_id: UUID, profile_id: UUID
    ) -> CandidateProfileRecord | None:
        history = self.profiles.get(user_id, [])
        target = next((p for p in history if p.id == profile_id), None)
        if target is None:
            return None
        for p in history:
            p.is_active = p.id == profile_id
        return target

    async def get_active_profile(self, user_id: UUID) -> CandidateProfileRecord | None:
        for p in self.profiles.get(user_id, []):
            if p.is_active:
                return p
        return None

    async def list_preference_facts(
        self, user_id: UUID, *, include_superseded: bool = False
    ) -> list[PreferenceFactRecord]:
        facts = self.preferences.get(user_id, [])
        if include_superseded:
            return list(facts)
        return [f for f in facts if f.status == "active"]

    async def insert_preference_fact(self, fact: PreferenceFactRecord) -> PreferenceFactRecord:
        facts = self.preferences.setdefault(fact.user_id, [])
        if fact.status == "active":
            for existing in facts:
                if (
                    existing.status == "active"
                    and existing.category == fact.category
                    and existing.key == fact.key
                    and existing.item_norm == fact.item_norm
                ):
                    raise ValueError(
                        "Duplicate active preference fact: "
                        f"{fact.category}/{fact.key}/{fact.item_norm}"
                    )
        facts.append(fact)
        return fact

    async def supersede_preference_fact(
        self, fact_id: UUID, *, superseded_by_fact_id: UUID | None = None
    ) -> None:
        now = datetime.now(UTC)
        for facts in self.preferences.values():
            for f in facts:
                if f.id == fact_id:
                    f.status = "superseded"
                    f.superseded_at = now
                    f.superseded_by_fact_id = superseded_by_fact_id
                    return

    async def record_sent_matches(self, matches: list[SentMatchRecord]) -> None:
        for m in matches:
            user_matches = self.sent_matches.setdefault(m.user_id, [])
            if any(existing.job_id == m.job_id for existing in user_matches):
                continue
            user_matches.append(m)

    async def list_sent_matches(self, user_id: UUID, limit: int = 20) -> list[SentMatchRecord]:
        items = sorted(
            self.sent_matches.get(user_id, []),
            key=lambda m: (m.sent_at, -m.rank),
            reverse=True,
        )
        return items[:limit]

    async def record_feedback(self, feedback: MatchFeedbackRecord) -> MatchFeedbackRecord:
        self.feedback.setdefault(feedback.user_id, []).append(feedback)
        return feedback

    async def list_feedback(self, user_id: UUID) -> list[MatchFeedbackRecord]:
        return list(self.feedback.get(user_id, []))

    async def save_eval_run(self, run: EvalRunRecord) -> EvalRunRecord:
        self.eval_runs.append(run)
        return run

    async def claim_pending_jobs(self, limit: int = 10) -> list[JobQueueRecord]:
        now = datetime.now(UTC)
        claimed: list[JobQueueRecord] = []
        for job in self.job_queue.values():
            if job.status == "pending" and job.run_after <= now:
                job.status = "running"
                job.locked_at = now
                claimed.append(job)
                if len(claimed) >= limit:
                    break
        return claimed

    async def mark_job_status(
        self, job_id: UUID, status: Literal["pending", "running", "done", "failed"]
    ) -> None:
        if job_id in self.job_queue:
            self.job_queue[job_id].status = status
