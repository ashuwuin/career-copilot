"""Stage 2 bounded native LLM tool-calling loop (max_steps = 4)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from career_agent.agent.tools import NATIVE_TOOL_SCHEMAS, ServerEnforcedToolExecutor

SYSTEM_PROMPT = """You are a grounded career search assistant.
Use the provided tools to search opportunities, inspect details, and explain fit.
All user dealbreakers and deduplication exclusions are enforced server-side.
Never invent job postings, salaries, or resume claims not returned by tools."""


class QALoopResult(BaseModel):
    answer_text: str
    steps_taken: int = 0
    tool_calls_made: list[str] = Field(default_factory=list)
    matches: list[dict[str, Any]] = Field(default_factory=list)


class BoundedQALoop:
    """Executes native LLM tools=[...] loop capped at max_steps=4 (or deterministic fallback)."""

    def __init__(
        self,
        tool_executor: ServerEnforcedToolExecutor,
        *,
        openai_client: AsyncOpenAI | None = None,
        model: str = "gpt-4o-mini",
        max_steps: int = 4,
    ) -> None:
        self.tool_executor = tool_executor
        self.openai_client = openai_client
        self.model = model
        self.max_steps = max_steps

    async def run(
        self,
        *,
        user_id: UUID,
        query: str,
        is_match_request: bool = True,
    ) -> QALoopResult:
        # Deterministic $0 path when no live OpenAI client is configured (CI / fixture mode)
        if self.openai_client is None:
            return await self._run_deterministic(
                user_id=user_id, query=query, is_match=is_match_request
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": query},
        ]
        tool_calls_made: list[str] = []
        collected_matches: list[dict[str, Any]] = []

        for step in range(1, self.max_steps + 1):
            resp = await self.openai_client.chat.completions.create(
                model=self.model,
                temperature=0.0,
                tools=NATIVE_TOOL_SCHEMAS,  # type: ignore[arg-type]
                messages=messages,  # type: ignore[arg-type]
            )
            msg = resp.choices[0].message
            if not msg.tool_calls:
                return QALoopResult(
                    answer_text=msg.content or "Here are your current results.",
                    steps_taken=step,
                    tool_calls_made=tool_calls_made,
                    matches=collected_matches,
                )

            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                fn = getattr(tc, "function", None)
                if fn is None:
                    continue
                fn_name = str(fn.name)
                fn_args = json.loads(fn.arguments or "{}")
                tool_calls_made.append(fn_name)
                result = await self.tool_executor.execute(user_id, fn_name, fn_args)
                if fn_name == "search_opportunities":
                    collected_matches = list(result.get("results") or [])
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result),
                    }
                )

        # Hit max_steps without final text: synthesize safely from collected results
        return QALoopResult(
            answer_text=self._format_matches_summary(collected_matches),
            steps_taken=self.max_steps,
            tool_calls_made=tool_calls_made,
            matches=collected_matches,
        )

    async def _run_deterministic(
        self, *, user_id: UUID, query: str, is_match: bool
    ) -> QALoopResult:
        if is_match:
            res = await self.tool_executor.execute(
                user_id, "search_opportunities", {"query": query, "limit": 5}
            )
            matches = list(res.get("results") or [])
            return QALoopResult(
                answer_text=self._format_matches_summary(matches),
                steps_taken=1,
                tool_calls_made=["search_opportunities"],
                matches=matches,
            )

        ctx = await self.tool_executor.execute(user_id, "get_active_profile_and_prefs", {})
        prefs = ctx.get("preferences") or {}
        return QALoopResult(
            answer_text=f"Active preferences: {json.dumps(prefs)}",
            steps_taken=1,
            tool_calls_made=["get_active_profile_and_prefs"],
            matches=[],
        )

    @staticmethod
    def _format_matches_summary(matches: list[dict[str, Any]]) -> str:
        if not matches:
            return "No active matches currently satisfy all of your dealbreakers."
        lines = ["Top matching roles:"]
        for idx, m in enumerate(matches, start=1):
            sal = f" | up to ${m['salary_max_usd']:,}" if m.get("salary_max_usd") else ""
            lines.append(
                f"#{idx} {m['title']} — {m['company_name']} "
                f"({m['workplace_type']}{sal})\n{m['url']}"
            )
        return "\n".join(lines)
