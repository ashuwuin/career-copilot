"""Stage 1 multi-intent ordered classifier with CLARIFY fallback."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from career_agent.memory.preference_store import parse_preference_instruction

IntentType = Literal[
    "UPLOAD_RESUME",
    "UPDATE_PREFERENCE",
    "FEEDBACK_ON_MATCH",
    "ASK_FOR_MATCHES",
    "GENERAL_QUESTION",
]

INTENT_PRIORITY: dict[IntentType, int] = {
    "UPLOAD_RESUME": 0,
    "UPDATE_PREFERENCE": 1,
    "FEEDBACK_ON_MATCH": 2,
    "ASK_FOR_MATCHES": 3,
    "GENERAL_QUESTION": 4,
}


class ClassifiedAction(BaseModel):
    intent: IntentType
    payload: dict[str, Any] = Field(default_factory=dict)


class ClassificationResult(BaseModel):
    actions: list[ClassifiedAction] = Field(default_factory=list, max_length=4)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    needs_clarification: bool = False
    clarification_reason: str | None = None


def classify_message(
    text: str,
    *,
    has_pdf_attachment: bool = False,
    reply_to_message_id: int | None = None,
) -> ClassificationResult:
    """Extract up to 4 ordered actions and flag CLARIFY on low confidence or ambiguous refs."""
    cleaned = text.strip()
    lower = cleaned.lower()
    actions: list[ClassifiedAction] = []

    if has_pdf_attachment or re.search(r"\b(new resume|updated resume|here'?s my resume)\b", lower):
        actions.append(ClassifiedAction(intent="UPLOAD_RESUME", payload={"raw_text": cleaned}))

    pref_ops = parse_preference_instruction(cleaned)
    if pref_ops:
        actions.append(
            ClassifiedAction(
                intent="UPDATE_PREFERENCE",
                payload={"instruction": cleaned, "ops_count": len(pref_ops)},
            )
        )

    # Feedback detection ("skip #2", "thumbs up #1", "like that", "skip that")
    fb_match = re.search(
        r"\b(skip|pass|dislike|downvote|thumbs\s*down|like|love|upvote|thumbs\s*up)\b", lower
    )
    if fb_match:
        verb = fb_match.group(1)
        is_down = verb in ("skip", "pass", "dislike", "downvote") or "down" in verb
        sentiment = "down" if is_down else "up"
        num_match = re.search(r"#(\d+)\b", lower)
        rank_ref = int(num_match.group(1)) if num_match else None
        if rank_ref is None and reply_to_message_id is None:
            return ClassificationResult(
                actions=[],
                confidence=0.55,
                needs_clarification=True,
                clarification_reason=(
                    "Ambiguous match reference: please specify #N (e.g. #2) "
                    "or reply directly to a shown match."
                ),
            )
        actions.append(
            ClassifiedAction(
                intent="FEEDBACK_ON_MATCH",
                payload={
                    "sentiment": sentiment,
                    "rank_ref": rank_ref,
                    "reply_to_message_id": reply_to_message_id,
                    "notes": cleaned,
                },
            )
        )

    if re.search(
        r"\b(show\s+(?:me\s+)?matches|find\s+(?:me\s+)?(?:jobs|roles)|search\s+(?:for\s+)?(?:jobs|roles)|"
        r"any\s+(?:new\s+)?(?:jobs|roles|matches))\b",
        lower,
    ):
        actions.append(ClassifiedAction(intent="ASK_FOR_MATCHES", payload={"query": cleaned}))

    if not actions:
        # Very short / vague messages trigger CLARIFY (< 0.70 confidence)
        if len(cleaned) < 4 or lower in ("?", "hmm", "ok", "what", "that one"):
            return ClassificationResult(
                actions=[],
                confidence=0.45,
                needs_clarification=True,
                clarification_reason="Message is too ambiguous to route safely.",
            )
        actions.append(ClassifiedAction(intent="GENERAL_QUESTION", payload={"query": cleaned}))

    # Enforce deterministic priority ordering & max 4 actions
    ordered = sorted(actions, key=lambda a: INTENT_PRIORITY[a.intent])[:4]
    return ClassificationResult(actions=ordered, confidence=0.92, needs_clarification=False)
