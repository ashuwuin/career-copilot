"""Tier 2 Golden Evaluation Runner (3 repeated runs + Krippendorff's alpha stability)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import krippendorff
from career_agent.agent.qa_loop import BoundedQALoop
from career_agent.agent.tools import ServerEnforcedToolExecutor
from career_agent.db.models import EvalRunRecord, UserRecord
from career_agent.db.repository import InMemoryAgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.memory.redis_ctx import ShortTermContextStore
from career_agent.ports.fixture_radar import FixtureSearchBackend
from career_agent.router.dispatcher import DeterministicDispatcher

GOLDEN_PATH = Path(__file__).parent / "golden_live.json"


def _git_sha() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True)
        return out.strip()
    except Exception:
        return "local-dev"


async def evaluate_once(scenarios: list[dict[str, Any]]) -> list[int]:
    """Run all golden scenarios and return binary pass (1) / fail (0) per scenario."""
    scores: list[int] = []
    for sc in scenarios:
        repo = InMemoryAgentRepository()
        pref_store = PreferenceStore(repo)
        ctx_store = ShortTermContextStore()
        executor = ServerEnforcedToolExecutor(repo, pref_store, FixtureSearchBackend())
        dispatcher = DeterministicDispatcher(
            repo, pref_store, ctx_store, BoundedQALoop(executor, openai_client=None)
        )
        user = await repo.create_user(UserRecord())
        res = await dispatcher.handle_message(user.id, sc["message"])

        passed = True
        if sc.get("expected_clarify") and not res.needs_clarification:
            passed = False
        if sc.get("expected_intents") and res.executed_intents != sc["expected_intents"]:
            passed = False
        forbidden = set(sc.get("forbidden_industries") or [])
        for m in res.matches_shown:
            if set(m.get("industry_tags") or []) & forbidden:
                passed = False
        scores.append(1 if passed else 0)
    return scores


async def run_suite(repetitions: int = 3) -> EvalRunRecord:
    scenarios = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    matrix = [await evaluate_once(scenarios) for _ in range(repetitions)]

    # Krippendorff's alpha handles missing/malformed values cleanly; when all ratings are
    # identical (unanimous 100% pass), alpha is undefined -> report 1.0 alongside unanimous rate.
    flat = {v for row in matrix for v in row}
    if len(flat) <= 1:
        alpha = 1.0
    else:
        alpha = float(
            krippendorff.alpha(reliability_data=matrix, level_of_measurement="nominal")
        )

    unanimous = sum(
        1 for col in zip(*matrix, strict=True) if len(set(col)) == 1
    ) / max(len(scenarios), 1)
    pass_rate = sum(sum(r) for r in matrix) / max(len(scenarios) * repetitions, 1)

    record = EvalRunRecord(
        git_sha=_git_sha(),
        tier="live",
        metrics_json={
            "scenarios": len(scenarios),
            "repetitions": repetitions,
            "pass_rate": round(pass_rate, 4),
            "unanimous_3_of_3_agreement": round(unanimous, 4),
        },
        krippendorff_alpha=round(alpha, 4),
    )
    print(json.dumps(record.model_dump(mode="json"), indent=2))
    return record


if __name__ == "__main__":
    asyncio.run(run_suite())
