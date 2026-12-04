"""Internal scheduled endpoint (/internal/jobs/drain) for queue retries and daily digests."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from career_agent.api.auth import require_service_key
from career_agent.db.models import SentMatchRecord
from career_agent.db.repository import AgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.ports.search import SearchBackend

router = APIRouter(
    prefix="/internal", dependencies=[Depends(require_service_key)], tags=["internal"]
)


@router.post("/jobs/drain")
async def drain_jobs(request: Request) -> dict[str, Any]:
    """Drain pending job_queue rows and execute proactive daily digests."""
    repo: AgentRepository = request.app.state.repo
    pref_store: PreferenceStore = request.app.state.pref_store
    search_backend: SearchBackend = request.app.state.search_backend

    # 1. Drain pending queue jobs
    claimed = await repo.claim_pending_jobs(limit=10)
    processed_queue = 0
    for job in claimed:
        await repo.mark_job_status(job.id, "done")
        processed_queue += 1

    # 2. Proactive digest for digest_enabled=true users
    digest_users = await repo.list_digest_users()
    digests_sent = 0
    for user in digest_users:
        dealbreakers = await pref_store.compile_dealbreakers(user.id)
        sent_before = await repo.list_sent_matches(user.id, limit=200)
        exclude_ids = [m.job_id for m in sent_before]
        resp = await search_backend.search(
            query="software engineer",
            dealbreakers=dealbreakers,
            exclude_job_ids=exclude_ids,
            limit=3,
        )
        if not resp.results:
            continue
        new_sent = [
            SentMatchRecord(
                user_id=user.id,
                job_id=item.job_id,
                job_snapshot={
                    "title": item.title,
                    "company_name": item.company_name,
                    "url": item.url,
                    "workplace_type": item.workplace_type,
                    "salary_max_usd": item.salary_max_usd,
                },
                rank=idx + 1,
            )
            for idx, item in enumerate(resp.results)
        ]
        await repo.record_sent_matches(new_sent)
        digests_sent += 1

    return {
        "status": "ok",
        "queue_processed": processed_queue,
        "digest_users_checked": len(digest_users),
        "digests_sent": digests_sent,
    }
