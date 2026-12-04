"""5 deterministic zero-fabrication guard tests for tailor_resume_diff."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from career_mcp.diff_verifier.generator import ResumeEdit, ResumeGap, TailorDiffPayload
from career_mcp.diff_verifier.renderer import render_resume_diff_markdown
from career_mcp.diff_verifier.verifier import verify_diff_payload, verify_with_single_retry

ALICE_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
FIXTURE_PROFILE = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "profile.json").read_text(encoding="utf-8")
)["profiles"][ALICE_ID]["structured_json"]
FACT_LEDGER = FIXTURE_PROFILE["fact_ledger"]
ORIG_BULLET = FACT_LEDGER["fact_by_id"]["exp_0.b_0"]


def test_01_blocks_invented_numeric_and_percentage_metrics() -> None:
    payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text=(
                    "Cut p99 search latency by 75% and saved $200k "
                    "using Postgres partial indexes."
                ),
                grounded_fact_ids=["exp_0.b_0"],
            )
        ]
    )
    res = verify_diff_payload(payload, FACT_LEDGER)
    assert len(res.verified_edits) == 0
    assert len(res.violations) == 1
    assert "Numeric/metric fabrication blocked" in res.violations[0].reason


def test_02_blocks_unowned_skills_copied_from_jd() -> None:
    payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text=(
                    "Cut p99 search latency by 42% using Postgres partial indexes "
                    "on Kubernetes and Rust."
                ),
                grounded_fact_ids=["exp_0.b_0"],
            )
        ]
    )
    res = verify_diff_payload(payload, FACT_LEDGER)
    assert len(res.verified_edits) == 0
    assert len(res.violations) == 1
    assert "Unowned skill injection blocked" in res.violations[0].reason


def test_03_blocks_hallucinated_company_or_role_entities() -> None:
    payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text=(
                    "At Meta Platforms, cut p99 search latency by 42% "
                    "using Postgres partial indexes."
                ),
                grounded_fact_ids=["exp_0.b_0"],
            )
        ]
    )
    res = verify_diff_payload(payload, FACT_LEDGER)
    assert len(res.verified_edits) == 0
    assert len(res.violations) == 1
    assert "Hallucinated entity blocked" in res.violations[0].reason


def test_04_blocks_missing_or_invalid_grounded_fact_ids() -> None:
    payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text=ORIG_BULLET,
                grounded_fact_ids=[],
            ),
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text=ORIG_BULLET,
                grounded_fact_ids=["exp_99.b_99"],
            ),
        ]
    )
    res = verify_diff_payload(payload, FACT_LEDGER)
    assert len(res.verified_edits) == 0
    assert len(res.violations) == 2
    assert all("Citation violation" in v.reason for v in res.violations)


@pytest.mark.asyncio
async def test_05_clean_pass_and_single_retry_downgrade_to_gaps() -> None:
    # A. Clean grounded edit passes and renders Markdown diff
    clean_payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text="Reduced p99 search latency by 42% using Postgres partial indexes.",
                grounded_fact_ids=["exp_0.b_0"],
                change_type="rephrase",
                rationale="Leads with stronger active verb while preserving exact metric.",
            )
        ],
        gaps=[
            ResumeGap(
                jd_requirement="Kubernetes",
                status="missing",
                nearest_fact_id="exp_0.b_0",
                question_for_user="Do you have production Kubernetes experience?",
            )
        ],
    )
    clean_res = await verify_with_single_retry(clean_payload, FACT_LEDGER)
    assert len(clean_res.verified_edits) == 1
    assert len(clean_res.violations) == 0
    md = render_resume_diff_markdown(
        job_title="Senior Backend Engineer",
        company_name="VectorScale",
        result=clean_res,
    )
    assert "```diff" in md
    assert "[exp_0.b_0]" in md
    assert "## Flagged Gaps (Do Not Fabricate)" in md
    assert "Kubernetes" in md

    # B. Edit that still violates after 1 retry is dropped and downgraded to gaps[]
    bad_payload = TailorDiffPayload(
        edits=[
            ResumeEdit(
                section="Experience",
                target_fact_id="exp_0.b_0",
                original_text=ORIG_BULLET,
                suggested_text="Cut p99 search latency by 99% using Postgres partial indexes.",
                grounded_fact_ids=["exp_0.b_0"],
            )
        ]
    )
    retry_calls = 0

    async def _still_bad_retry(feedback: str) -> TailorDiffPayload:
        nonlocal retry_calls
        retry_calls += 1
        assert "99%" in feedback
        return bad_payload

    downgraded = await verify_with_single_retry(
        bad_payload, FACT_LEDGER, retry_generator=_still_bad_retry
    )
    assert retry_calls == 1
    assert len(downgraded.verified_edits) == 0
    assert len(downgraded.gaps) == 1
    assert "Blocked an unverified rewrite" in downgraded.gaps[0].question_for_user
