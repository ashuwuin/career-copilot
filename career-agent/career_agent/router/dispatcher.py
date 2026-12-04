"""Stage 1 deterministic priority dispatcher -> Stage 2 bounded Q&A/match loop."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from career_agent.agent.qa_loop import BoundedQALoop
from career_agent.db.models import MatchFeedbackRecord, SentMatchRecord
from career_agent.db.repository import AgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.memory.redis_ctx import ShortTermContextStore
from career_agent.router.classifier import ClassificationResult, IntentType, classify_message


class DispatchResult(BaseModel):
    executed_intents: list[IntentType] = Field(default_factory=list)
    reply_text: str = ""
    needs_clarification: bool = False
    clarification_options: list[dict[str, str]] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    matches_shown: list[dict[str, Any]] = Field(default_factory=list)


class DeterministicDispatcher:
    """Executes classified actions in strict priority order so state commits before search."""

    def __init__(
        self,
        repo: AgentRepository,
        pref_store: PreferenceStore,
        ctx_store: ShortTermContextStore,
        qa_loop: BoundedQALoop,
    ) -> None:
        self.repo = repo
        self.pref_store = pref_store
        self.ctx_store = ctx_store
        self.qa_loop = qa_loop

    async def handle_message(
        self,
        user_id: UUID,
        text: str,
        *,
        resume_structured: dict[str, Any] | None = None,
        resume_raw_text: str | None = None,
        reply_to_message_id: int | None = None,
        source_message_id: str | None = None,
    ) -> DispatchResult:
        classification: ClassificationResult = classify_message(
            text,
            has_pdf_attachment=resume_structured is not None,
            reply_to_message_id=reply_to_message_id,
        )

        if classification.needs_clarification or classification.confidence < 0.70:
            await self.ctx_store.set_state(user_id, "CLARIFY")
            recent = await self.repo.list_sent_matches(user_id, limit=3)
            options = [
                {
                    "job_id": str(m.job_id),
                    "label": f"#{idx + 1} {m.job_snapshot.get('title', 'Role')} @ "
                    f"{m.job_snapshot.get('company_name', '')}",
                }
                for idx, m in enumerate(recent)
            ]
            return DispatchResult(
                needs_clarification=True,
                reply_text=classification.clarification_reason
                or "Could you clarify which role or action you meant?",
                clarification_options=options,
            )

        executed: list[IntentType] = []
        reply_parts: list[str] = []
        conflicts: list[str] = []
        matches_shown: list[dict[str, Any]] = []

        for action in classification.actions:
            executed.append(action.intent)

            if action.intent == "UPLOAD_RESUME":
                if resume_structured is not None:
                    prof = await self.repo.save_profile(
                        user_id,
                        raw_resume_text=resume_raw_text or text,
                        structured_json=resume_structured,
                        activate=True,
                    )
                    reply_parts.append(f"Saved and activated resume profile v{prof.version}.")
                else:
                    reply_parts.append(
                        "Please attach your resume as a text-selectable PDF (<= 10 pages)."
                    )

            elif action.intent == "UPDATE_PREFERENCE":
                outcome = await self.pref_store.apply_instruction(
                    user_id,
                    str(action.payload.get("instruction", text)),
                    source_message_id=source_message_id,
                )
                reply_parts.append(
                    f"Updated preferences (+{outcome.added_count} active, "
                    f"{outcome.superseded_count} superseded)."
                )
                if outcome.conflicts:
                    conflicts.extend(outcome.conflicts)
                    await self.ctx_store.set_state(user_id, "CLARIFY")
                    reply_parts.extend(outcome.conflicts)

            elif action.intent == "FEEDBACK_ON_MATCH":
                target_job_id = await self._resolve_feedback_job_id(
                    user_id,
                    rank_ref=action.payload.get("rank_ref"),
                    reply_to_message_id=action.payload.get("reply_to_message_id"),
                )
                if target_job_id is not None:
                    await self.repo.record_feedback(
                        MatchFeedbackRecord(
                            user_id=user_id,
                            job_id=target_job_id,
                            source="telegram",
                            sentiment=action.payload["sentiment"],
                            notes=str(action.payload.get("notes") or ""),
                        )
                    )
                    reply_parts.append(
                        f"Recorded '{action.payload['sentiment']}' feedback "
                        f"for job {target_job_id}."
                    )
                else:
                    reply_parts.append(
                        "Couldn't find that match—try replying to a recent match card."
                    )

            elif action.intent in ("ASK_FOR_MATCHES", "GENERAL_QUESTION"):
                qa_res = await self.qa_loop.run(
                    user_id=user_id,
                    query=str(action.payload.get("query", text)),
                    is_match_request=(action.intent == "ASK_FOR_MATCHES"),
                )
                reply_parts.append(qa_res.answer_text)
                if qa_res.matches:
                    matches_shown = qa_res.matches
                    sent = [
                        SentMatchRecord(
                            user_id=user_id,
                            job_id=UUID(str(m["job_id"])),
                            job_snapshot={
                                "title": m["title"],
                                "company_name": m["company_name"],
                                "url": m["url"],
                                "workplace_type": m["workplace_type"],
                                "salary_max_usd": m.get("salary_max_usd"),
                            },
                            rank=idx + 1,
                        )
                        for idx, m in enumerate(qa_res.matches)
                    ]
                    await self.repo.record_sent_matches(sent)

        await self.ctx_store.append_turn(user_id, "user", text)
        final_reply = "\n\n".join(p for p in reply_parts if p).strip()
        await self.ctx_store.append_turn(user_id, "assistant", final_reply)
        if not conflicts:
            await self.ctx_store.set_state(user_id, "IDLE")

        return DispatchResult(
            executed_intents=executed,
            reply_text=final_reply,
            needs_clarification=bool(conflicts),
            conflicts=conflicts,
            matches_shown=matches_shown,
        )

    async def _resolve_feedback_job_id(
        self,
        user_id: UUID,
        *,
        rank_ref: int | None,
        reply_to_message_id: int | None,
    ) -> UUID | None:
        if reply_to_message_id is not None:
            bound = await self.ctx_store.get_message_jobs(user_id, reply_to_message_id)
            if bound:
                idx = (rank_ref - 1) if (rank_ref and rank_ref >= 1) else 0
                if 0 <= idx < len(bound):
                    return bound[idx]
        recent = await self.repo.list_sent_matches(user_id, limit=10)
        if not recent:
            return None
        idx = (rank_ref - 1) if (rank_ref and rank_ref >= 1) else 0
        if 0 <= idx < len(recent):
            return recent[idx].job_id
        return None
