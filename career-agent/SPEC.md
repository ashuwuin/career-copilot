# `career-agent` — Technical Specification

> Standalone, company-agnostic conversational career agent with versioned cross-session memory, hybrid deterministic routing + bounded native LLM tool calling, and a two-tier automated evaluation harness.

---

## 1. Purpose & Problem Solved

Job seekers rarely interact with a rigid search form cleanly: in a single message they upload a new resume, add or retract constraints (*"open to Bengaluru too"*, *"no fintech"*), ask for roles, and react to previous suggestions. Stateless LLM chat wrappers forget constraints across sessions, silently drop partial updates, or leak excluded industries/companies when generating answers.

`career-agent` solves this by combining:
1. **Hybrid Control Flow:** A lightweight deterministic **multi-intent ordered router** handles state mutations (resume uploads, preference updates, match feedback) in a strict priority order, while an **explicit bounded native LLM tool-calling (`tools=[...]`) loop** handles interactive match discovery and Q&A with server-enforced dealbreakers.
2. **Versioned Cross-Session Memory:** Typed `scalar` vs. `set` preference facts (`ADD | REMOVE | REPLACE`) with non-destructive supersession history in PostgreSQL, paired with short-term conversational state in Redis.
3. **Standalone Composability:** Integrates with `job-radar` (Repo 1) strictly through a typed `SearchBackend` Protocol (`http` or `fixture` mode) and exposes an authenticated `/v1/*` REST API for `career-mcp` (Repo 3), allowing `career-agent` to be developed, tested, and deployed completely independently.

---

## 2. Tech Stack & Repository Layout

- **Language & Runtime:** Python 3.12, `uv`
- **Web & Bot Framework:** FastAPI, Pydantic v2, `aiogram` v3 (webhook in production, long polling in local dev), `httpx`
- **PDF Extraction:** `pdfplumber` (MIT) or `pymupdf4llm` (AGPL-3.0; avoid if permissive licensing is required)
- **Datastores:** PostgreSQL 17 (`agent.*` schema or isolated database), Upstash Redis (free tier: 500k commands/month, 250 MB)
- **Testing & Evals:** `pytest`, `pytest-asyncio`, `ruff`, `mypy`, `krippendorff`
- **Packaging:** Multi-stage non-root `Dockerfile` (`uv sync --frozen --no-dev`), `docker-compose.yml`, GitHub Actions CI

```text
career-agent/
├── career_agent/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app (/telegram/webhook, /v1/*, /internal/*, /healthz)
│   ├── config.py                # Pydantic settings (SEARCH_BACKEND=fixture|http, keys, TTLs)
│   ├── bot/
│   │   ├── handlers.py          # aiogram v3 commands (/start, /profile, /prefs, /matches, /token)
│   │   ├── callbacks.py         # Compact inline keyboard callbacks (<= 64 bytes)
│   │   └── pdf_parser.py        # Size/magic-byte/page validation + structured extraction
│   ├── router/
│   │   ├── classifier.py        # Multi-intent ordered action extractor + CLARIFY fallback
│   │   └── dispatcher.py        # Deterministic priority executor
│   ├── agent/
│   │   ├── tools.py             # Native LLM tools=[...] schemas + server-side user/dealbreaker injection
│   │   └── qa_loop.py           # Bounded native tool-calling loop (max_steps=4)
│   ├── memory/
│   │   ├── profile_store.py     # candidate_profiles + deterministic fact_ledger generator
│   │   ├── preference_store.py  # scalar/set ADD|REMOVE|REPLACE reducer + conflict detector
│   │   └── redis_ctx.py         # Short-term turn, dedup, and message->job_ids bindings
│   ├── ports/
│   │   ├── search.py            # SearchBackend Protocol + typed DTOs
│   │   ├── http_radar.py        # HttpJobRadarClient (Bearer SERVICE_API_KEY)
│   │   └── fixture_radar.py     # FixtureSearchBackend (standalone CI & local quickstart)
│   ├── api/
│   │   ├── auth.py              # hmac.compare_digest service key check + PAT verification
│   │   ├── v1_routes.py         # /v1/auth/verify-pat, /v1/users/{id}/*
│   │   └── internal_routes.py   # /internal/jobs/drain (scheduled digests & retries)
│   └── db/
│       ├── models.py
│       └── repository.py
├── evals/
│   ├── fixtures/                # Recorded LLM responses, sample PDFs, job fixtures
│   ├── test_ci_deterministic.py # 15+ PR-gated deterministic evals ($0, no external services)
│   ├── golden_live.json         # 5 live-LLM golden scenarios (expandable to 40-50 in v2)
│   └── run_live.py              # 3-run Krippendorff's alpha + eval_runs persistence
├── migrations/
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── SPEC.md
└── README.md
```

---

## 3. Owned Database Schema (`agent.*`) & Redis Keys

`career-agent` owns its own isolated schema (`agent.*`) or database. It holds **no cross-database foreign keys** to `job-radar`'s `radar.jobs` table; job references store `job_id UUID` alongside a lightweight `job_snapshot JSONB`.

### 3.1 PostgreSQL Tables (`agent.*`)

- **`agent.users`**
  - `id UUID PRIMARY KEY`
  - `telegram_user_id BIGINT UNIQUE NULL` *(nullable so MCP-only users can exist)*
  - `telegram_chat_id BIGINT NULL`
  - `digest_enabled BOOLEAN NOT NULL DEFAULT false` *(application enforces `true` only when `telegram_chat_id IS NOT NULL`)*
  - `timezone TEXT NOT NULL DEFAULT 'UTC'`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`agent.user_auth_identities`** *(canonical identity & PAT mapping across Telegram and MCP)*
  - `id UUID PRIMARY KEY`
  - `user_id UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE`
  - `provider TEXT NOT NULL CHECK (provider IN ('pat', 'telegram', 'oauth'))`
  - `external_subject TEXT`
  - `token_hash TEXT UNIQUE` *(SHA-256 of issued Bearer PAT; raw token shown once via `/token`)*
  - `scopes TEXT[] NOT NULL DEFAULT '{read,write}'`
  - `expires_at TIMESTAMPTZ`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`agent.candidate_profiles`**
  - `id UUID PRIMARY KEY`
  - `user_id UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE`
  - `version INT NOT NULL`
  - `raw_resume_text TEXT NOT NULL`
  - `structured_json JSONB NOT NULL` *(contains `experiences[]`, `projects[]`, `education[]`, and deterministic `fact_ledger`)*
  - `is_active BOOLEAN NOT NULL DEFAULT false`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`
  - Partial unique index: `CREATE UNIQUE INDEX uq_active_profile_per_user ON agent.candidate_profiles(user_id) WHERE is_active = true;`

  **`structured_json.fact_ledger` Contract (consumed by `career-mcp` zero-fabrication verifier):**
  ```json
  {
    "experiences": [
      {
        "id": "exp_0",
        "company": "Acme Cloud",
        "title": "Senior Backend Engineer",
        "start_date": "2022-03",
        "end_date": "present",
        "bullets": [
          {"fact_id": "exp_0.b_0", "text": "Cut p99 search latency by 42% using Postgres partial indexes."}
        ]
      }
    ],
    "projects": [
      {
        "id": "proj_0",
        "name": "Vector Ranker",
        "bullets": [{"fact_id": "proj_0.b_0", "text": "Built hybrid RRF ranker in Python 3.12."}]
      }
    ],
    "education": [
      {"fact_id": "edu_0", "institution": "State University", "degree": "B.S. CS", "dates": "2016-2020"}
    ],
    "fact_ledger": {
      "fact_by_id": {
        "exp_0.b_0": "Cut p99 search latency by 42% using Postgres partial indexes.",
        "proj_0.b_0": "Built hybrid RRF ranker in Python 3.12.",
        "edu_0": "B.S. CS, State University (2016-2020)"
      },
      "entities": ["Acme Cloud", "Senior Backend Engineer", "State University", "2022-03"],
      "skills": ["Python", "Postgres", "Vector Ranker"],
      "metrics": ["42%", "p99"]
    }
  }
  ```

- **`agent.preference_facts`** *(Typed Scalar/Set Supersession Model)*
  - `id UUID PRIMARY KEY`
  - `user_id UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE`
  - `category TEXT NOT NULL CHECK (category IN ('goal', 'dealbreaker', 'constraint'))`
  - `cardinality TEXT NOT NULL CHECK (cardinality IN ('scalar', 'set'))`
  - `key TEXT NOT NULL` *(e.g. `workplace_mode`, `min_salary_usd`, `allowed_location`, `excluded_industry`, `excluded_company`, `target_role`)*
  - `item_norm TEXT NOT NULL` *(`'__scalar__'` for scalar keys; normalized slug like `'bengaluru_in'` or `'fintech'` for set keys)*
  - `value_json JSONB NOT NULL`
  - `confidence FLOAT NOT NULL`
  - `source_message_id TEXT`
  - `status TEXT NOT NULL CHECK (status IN ('active', 'superseded')) DEFAULT 'active'`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`
  - `superseded_at TIMESTAMPTZ NULL`
  - `superseded_by_fact_id UUID NULL REFERENCES agent.preference_facts(id)`
  - Partial unique index: `CREATE UNIQUE INDEX uq_active_pref_fact ON agent.preference_facts(user_id, category, key, item_norm) WHERE status = 'active';`

  **Why this prevents key-collision wipes:**
  - *Scalar keys* (`workplace_mode`, `min_salary_usd`, `target_seniority`, `max_yoe`): `REPLACE` supersedes the previous active row (`status='superseded', superseded_at=now(), superseded_by_fact_id=new_id`) and inserts the new value.
  - *Set keys* (`allowed_location`, `excluded_industry`, `excluded_company`, `required_skill`, `target_role`): LLM extracts explicit operations `{op: "ADD" | "REMOVE" | "REPLACE", key, items[]}`.
    - *"open to Bengaluru too"* -> `ADD` inserts `allowed_location:bengaluru_in` alongside existing active `remote_in` without touching `remote_in`.
    - *"no crypto"* after *"no fintech"* -> `ADD` inserts `excluded_industry:crypto` alongside `fintech`.
    - *"fintech is fine now"* -> `REMOVE` supersedes only `excluded_industry:fintech`.
    - *"actually remote only"* -> `REPLACE` supersedes all prior `allowed_location` rows and inserts `remote_in`.
  - A deterministic Python consistency check detects cross-key contradictions (e.g., `workplace_mode = remote_only` combined with onsite-only locations) and triggers a clarification prompt instead of silently corrupting state.

- **`agent.sent_matches`**
  - `id UUID PRIMARY KEY`
  - `user_id UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE`
  - `job_id UUID NOT NULL`
  - `job_snapshot JSONB NOT NULL` *(title, company_name, url, location, salary_summary)*
  - `telegram_message_id BIGINT`
  - `rank INT NOT NULL`
  - `match_run_id UUID NOT NULL`
  - `fit_reasons JSONB NOT NULL DEFAULT '[]'`
  - `sent_at TIMESTAMPTZ NOT NULL DEFAULT now()`
  - `UNIQUE (user_id, job_id)`

- **`agent.match_feedback`**
  - `id UUID PRIMARY KEY`
  - `user_id UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE`
  - `job_id UUID NOT NULL`
  - `source TEXT NOT NULL CHECK (source IN ('telegram', 'mcp'))`
  - `sentiment TEXT NOT NULL CHECK (sentiment IN ('up', 'down'))`
  - `reason_code TEXT`
  - `notes TEXT`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`agent.eval_runs`**
  - `id UUID PRIMARY KEY`
  - `git_sha TEXT NOT NULL`
  - `tier TEXT NOT NULL CHECK (tier IN ('mock', 'live'))`
  - `metrics_json JSONB NOT NULL`
  - `krippendorff_alpha FLOAT`
  - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`agent.job_queue`** *(replaces Celery/Redis polling loops to preserve Upstash 500k/mo command quota)*
  - `id UUID PRIMARY KEY`
  - `task_type TEXT NOT NULL`
  - `payload JSONB NOT NULL`
  - `status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'failed'))`
  - `run_after TIMESTAMPTZ NOT NULL DEFAULT now()`
  - `locked_at TIMESTAMPTZ`

### 3.2 Redis Keys (Upstash Free Tier)

Redis is used **strictly** for idempotency and short-term conversational state (~5–10 commands per user message, keeping usage well below Upstash's 500,000 commands/month cap):
- `tg:dedup:{update_id}` (TTL `24h`) — prevents duplicate processing when Telegram retries after cold starts.
- `ctx:{user_id}:state` (TTL `2h`) — `IDLE | AWAITING_RESUME_CONFIRM | CLARIFY`.
- `ctx:{user_id}:msg:{telegram_message_id}` (TTL `2h`) — ordered `[job_id, ...]` list for replies (`#2` or `reply_to_message_id`). Falls back to `agent.sent_matches` in Postgres if expired.
- `ctx:{user_id}:turns` (TTL `2h`) — capped ring buffer of the last 6 conversation turns.

---

## 4. Agent & Bot Architecture

### 4.1 Telegram Funnel & Webhook Resilience
- **Primary User Funnel:** Users onboard and interact via Telegram (`/start`, PDF resume upload, `/profile`, `/prefs`, `/matches`, `/token` to mint a Bearer PAT for MCP clients, plus inline feedback buttons `fb:<short_id>:up|down|why` respecting Telegram's 64-byte `callback_data` cap).
- **Webhook Lifecycle (`POST /telegram/webhook`):**
  1. Verify `X-Telegram-Bot-Api-Secret-Token` via `hmac.compare_digest`.
  2. Check `SETNX tg:dedup:{update_id}` (return `200 OK` immediately if already seen).
  3. Record task state and enqueue processing in FastAPI `BackgroundTasks` / `asyncio.create_task` while awake.
  4. Return HTTP `200 OK` in `< 1s` so Telegram does not time out and accumulate `pending_update_count` retries.
  5. Local development uses `aiogram` long polling (`getUpdates`) with no public HTTPS tunnel required.
- **PDF Resume Ingestion:**
  - Enforce Telegram `getFile` 20 MB cap, `%PDF-` magic bytes, and `<= 10` pages.
  - Extract Markdown/text via `pdfplumber` (or `pymupdf4llm`). If extracted text `< 150` chars/page or high CID-garbage ratio (likely scanned/bitmap PDF), reject cleanly in MVP with instructions to upload a text-selectable PDF.
  - Parse into `structured_json` + `fact_ledger` and reply with a concise summary + inline `[Confirm & Save]` / `[Discard]` buttons before setting `is_active = true`.

### 4.2 Hybrid Control Flow: Deterministic Router + Native LLM Tool-Calling Loop

1. **Stage 1 — Multi-Intent Ordered Router:**
   - Incoming messages pass through a lightweight structured classifier emitting `actions: list[ClassifiedAction]` (max 4 actions) + `confidence`.
   - If `confidence < 0.70` or a match reference (`"skip that"`) lacks both `#N` and `reply_to_message_id`, transition to `CLARIFY` and return inline buttons for the last 3 shown roles.
   - Otherwise, Python executes state-mutating actions in strict deterministic order:
     `UPLOAD_RESUME -> UPDATE_PREFERENCE -> FEEDBACK_ON_MATCH -> ASK_FOR_MATCHES -> GENERAL_QUESTION`
   - Ordering guarantees that a compound message (*"Here's my new resume, also no fintech roles and show me matches"*) commits the new profile and `excluded_industry:fintech` dealbreaker **before** searching.

2. **Stage 2 — Bounded Native LLM Tool-Calling Loop (`tools=[...]`) for Match/Q&A:**
   - Once deterministic state mutations complete, `ASK_FOR_MATCHES` and `GENERAL_QUESTION` enter a **bounded native LLM tool-calling loop** (`max_steps = 4`) using provider function calling (`tools=[...]`) rather than an unbounded agent loop:
     - `search_opportunities(query, limit=10)` -> calls `SearchBackend.search()`, **injecting `user_id`'s active `preference_facts` dealbreakers and `sent_matches` exclusions server-side** (the LLM cannot relax or omit hard dealbreakers).
     - `get_job_details(job_id)` -> calls `SearchBackend.get_job()`.
     - `explain_job_fit(job_id)` -> calls `SearchBackend.explain()` grounded against active `candidate_profiles.structured_json`.
     - `get_active_profile_and_prefs()` -> returns verified `fact_ledger` summary and active preferences.
   - If the loop hits `max_steps = 4` without a final text response, Python synthesizes a safe summary from collected tool results or asks a clarifying question.

### 4.3 Proactive Daily Digest
- `POST /internal/jobs/drain` (triggered every 6h by GitHub Actions cron with `Authorization: Bearer <SERVICE_API_KEY>`) retries stale `job_queue` rows and runs the daily digest for `digest_enabled = true` users:
  1. Compile active `preference_facts` dealbreakers + `sent_matches` `exclude_job_ids`.
  2. Call `SearchBackend.search()` + `explain()`.
  3. Send top 1–3 matches above score threshold to Telegram (or 0 silently if none qualify) and insert `agent.sent_matches`.

---

## 5. `SearchBackend` Protocol & `/v1/*` Service API

### 5.1 `SearchBackend` Protocol (`career_agent/ports/search.py`)
```python
class SearchBackend(Protocol):
    async def search(
        self,
        query: str,
        dealbreakers: CompiledDealbreakers,
        exclude_job_ids: list[UUID],
        limit: int = 20,
    ) -> SearchResponse: ...

    async def get_job(self, job_id: UUID) -> JobDetail: ...

    async def explain(
        self,
        job_ids: list[UUID],
        profile_summary: dict[str, Any],
        preference_summary: dict[str, Any],
    ) -> ExplainResponse: ...
```
- `SEARCH_BACKEND=http`: `HttpJobRadarClient` calls `job-radar` (`POST /v1/search`, `GET /v1/jobs/{job_id}`, `POST /v1/explain`) with `Authorization: Bearer <SERVICE_API_KEY>`, `45s` timeout, and 1 retry on `502/503` (absorbing Render Free cold starts).
- `SEARCH_BACKEND=fixture`: `FixtureSearchBackend` queries local JSON fixtures with deterministic Python dealbreaker filtering so CI and local quickstart run with zero external dependencies.

### 5.2 Authenticated REST API (consumed by `career-mcp` & Cron)
All `/v1/*` and `/internal/*` routes require `Authorization: Bearer <SERVICE_API_KEY>` validated via `hmac.compare_digest`.

| Endpoint | Purpose |
| :--- | :--- |
| `GET /healthz` | Shallow health check (`SELECT 1` + Redis `PING`) returning `200 OK` |
| `POST /v1/auth/verify-pat` | Hashes Bearer PAT, checks `user_auth_identities` + expiry, returns `{user_id, scopes}` |
| `GET /v1/users/{id}/profile` | Returns active `candidate_profiles.structured_json` (including `fact_ledger`) |
| `GET /v1/users/{id}/preferences` | Returns active `scalar`/`set` `preference_facts` + compiled `dealbreakers` payload |
| `POST /v1/users/{id}/preferences` | Applies `ADD\|REMOVE\|REPLACE` preference update + conflict check, returns diff |
| `GET /v1/users/{id}/matches` | Returns latest `sent_matches` + `match_feedback` |
| `POST /v1/users/{id}/feedback` | Persists `match_feedback` (`source='mcp'\|'telegram'`) |
| `POST /internal/jobs/drain` | Drains `job_queue` retries and executes proactive daily digest |

---

## 6. Two-Tier Automated Evaluation Harness

Running 40–50 live LLM evaluations × 3 judge repetitions on every pull request (~200+ API calls/PR) is slow, costly, rate-limit flaky, and blocked on fork PRs without secrets. `career-agent` splits evaluations into two tiers:

1. **Tier 1 — PR Gate (`evals/test_ci_deterministic.py`, 15+ cases, $0, `< 5s`):**
   - Uses `FixtureSearchBackend` + recorded/mocked LLM outputs to deterministically assert:
     - Multi-intent ordering (`UPLOAD_RESUME` + `UPDATE_PREFERENCE` before `ASK_FOR_MATCHES`)
     - `CLARIFY` fallback on low-confidence or ambiguous match replies
     - `scalar` overwrite vs. `set` `ADD / REMOVE / REPLACE` supersession + conflict detection
     - `0%` dealbreaker leak invariant (`excluded_industry`, `excluded_company`, `min_salary_usd` injected server-side into tool calls)
     - `fact_ledger` deterministic ID generation and invalid/scanned/oversized PDF rejection
     - `/v1/*` auth rejection and PAT verification
2. **Tier 2 — Live Golden Suite (`evals/run_live.py`, 5 scenarios in MVP -> 40–50 in `v2`):**
   - Runs on schedule / `main` merge / manual workflow dispatch against live LLMs.
   - Evaluates router accuracy (`>= 95%`), memory supersession accuracy, dealbreaker leak (`0%`), and explanation faithfulness **across 3 repeated judge runs**.
   - **Stability Metric:** Uses **Krippendorff's α** (`>= 0.80`) rather than Cohen's κ (limited to 2 raters) or Fleiss' κ alone (breaks on malformed/missing LLM outputs and suffers the Kappa paradox under skewed binary pass rates), reported alongside raw unanimous-3-of-3 agreement. Results persist to `agent.eval_runs`.

### `v1` Baseline (4-Day MVP) vs. `v2` Improved Roadmap

| Dimension | `v1` Baseline (Day 2 / Day 4 MVP) | `v2` Improved Roadmap |
| :--- | :--- | :--- |
| **Eval Suite Coverage** | 15 deterministic CI tests + 5 live-LLM golden cases (`eval_runs` tracked) | 40–50 live golden scenarios with multi-turn drift & adversarial prompt injection tests |
| **PDF Ingestion** | Digital text PDFs via `pdfplumber` / `pymupdf4llm` (`<= 20 MB`, `<= 10` pages); clean rejection on scans | Rasterize + vision-LLM OCR fallback (capped at 4 pages) for scanned/image-only resumes |
| **Inspection UI** | Telegram `/profile`, `/prefs`, `/matches` commands + `/token` | Read-only `/inspector` web UI with one-time magic-link -> `HttpOnly` session cookie |
| **Preference Inference** | Explicit natural-language preference updates (`ADD \| REMOVE \| REPLACE`) | Confidence-weighted preference proposals inferred from repeated `match_feedback` patterns |
| **Background Execution** | Render Free `BackgroundTasks` + GitHub Actions 6h cron hitting `/internal/jobs/drain` | Dedicated always-on worker draining `agent.job_queue` via `FOR UPDATE SKIP LOCKED` |

---

## 7. Sprint Deliverables & Verification

- **Day 2 Deliverables (~8–9h):**
  - `agent.*` SQL migrations + Redis context module.
  - `SearchBackend` Protocol + `HttpJobRadarClient` + `FixtureSearchBackend`.
  - `aiogram` v3 bot (`/telegram/webhook` + local long-polling), PDF parser -> `fact_ledger` w/ `[Confirm]`/`[Discard]`, multi-intent ordered router, `preference_facts` `ADD|REMOVE|REPLACE` store, bounded native tool-calling Q&A/match loop, and `/profile`, `/prefs`, `/matches`, `/token`.
  - `/v1/*` REST API + `/internal/jobs/drain` + `/healthz`.
  - 15 deterministic CI tests passing in `pytest` (`SEARCH_BACKEND=fixture`).
  - Live v0.1 deploy on **Neon Free + Upstash Free + Render Free** with verified Telegram webhook and live HTTP call to `job-radar`.
- **Day 4 Deliverables:**
  - GitHub Actions 6h `cron.yml` hitting `/internal/jobs/drain`, live execution of the 5-scenario Krippendorff's α suite, 2–5 peer validation sessions capturing real `match_feedback`, 1–2 GitHub Issues + regression tests, and production `README.md` (Mermaid router/memory diagram, `scalar`/`set` supersession example, `SEARCH_BACKEND=fixture` 5-minute quickstart, `/v1/*` contract, and observed CI/eval metrics).
