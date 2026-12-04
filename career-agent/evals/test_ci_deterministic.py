"""Tier 1 PR-Gated Deterministic Evals (16 tests, $0, <5s, zero external services)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from career_agent.agent.qa_loop import BoundedQALoop
from career_agent.agent.tools import ServerEnforcedToolExecutor
from career_agent.bot.callbacks import (
    MAX_CALLBACK_BYTES,
    decode_feedback_callback,
    encode_feedback_callback,
)
from career_agent.bot.pdf_parser import MAX_PDF_BYTES, PDFValidationError, validate_pdf_bytes
from career_agent.config import Settings
from career_agent.db.models import UserRecord
from career_agent.db.repository import InMemoryAgentRepository
from career_agent.main import create_app
from career_agent.memory.preference_store import PreferenceOperation, PreferenceStore
from career_agent.memory.profile_store import build_structured_profile_with_fact_ledger
from career_agent.memory.redis_ctx import ShortTermContextStore
from career_agent.ports.fixture_radar import FixtureSearchBackend
from career_agent.router.classifier import classify_message
from career_agent.router.dispatcher import DeterministicDispatcher
from fastapi.testclient import TestClient


def _build_stack() -> tuple[
    InMemoryAgentRepository,
    PreferenceStore,
    ShortTermContextStore,
    DeterministicDispatcher,
]:
    repo = InMemoryAgentRepository()
    pref_store = PreferenceStore(repo)
    ctx_store = ShortTermContextStore()
    backend = FixtureSearchBackend()
    executor = ServerEnforcedToolExecutor(repo, pref_store, backend)
    qa_loop = BoundedQALoop(executor, openai_client=None, max_steps=4)
    dispatcher = DeterministicDispatcher(repo, pref_store, ctx_store, qa_loop)
    return repo, pref_store, ctx_store, dispatcher


@pytest.mark.asyncio
async def test_01_multi_intent_ordering_commits_resume_and_prefs_before_search() -> None:
    repo, _, _, dispatcher = _build_stack()
    user = await repo.create_user(UserRecord(telegram_user_id=1001, telegram_chat_id=1001))
    structured = build_structured_profile_with_fact_ledger(
        experiences=[
            {
                "company": "Acme Cloud",
                "title": "Backend Engineer",
                "start_date": "2022-01",
                "end_date": "present",
                "bullets": ["Cut p99 latency by 42% using Postgres partial indexes."],
            }
        ],
        projects=[],
        education=[],
    )

    res = await dispatcher.handle_message(
        user.id,
        "Here's my new resume, also no fintech and no crypto, show me matches",
        resume_structured=structured,
        resume_raw_text="Sample resume text",
    )

    assert res.executed_intents == ["UPLOAD_RESUME", "UPDATE_PREFERENCE", "ASK_FOR_MATCHES"]
    # Zero fintech/crypto jobs leaked into matches shown on the very same turn
    for m in res.matches_shown:
        tags = set(m.get("industry_tags") or [])
        assert "fintech" not in tags
        assert "crypto" not in tags


@pytest.mark.asyncio
async def test_02_clarify_fallback_on_ambiguous_match_reference() -> None:
    repo, _, ctx_store, dispatcher = _build_stack()
    user = await repo.create_user(UserRecord())

    res = await dispatcher.handle_message(user.id, "skip that")
    assert res.needs_clarification is True
    assert await ctx_store.get_state(user.id) == "CLARIFY"


def test_03_clarify_fallback_on_low_confidence_short_message() -> None:
    res = classify_message("hmm")
    assert res.needs_clarification is True
    assert res.confidence < 0.70


@pytest.mark.asyncio
async def test_04_scalar_overwrite_supersedes_previous_fact_non_destructively() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())

    await pref_store.apply_instruction(user.id, "min salary $150k")
    await pref_store.apply_instruction(user.id, "min salary $180k")

    all_facts = await repo.list_preference_facts(user.id, include_superseded=True)
    active = [f for f in all_facts if f.status == "active"]
    superseded = [f for f in all_facts if f.status == "superseded"]

    assert len(active) == 1
    assert active[0].value_json["value"] == 180000
    assert len(superseded) == 1
    assert superseded[0].value_json["value"] == 150000
    assert superseded[0].superseded_by_fact_id == active[0].id


@pytest.mark.asyncio
async def test_05_set_add_preserves_existing_locations() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())

    await pref_store.apply_operations(
        user.id, [PreferenceOperation(op="ADD", key="allowed_location", items=["remote_in"])]
    )
    await pref_store.apply_instruction(user.id, "open to Bengaluru too")

    active = pref_store.summarize_active(await repo.list_preference_facts(user.id))
    assert active["set"]["allowed_location"] == ["bengaluru_in", "remote_in"]


@pytest.mark.asyncio
async def test_06_set_add_and_remove_excluded_industry() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())

    await pref_store.apply_instruction(user.id, "no fintech")
    await pref_store.apply_instruction(user.id, "no crypto")
    active1 = pref_store.summarize_active(await repo.list_preference_facts(user.id))
    assert active1["set"]["excluded_industry"] == ["crypto", "fintech"]

    await pref_store.apply_instruction(user.id, "fintech is fine now")
    active2 = pref_store.summarize_active(await repo.list_preference_facts(user.id))
    assert active2["set"]["excluded_industry"] == ["crypto"]


@pytest.mark.asyncio
async def test_07_set_replace_supersedes_prior_locations() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())

    await pref_store.apply_operations(
        user.id,
        [
            PreferenceOperation(
                op="ADD", key="allowed_location", items=["bengaluru_in", "remote_in"]
            )
        ],
    )
    await pref_store.apply_instruction(user.id, "actually remote only")

    active = pref_store.summarize_active(await repo.list_preference_facts(user.id))
    assert active["scalar"]["workplace_mode"] == "remote_only"
    assert active["set"]["allowed_location"] == ["remote_in"]


@pytest.mark.asyncio
async def test_08_cross_key_contradiction_triggers_conflict_and_clarify() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())

    await pref_store.apply_operations(
        user.id,
        [
            PreferenceOperation(op="REPLACE", key="workplace_mode", items=["remote_only"]),
            PreferenceOperation(op="ADD", key="allowed_location", items=["bengaluru_in"]),
        ],
    )
    outcome = await pref_store.apply_operations(user.id, [])
    assert len(outcome.conflicts) == 1
    assert "remote_only" in outcome.conflicts[0]


@pytest.mark.asyncio
async def test_09_zero_dealbreaker_leak_enforced_server_side() -> None:
    repo, pref_store, _, _ = _build_stack()
    user = await repo.create_user(UserRecord())
    await pref_store.apply_instruction(
        user.id, "no fintech, no crypto, min salary $170k, no management"
    )
    await pref_store.apply_operations(
        user.id,
        [PreferenceOperation(op="ADD", key="excluded_company", items=["novaai"])],
    )

    executor = ServerEnforcedToolExecutor(repo, pref_store, FixtureSearchBackend())
    res = await executor.execute(user.id, "search_opportunities", {"query": "backend python"})
    results = res["results"]
    assert len(results) == 1
    assert results[0]["company_name"] == "Acme Cloud"
    assert results[0]["salary_max_usd"] >= 170000


@pytest.mark.asyncio
async def test_10_sent_matches_are_deduplicated_on_subsequent_search() -> None:
    repo, _, _, dispatcher = _build_stack()
    user = await repo.create_user(UserRecord())

    res1 = await dispatcher.handle_message(user.id, "show me matches")
    first_ids = {m["job_id"] for m in res1.matches_shown}
    assert len(first_ids) > 0

    res2 = await dispatcher.handle_message(user.id, "show me matches")
    second_ids = {m["job_id"] for m in res2.matches_shown}
    assert first_ids.isdisjoint(second_ids)


def test_11_fact_ledger_generates_deterministic_ids_and_allowlists() -> None:
    structured = build_structured_profile_with_fact_ledger(
        experiences=[
            {
                "company": "Acme Cloud",
                "title": "Senior Backend Engineer",
                "start_date": "2022-03",
                "end_date": "present",
                "bullets": ["Cut p99 search latency by 42% using Postgres partial indexes."],
            }
        ],
        projects=[
            {
                "name": "Vector Ranker",
                "bullets": ["Built hybrid RRF ranker in Python and FastAPI."],
            }
        ],
        education=[
            {"institution": "State University", "degree": "B.S. CS", "dates": "2016-2020"}
        ],
    )
    ledger = structured["fact_ledger"]
    assert set(ledger["fact_by_id"].keys()) == {"exp_0.b_0", "proj_0.b_0", "edu_0"}
    assert "Acme Cloud" in ledger["entities"]
    assert "Python" in ledger["skills"]
    assert "Postgres" in ledger["skills"]
    assert "42%" in ledger["metrics"]
    assert "p99" in ledger["metrics"]


def test_12_pdf_validation_rejects_empty_non_pdf_and_oversized_files() -> None:
    with pytest.raises(PDFValidationError):
        validate_pdf_bytes(b"")
    with pytest.raises(PDFValidationError):
        validate_pdf_bytes(b"Not a PDF file at all")
    with pytest.raises(PDFValidationError):
        validate_pdf_bytes(b"%PDF-1.7" + (b"0" * MAX_PDF_BYTES))


def test_13_telegram_callback_data_respects_64_byte_cap() -> None:
    jid = uuid4()
    encoded = encode_feedback_callback(jid, "up")
    assert len(encoded.encode("utf-8")) <= MAX_CALLBACK_BYTES
    decoded = decode_feedback_callback(encoded)
    assert decoded is not None
    assert decoded[1] == "up"
    assert jid.hex.startswith(decoded[0])


def test_14_v1_api_enforces_bearer_auth_and_verifies_pat() -> None:
    repo = InMemoryAgentRepository()
    app = create_app(
        settings=Settings(service_api_key="secret-agent-key"),
        repo=repo,
    )
    with TestClient(app) as client:
        # Missing auth -> 401
        r_unauth = client.post("/v1/auth/verify-pat", json={"token": "anything"})
        assert r_unauth.status_code == 401

        # Issue PAT & verify
        import asyncio

        user = asyncio.run(repo.create_user(UserRecord()))
        raw_pat, _ = asyncio.run(repo.issue_pat(user.id))
        expired_pat, _ = asyncio.run(
            repo.issue_pat(user.id, expires_at=datetime.now(UTC) - timedelta(minutes=5))
        )

        headers = {"Authorization": "Bearer secret-agent-key"}
        r_ok = client.post("/v1/auth/verify-pat", json={"token": raw_pat}, headers=headers)
        assert r_ok.status_code == 200
        assert UUID(r_ok.json()["user_id"]) == user.id

        r_exp = client.post("/v1/auth/verify-pat", json={"token": expired_pat}, headers=headers)
        assert r_exp.status_code == 401


def test_15_telegram_webhook_secret_and_update_dedup() -> None:
    app = create_app(
        settings=Settings(telegram_webhook_secret="tg-secret-123"),
    )
    with TestClient(app) as client:
        r_bad = client.post("/telegram/webhook", json={"update_id": 42})
        assert r_bad.status_code == 401

        headers = {"X-Telegram-Bot-Api-Secret-Token": "tg-secret-123"}
        r1 = client.post("/telegram/webhook", json={"update_id": 42}, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["deduplicated"] is False

        r2 = client.post("/telegram/webhook", json={"update_id": 42}, headers=headers)
        assert r2.status_code == 200
        assert r2.json()["deduplicated"] is True


def test_16_internal_drain_runs_digest_for_enabled_users() -> None:
    import asyncio

    repo = InMemoryAgentRepository()
    user = asyncio.run(
        repo.create_user(
            UserRecord(telegram_user_id=777, telegram_chat_id=777, digest_enabled=True)
        )
    )
    app = create_app(settings=Settings(service_api_key="drain-key"), repo=repo)
    with TestClient(app) as client:
        r = client.post(
            "/internal/jobs/drain",
            headers={"Authorization": "Bearer drain-key"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["digest_users_checked"] == 1
        assert body["digests_sent"] == 1
        sent = asyncio.run(repo.list_sent_matches(user.id))
        assert len(sent) > 0
