"""End-to-end Streamable HTTP (/mcp) tests: 401 auth, tenant isolation, 3 resources, 5 tools."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from career_mcp.api.app import create_app
from career_mcp.config import Settings

MCP_HEADERS_BASE = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def _rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    req_id: int = 1,
) -> Any:
    headers = dict(MCP_HEADERS_BASE)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp/", json=payload, headers=headers)


def test_mcp_rejects_missing_and_invalid_pat_with_401() -> None:
    app = create_app(settings=Settings(mcp_backend="fixture"))
    with TestClient(app) as client:
        r_missing = _rpc(client, None, "tools/list")
        assert r_missing.status_code == 401

        r_invalid = _rpc(client, "pat_totally_invalid", "tools/list")
        assert r_invalid.status_code == 401


def test_mcp_cross_user_isolation_and_all_3_resources() -> None:
    app = create_app(settings=Settings(mcp_backend="fixture"))
    with TestClient(app) as client:
        # Read career://profile for Alice vs Bob -> strictly isolated by Bearer PAT
        r_alice = _rpc(client, "pat_alice_demo", "resources/read", {"uri": "career://profile"})
        assert r_alice.status_code == 200
        alice_prof = json.loads(r_alice.json()["result"]["contents"][0]["text"])
        assert alice_prof["user_id"] == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"

        r_bob = _rpc(client, "pat_bob_demo", "resources/read", {"uri": "career://profile"})
        assert r_bob.status_code == 200
        bob_prof = json.loads(r_bob.json()["result"]["contents"][0]["text"])
        assert bob_prof["user_id"] == "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
        assert bob_prof["user_id"] != alice_prof["user_id"]

        # Read career://preferences & career://matches/latest
        r_prefs = _rpc(client, "pat_alice_demo", "resources/read", {"uri": "career://preferences"})
        assert r_prefs.status_code == 200
        prefs = json.loads(r_prefs.json()["result"]["contents"][0]["text"])
        assert "crypto" in prefs["active"]["set"]["excluded_industry"]

        r_matches = _rpc(client, "pat_alice_demo", "resources/read", {"uri": "career://matches/latest"})
        assert r_matches.status_code == 200
        matches = json.loads(r_matches.json()["result"]["contents"][0]["text"])
        assert len(matches["sent_matches"]) == 1


def test_mcp_all_5_tools_end_to_end_in_fixture_mode() -> None:
    app = create_app(settings=Settings(mcp_backend="fixture"))
    with TestClient(app) as client:
        # 1. search_opportunities (enforces Alice's excluded_industries: crypto, fintech)
        r_search = _rpc(
            client,
            "pat_alice_demo",
            "tools/call",
            {"name": "search_opportunities", "arguments": {"query": "backend search", "limit": 5}},
        )
        assert r_search.status_code == 200
        search_out = json.loads(r_search.json()["result"]["content"][0]["text"])
        assert len(search_out["results"]) == 1
        job_id = search_out["results"][0]["job_id"]
        assert search_out["results"][0]["company_name"] == "VectorScale"

        # 2. explain_fit
        r_exp = _rpc(
            client,
            "pat_alice_demo",
            "tools/call",
            {"name": "explain_fit", "arguments": {"job_id": job_id}},
        )
        assert r_exp.status_code == 200
        exp_out = json.loads(r_exp.json()["result"]["content"][0]["text"])
        assert exp_out["explanations"][0]["dealbreaker_check"]["passed"] is True

        # 3. update_preferences
        r_upd = _rpc(
            client,
            "pat_alice_demo",
            "tools/call",
            {"name": "update_preferences", "arguments": {"instruction": "open to Bengaluru too"}},
        )
        assert r_upd.status_code == 200
        upd_out = json.loads(r_upd.json()["result"]["content"][0]["text"])
        assert "bengaluru_in" in upd_out["after"]["set"]["allowed_location"]

        # 4. submit_feedback (records source='mcp')
        r_fb = _rpc(
            client,
            "pat_alice_demo",
            "tools/call",
            {
                "name": "submit_feedback",
                "arguments": {"job_id": job_id, "sentiment": "up", "notes": "Great stack"},
            },
        )
        assert r_fb.status_code == 200
        fb_out = json.loads(r_fb.json()["result"]["content"][0]["text"])
        assert fb_out["source"] == "mcp"
        assert fb_out["sentiment"] == "up"

        # 5. tailor_resume_diff (verified edits + Flagged Gaps for unowned Kubernetes)
        r_tailor = _rpc(
            client,
            "pat_alice_demo",
            "tools/call",
            {"name": "tailor_resume_diff", "arguments": {"job_id": job_id}},
        )
        assert r_tailor.status_code == 200
        tailor_out = json.loads(r_tailor.json()["result"]["content"][0]["text"])
        assert tailor_out["verified_edits_count"] >= 1
        assert tailor_out["gaps_count"] >= 1
        assert "Kubernetes" in tailor_out["markdown"]
