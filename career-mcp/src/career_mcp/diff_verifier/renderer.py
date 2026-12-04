"""Clean Markdown (.md) renderer for verified resume diffs and flagged gaps."""

from __future__ import annotations

from career_mcp.diff_verifier.verifier import VerificationResult


def render_resume_diff_markdown(
    *,
    job_title: str,
    company_name: str,
    result: VerificationResult,
) -> str:
    """Render verified edits as section-by-section Markdown diff + Flagged Gaps."""
    lines: list[str] = [
        f"# Tailored Resume Diff — {job_title} @ {company_name}",
        "",
        "## Verified Edits",
    ]

    if not result.verified_edits:
        lines.append("_No verified edits proposed; your current bullets already align closely._")
    else:
        by_section: dict[str, list[int]] = {}
        for idx, edit in enumerate(result.verified_edits):
            by_section.setdefault(edit.section, []).append(idx)

        for section, indices in by_section.items():
            lines.append("")
            lines.append(f"### {section}")
            for idx in indices:
                edit = result.verified_edits[idx]
                cites = ", ".join(f"[{fid}]" for fid in edit.grounded_fact_ids)
                lines.extend(
                    [
                        f"- **Target:** `{edit.target_fact_id}` ({edit.change_type}) — "
                        f"grounded in {cites}",
                        "```diff",
                        f"- {edit.original_text}",
                        f"+ {edit.suggested_text}",
                        "```",
                    ]
                )
                if edit.rationale:
                    lines.append(f"  _Rationale:_ {edit.rationale}")

    lines.extend(["", "## Flagged Gaps (Do Not Fabricate)"])
    if not result.gaps:
        lines.append("_No missing requirements flagged._")
    else:
        for gap in result.gaps:
            nearest = f" (nearest fact: `{gap.nearest_fact_id}`)" if gap.nearest_fact_id else ""
            lines.append(
                f"- **{gap.jd_requirement}** [`{gap.status}`]{nearest}: {gap.question_for_user}"
            )

    return "\n".join(lines).strip() + "\n"
