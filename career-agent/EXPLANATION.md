# How `career-agent` Works — Visual Architecture & Engineering Guide

This guide explains **how `career-agent` works** and **why each piece is engineered the way it is**—covering the 2-stage hybrid control flow, non-destructive `scalar`/`set` memory supersession, the deterministic `fact_ledger`, the 4-key Upstash Redis budget, and the 2-tier evaluation harness.

---

## 1. The 10,000-Foot View (Two-Stage Hybrid Architecture)

**Why not just wrap an LLM in a while-loop?**
In real job-search chat, a single user message often does *three* things at once:
> *"Here's my new resume, also no fintech roles and show me matches."*

If you let an unconstrained LLM decide tool order, it might call `search_opportunities` *before* saving `no fintech`—leaking fintech jobs into the answer!

**Our fix:** Split control flow into **two strict stages**:
1. **Stage 1 (Deterministic Multi-Intent Ordered Router):** Commits state mutations in a hard-coded priority order (`UPLOAD_RESUME -> UPDATE_PREFERENCE -> FEEDBACK_ON_MATCH`) *before* any search runs.
2. **Stage 2 (Bounded Native LLM Tool-Calling Loop, `max_steps = 4`):** Handles `ASK_FOR_MATCHES` and `GENERAL_QUESTION` while **injecting `user_id`, compiled dealbreakers, and already-sent job IDs server-side** so the LLM can *never* relax a hard dealbreaker.

```mermaid
flowchart TD
    MSG["Incoming User Message\n(Telegram Webhook or /v1/* API)"]
    DEDUP["Redis SETNX tg:dedup:{update_id}\n(24h TTL — stops cold-start retries)"]
    CLF["Stage 1: Multi-Intent Classifier\n(max 4 actions + confidence)"]
    CLARIFY["CLARIFY State\n(Show inline buttons for last 3 roles)"]

    subgraph MUT["Deterministic Priority State Mutations"]
        U1["1. UPLOAD_RESUME\n(PDF validate -> fact_ledger)"]
        U2["2. UPDATE_PREFERENCE\n(scalar/set ADD|REMOVE|REPLACE + conflict check)"]
        U3["3. FEEDBACK_ON_MATCH\n(record telegram/mcp sentiment)"]
    end

    subgraph QA["Stage 2: Bounded Tool Loop (max_steps = 4)"]
        LOOP["Native tools=[...] Loop"]
        INJ["Server-Side Injection\n• user_id\n• CompiledDealbreakers\n• sent_matches exclude_job_ids"]
        PORT["SearchBackend Protocol\n(HttpJobRadarClient OR FixtureSearchBackend)"]
    end

    MSG --> DEDUP --> CLF
    CLF -- "confidence < 0.70 or\nambiguous 'skip that'" --> CLARIFY
    CLF -- "Valid intents" --> U1 --> U2 --> U3 --> LOOP
    LOOP --> INJ --> PORT --> LOOP
```

---

## 2. Typed `scalar` vs `set` Memory (Why Simple Key-Value Stores Break)

**The Classic Bug (Key-Collision Wipes):**
Suppose a user says:
1. *"Remote India"* → stored as `locations = "remote_in"`
2. Next week: *"open to Bengaluru too"* → a naive key-value store overwrites `locations = "bengaluru_in"`, **silently deleting `remote_in`!**

**Our Solution (`agent.preference_facts` + `career_agent/memory/preference_store.py`):**
Every preference fact has a `cardinality` (`scalar` vs `set`), an `item_norm`, and a non-destructive `status` (`active` vs `superseded` with `superseded_by_fact_id` audit trail):

```text
SCALAR KEY (e.g., min_salary_usd): item_norm = '__scalar__'
  Turn 1: "min salary $150k"  ──► [ACTIVE]     min_salary_usd = 150000
  Turn 2: "min salary $180k"  ──► [SUPERSEDED] min_salary_usd = 150000 (superseded_by -> new_id)
                                  [ACTIVE]     min_salary_usd = 180000

SET KEY (e.g., allowed_location, excluded_industry): item_norm = normalized slug
  Turn 1: "no fintech"          ──► ADD     [ACTIVE] fintech
  Turn 2: "no crypto"           ──► ADD     [ACTIVE] fintech, [ACTIVE] crypto   (sibling preserved!)
  Turn 3: "fintech is fine now" ──► REMOVE  [SUPERSEDED] fintech, [ACTIVE] crypto
  Turn 4: "actually remote only"──► REPLACE [SUPERSEDED] all prior locations, [ACTIVE] remote_in
```

And right after every mutation, `detect_cross_key_conflicts()` checks for contradictions (like `workplace_mode = remote_only` + `allowed_location = bengaluru_in`) and triggers a clarification prompt instead of silently corrupting search filters.

---

## 3. The `fact_ledger` Contract (Anti-Hallucination Bridge to `career-mcp`)

When a user uploads a PDF resume:
1. `bot/pdf_parser.py` enforces **4 hard gates**: `<= 20 MB`, `%PDF-` magic header, `<= 10` pages, and `>= 150` chars/page (cleanly rejecting scanned/bitmap PDFs).
2. `memory/profile_store.py` assigns **immutable IDs** (`exp_0.b_0`, `proj_0.b_0`, `edu_0`) and extracts deterministic allowlists (`entities`, `skills`, `metrics`).
3. Later, when `career-mcp` runs `tailor_resume_diff`, its Python verifier checks every suggested resume edit against this exact `fact_ledger` so the LLM can never invent `"cut latency by 45%"` or inject `"Kubernetes"` if you don't have it.

---

## 4. Upstash Redis Free-Tier Budget (Why Only 4 Keys + Postgres `job_queue`)

Upstash Free gives **500,000 commands/month**. A Celery/RQ worker polling Redis every second burns **~2.6M commands/month** while idle!
So we put scheduled retries in PostgreSQL (`agent.job_queue`) drained every 6h by GitHub Actions, and restrict Redis to **4 short-TTL keys (~5–10 commands per message)**:

| Key Pattern | TTL | Purpose |
| :--- | :--- | :--- |
| `tg:dedup:{update_id}` | 24h | Prevents duplicate processing when Telegram retries during Render cold starts |
| `ctx:{user_id}:state` | 2h | `IDLE \| AWAITING_RESUME_CONFIRM \| CLARIFY` |
| `ctx:{user_id}:msg:{msg_id}` | 2h | Maps shown Telegram message ID -> `[job_id, ...]` for `#2` / reply feedback |
| `ctx:{user_id}:turns` | 2h | Capped ring buffer of the last 6 conversation turns |

---

## 5. Two-Tier Eval Harness & Why Krippendorff's α?

Running live LLM judges on every pull request is slow, expensive, flaky, and breaks on fork PRs without API keys. So we split evals into two tiers:

- **Tier 1 (`evals/test_ci_deterministic.py`):** 16 deterministic tests using `FixtureSearchBackend` + `InMemoryAgentRepository`. Costs **$0**, runs in **`<1s`**, gates every PR.
- **Tier 2 (`evals/run_live.py`):** Runs `evals/golden_live.json` **3 times** and computes **Krippendorff's α** (`>= 0.80` target) alongside raw unanimous 3-of-3 agreement. Unlike Cohen's κ (only 2 raters) or Fleiss' κ (breaks on missing/malformed LLM outputs), Krippendorff's α handles any number of runs and missing values cleanly.

### Repo File Map
- [`migrations/001_init_agent.sql`](./migrations/001_init_agent.sql) — 8 isolated `agent.*` tables + partial unique indexes
- [`career_agent/memory/`](./career_agent/memory) — `profile_store.py` (`fact_ledger`), `preference_store.py` (`scalar`/`set` reducer), `redis_ctx.py`
- [`career_agent/ports/`](./career_agent/ports) — `SearchBackend` Protocol, `HttpJobRadarClient` (45s timeout + 502/503 retry), `FixtureSearchBackend`
- [`career_agent/router/`](./career_agent/router) — Stage 1 `classifier.py` & `dispatcher.py`
- [`career_agent/agent/`](./career_agent/agent) — Stage 2 `tools.py` (server-side dealbreaker injection) & `qa_loop.py` (`max_steps=4`)
- [`career_agent/bot/`](./career_agent/bot) — `aiogram` v3 handlers, `<=64B` callbacks, PDF validator
- [`career_agent/api/`](./career_agent/api) — `/v1/*` routes for `career-mcp`, `/internal/jobs/drain`, constant-time auth
- [`evals/`](./evals) — 16 Tier-1 CI tests + Tier-2 Krippendorff's α runner

### Recommended Videos (Tool Calling & Agents)
- **Quick intro (5 min):** [What is Tool Calling? Connecting LLMs to Your Data — IBM Technology](https://www.youtube.com/watch?v=h8gMhXYAv1k)
- **Deep dive (31 min):** [LLM Function Calling - AI Tools Deep Dive — Adam Lucek](https://www.youtube.com/watch?v=gMeTK6zzaO4)
- **Bridge to Repo 3 (`career-mcp`, 23 min):** [Tool Calling VS MCP in AI Agents — Piyush Garg](https://www.youtube.com/watch?v=TlIOk8VuEBU)
