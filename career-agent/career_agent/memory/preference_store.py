"""Typed scalar/set preference_facts reducer (ADD | REMOVE | REPLACE) + conflict detector.

Prevents key-collision wipes:
- Scalar keys (workplace_mode, min_salary_usd, target_seniority, max_yoe): REPLACE supersedes
  previous active row and inserts the new value.
- Set keys (allowed_location, excluded_industry, excluded_company, required_skill, target_role):
  ADD inserts new item_norm without touching siblings; REMOVE supersedes only matching items;
  REPLACE supersedes all prior items for that key and inserts the new set.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from career_agent.db.models import PreferenceFactRecord
from career_agent.db.repository import AgentRepository
from career_agent.ports.search import CompiledDealbreakers

SCALAR_KEYS: dict[str, Literal["goal", "dealbreaker", "constraint"]] = {
    "workplace_mode": "dealbreaker",
    "min_salary_usd": "dealbreaker",
    "target_seniority": "goal",
    "max_yoe": "constraint",
    "management_required": "dealbreaker",
}

SET_KEYS: dict[str, Literal["goal", "dealbreaker", "constraint"]] = {
    "allowed_location": "constraint",
    "excluded_industry": "dealbreaker",
    "excluded_company": "dealbreaker",
    "required_skill": "goal",
    "target_role": "goal",
}


def normalize_item(raw: str) -> str:
    """Normalize a set item into a canonical lowercase underscore slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    aliases = {
        "bangalore": "bengaluru_in",
        "bengaluru": "bengaluru_in",
        "remote_india": "remote_in",
        "remote_us": "remote_us",
        "san_francisco": "san_francisco_us",
        "sf": "san_francisco_us",
        "nyc": "new_york_us",
    }
    return aliases.get(cleaned, cleaned)


class PreferenceOperation(BaseModel):
    op: Literal["ADD", "REMOVE", "REPLACE"]
    key: str
    items: list[Any] = Field(default_factory=list)
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)


class PreferenceUpdateOutcome(BaseModel):
    applied_ops: list[PreferenceOperation] = Field(default_factory=list)
    added_count: int = 0
    superseded_count: int = 0
    conflicts: list[str] = Field(default_factory=list)
    active_summary: dict[str, Any] = Field(default_factory=dict)


def detect_cross_key_conflicts(facts: list[PreferenceFactRecord]) -> list[str]:
    """Detect deterministic cross-key contradictions across active preference facts."""
    active = [f for f in facts if f.status == "active"]
    workplace = next(
        (str(f.value_json.get("value", "")).lower() for f in active if f.key == "workplace_mode"),
        None,
    )
    allowed_locs = [f.item_norm for f in active if f.key == "allowed_location"]
    conflicts: list[str] = []

    if workplace == "remote_only":
        onsite_only = [
            loc for loc in allowed_locs if not loc.startswith("remote") and loc != "anywhere"
        ]
        if onsite_only:
            conflicts.append(
                f"Contradiction: workplace_mode='remote_only' conflicts with non-remote "
                f"allowed_location(s): {', '.join(onsite_only)}. "
                f"Should I switch workplace_mode to 'remote_or_hybrid' or keep remote only?"
            )
    return conflicts


def parse_preference_instruction(instruction: str) -> list[PreferenceOperation]:
    """Deterministic parser for common natural-language preference updates (zero LLM cost)."""
    text = instruction.strip()
    lower = text.lower()
    ops: list[PreferenceOperation] = []

    # 1. Explicit remote-only replacement
    if re.search(r"\b(actually\s+)?remote\s+only\b|\bonly\s+remote\b", lower):
        ops.append(PreferenceOperation(op="REPLACE", key="workplace_mode", items=["remote_only"]))
        ops.append(PreferenceOperation(op="REPLACE", key="allowed_location", items=["remote_in"]))

    # 2. "open to <city> too" -> ADD allowed_location
    for m in re.finditer(
        r"\b(?:open to|also open to|add|include)\s+([a-z][a-z\s]{1,25}?)(?:\s+too|\s+as well|,|$)",
        lower,
    ):
        loc = m.group(1).strip()
        if loc and loc not in ("remote", "hybrid", "onsite"):
            ops.append(PreferenceOperation(op="ADD", key="allowed_location", items=[loc]))

    # 3. "<industry> is fine now" / "allow <industry>" -> REMOVE excluded_industry
    for m in re.finditer(
        r"\b([a-z0-9_-]+)\s+(?:is\s+fine\s+now|is\s+okay\s+now|is\s+ok\s+now)\b", lower
    ):
        ops.append(PreferenceOperation(op="REMOVE", key="excluded_industry", items=[m.group(1)]))

    # 4. "no <industry>" / "exclude <industry>" -> ADD excluded_industry
    for m in re.finditer(
        r"\b(?:no|exclude|avoid)\s+(fintech|crypto|web3|defense|gambling|ads|gaming|consulting)\b",
        lower,
    ):
        ops.append(PreferenceOperation(op="ADD", key="excluded_industry", items=[m.group(1)]))

    # 5. "exclude company <name>" / "no <company> roles"
    for m in re.finditer(r"\bexclude\s+company\s+([a-z0-9\s_-]{2,30}?)(?:,|$)", lower):
        ops.append(
            PreferenceOperation(op="ADD", key="excluded_company", items=[m.group(1).strip()])
        )

    # 6. Minimum salary: "$180k" / "min salary 160000"
    sal_match = re.search(
        r"(?:min(?:imum)?\s+salary|at\s+least|salary\s*>=?)\s*\$?(\d{2,3})\s*k\b|"
        r"\$(\d{2,3})\s*k\+|"
        r"(?:min(?:imum)?\s+salary|at\s+least)\s*\$?(\d{5,7})\b",
        lower,
    )
    if sal_match:
        if sal_match.group(1):
            amount = int(sal_match.group(1)) * 1000
        elif sal_match.group(2):
            amount = int(sal_match.group(2)) * 1000
        else:
            amount = int(sal_match.group(3))
        ops.append(PreferenceOperation(op="REPLACE", key="min_salary_usd", items=[amount]))

    # 7. IC-only / no management
    if re.search(r"\b(no\s+management|ic\s+only|individual\s+contributor\s+only)\b", lower):
        ops.append(PreferenceOperation(op="REPLACE", key="management_required", items=[False]))

    return ops


class PreferenceStore:
    """Applies scalar/set preference operations with non-destructive supersession."""

    def __init__(self, repo: AgentRepository) -> None:
        self.repo = repo

    async def apply_operations(
        self,
        user_id: UUID,
        operations: list[PreferenceOperation],
        *,
        source_message_id: str | None = None,
    ) -> PreferenceUpdateOutcome:
        added = 0
        superseded = 0

        for op in operations:
            if op.key in SCALAR_KEYS:
                category = SCALAR_KEYS[op.key]
                active = [
                    f
                    for f in await self.repo.list_preference_facts(user_id)
                    if f.key == op.key and f.item_norm == "__scalar__"
                ]
                if op.op == "REMOVE":
                    for old in active:
                        await self.repo.supersede_preference_fact(old.id)
                        superseded += 1
                    continue

                if not op.items:
                    continue
                new_val = op.items[0]
                new_fact = PreferenceFactRecord(
                    user_id=user_id,
                    category=category,
                    cardinality="scalar",
                    key=op.key,
                    item_norm="__scalar__",
                    value_json={"value": new_val},
                    confidence=op.confidence,
                    source_message_id=source_message_id,
                )
                for old in active:
                    await self.repo.supersede_preference_fact(
                        old.id, superseded_by_fact_id=new_fact.id
                    )
                    superseded += 1
                await self.repo.insert_preference_fact(new_fact)
                added += 1

            elif op.key in SET_KEYS:
                category = SET_KEYS[op.key]
                active_for_key = [
                    f
                    for f in await self.repo.list_preference_facts(user_id)
                    if f.key == op.key
                ]
                norm_items = [normalize_item(str(item)) for item in op.items if str(item).strip()]

                if op.op == "ADD":
                    existing_norms = {f.item_norm for f in active_for_key}
                    for item_slug in norm_items:
                        if item_slug in existing_norms:
                            continue
                        fact = PreferenceFactRecord(
                            user_id=user_id,
                            category=category,
                            cardinality="set",
                            key=op.key,
                            item_norm=item_slug,
                            value_json={"value": item_slug},
                            confidence=op.confidence,
                            source_message_id=source_message_id,
                        )
                        await self.repo.insert_preference_fact(fact)
                        existing_norms.add(item_slug)
                        added += 1

                elif op.op == "REMOVE":
                    targets = set(norm_items)
                    for old in active_for_key:
                        if old.item_norm in targets:
                            await self.repo.supersede_preference_fact(old.id)
                            superseded += 1

                elif op.op == "REPLACE":
                    new_facts: list[PreferenceFactRecord] = []
                    for item_slug in dict.fromkeys(norm_items):
                        new_facts.append(
                            PreferenceFactRecord(
                                user_id=user_id,
                                category=category,
                                cardinality="set",
                                key=op.key,
                                item_norm=item_slug,
                                value_json={"value": item_slug},
                                confidence=op.confidence,
                                source_message_id=source_message_id,
                            )
                        )
                    first_new_id = new_facts[0].id if new_facts else None
                    for old in active_for_key:
                        await self.repo.supersede_preference_fact(
                            old.id, superseded_by_fact_id=first_new_id
                        )
                        superseded += 1
                    for nf in new_facts:
                        await self.repo.insert_preference_fact(nf)
                        added += 1

        active_after = await self.repo.list_preference_facts(user_id)
        conflicts = detect_cross_key_conflicts(active_after)
        summary = self.summarize_active(active_after)
        return PreferenceUpdateOutcome(
            applied_ops=operations,
            added_count=added,
            superseded_count=superseded,
            conflicts=conflicts,
            active_summary=summary,
        )

    async def apply_instruction(
        self, user_id: UUID, instruction: str, *, source_message_id: str | None = None
    ) -> PreferenceUpdateOutcome:
        ops = parse_preference_instruction(instruction)
        return await self.apply_operations(user_id, ops, source_message_id=source_message_id)

    @staticmethod
    def summarize_active(facts: list[PreferenceFactRecord]) -> dict[str, Any]:
        scalar: dict[str, Any] = {}
        sets: dict[str, list[str]] = {}
        for f in facts:
            if f.status != "active":
                continue
            if f.cardinality == "scalar":
                scalar[f.key] = f.value_json.get("value")
            else:
                sets.setdefault(f.key, []).append(f.item_norm)
        for k in sets:
            sets[k] = sorted(set(sets[k]))
        return {"scalar": scalar, "set": sets}

    async def compile_dealbreakers(self, user_id: UUID) -> CompiledDealbreakers:
        """Compile active preference_facts into Stage A dealbreakers for SearchBackend."""
        facts = await self.repo.list_preference_facts(user_id)
        summary = self.summarize_active(facts)
        scalar = summary["scalar"]
        sets = summary["set"]

        workplace_types: list[Literal["onsite", "hybrid", "remote", "unknown"]] | None = None
        mode = scalar.get("workplace_mode")
        if mode == "remote_only":
            workplace_types = ["remote"]
        elif mode == "remote_or_hybrid":
            workplace_types = ["remote", "hybrid"]
        elif mode in ("onsite", "hybrid", "remote"):
            workplace_types = [mode]

        min_salary = scalar.get("min_salary_usd")
        max_yoe = scalar.get("max_yoe")
        mgmt = scalar.get("management_required")

        return CompiledDealbreakers(
            workplace_types=workplace_types,
            locations=sets.get("allowed_location") or None,
            min_salary_usd=int(min_salary) if min_salary is not None else None,
            include_undisclosed_salary=False,
            max_yoe=int(max_yoe) if max_yoe is not None else None,
            management_required=bool(mgmt) if mgmt is not None else None,
            excluded_industries=sets.get("excluded_industry") or None,
            excluded_companies=sets.get("excluded_company") or None,
        )
