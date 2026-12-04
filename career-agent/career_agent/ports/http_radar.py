"""HttpJobRadarClient: authenticated HTTP adapter to job-radar (/v1/*)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import httpx

from career_agent.ports.search import (
    CompiledDealbreakers,
    ExplainResponse,
    JobDetail,
    SearchResponse,
)


class HttpJobRadarClient:
    """Calls job-radar with Bearer SERVICE_API_KEY, 45s read timeout, and 1 retry on 502/503."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=45.0, write=10.0, pool=5.0)
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        for attempt in range(2):
            try:
                resp = await self._client.request(
                    method, url, headers=self._headers, **kwargs
                )
                if resp.status_code in (502, 503) and attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                resp.raise_for_status()
                return resp.json()
            except httpx.ConnectTimeout:
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                raise
        raise RuntimeError(f"Exhausted retries calling {url}")

    async def search(
        self,
        query: str,
        dealbreakers: CompiledDealbreakers,
        exclude_job_ids: list[UUID],
        limit: int = 20,
    ) -> SearchResponse:
        filters = dealbreakers.model_dump(exclude_none=True)
        if exclude_job_ids:
            filters["exclude_job_ids"] = [str(j) for j in exclude_job_ids]
        data = await self._request(
            "POST",
            "/v1/search",
            json={"query": query, "filters": filters, "limit": limit},
        )
        return SearchResponse.model_validate(data)

    async def get_job(self, job_id: UUID) -> JobDetail:
        data = await self._request("GET", f"/v1/jobs/{job_id}")
        return JobDetail.model_validate(data)

    async def explain(
        self,
        job_ids: list[UUID],
        profile_summary: dict[str, Any],
        preference_summary: dict[str, Any],
    ) -> ExplainResponse:
        data = await self._request(
            "POST",
            "/v1/explain",
            json={
                "job_ids": [str(j) for j in job_ids],
                "candidate_profile": profile_summary,
                "preference_summary": preference_summary,
            },
        )
        return ExplainResponse.model_validate(data)
