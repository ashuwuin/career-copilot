# `career-mcp` — Technical Specification

**Role in System:** Stateless Streamable-HTTP Model Context Protocol (MCP) gateway exposing hybrid opportunity search, cross-session user preferences/feedback, and zero-fabrication resume tailoring to AI coding and chat clients.  
**Repo Boundary:** Standalone GitHub repository (`career-mcp`) composing `job-radar` and `career-agent` strictly over authenticated HTTP APIs (or deterministic in-memory fixtures in standalone CI/quickstart mode). Owns **zero** database tables or Redis keys in v1.

---

## 1. Purpose & Problem Solved

AI-native developers and job seekers increasingly work inside coding and chat hosts (Cursor, Claude Desktop, ChatGPT) rather than switching back to standalone web forms or chat bots to inspect job matches or tailor resumes. Exposing a career search and memory system to these clients introduces three concrete engineering problems:

1. **Client Protocol & Auth Fragmentation:** Remote MCP clients have converged on Streamable HTTP (`/mcp`), yet authentication capabilities vary widely across hosts (Cursor supports Bearer headers and OAuth; native Claude Custom Connectors and ChatGPT Developer Mode enforce OAuth 2.1 + PKCE + RFC 9728 + Dynamic Client Registration, whereas `npx mcp-remote` bridges static Bearer headers locally).
2. **Hallucinated Resume Claims:** Naive LLM resume-tailoring prompts routinely fabricate metrics (`"reduced latency by 40%"`) or inject unowned keywords from a job description into candidate bullets.
3. **Cross-Service Coupling & Cold-Start Cascades:** An MCP gateway composing separate search and memory services must avoid duplicating database schemas, leaking `user_id` parameters to untrusted LLM tool arguments, or triggering sequential cold-start timeouts across free-tier PaaS containers.

`career-mcp` solves these with a stateless `FastMCP` Streamable-HTTP gateway, strict server-side `user_id` binding via scoped Personal Access Tokens (PATs), typed HTTP/Fixture ports for standalone testability, and a deterministic post-generation claim verifier that blocks ungrounded edits before they ever reach the user.

---

## 2. Repository Layout & Tech Stack

### Stack
- **Language & Packaging:** Python 3.12, `uv` (multi-stage non-root Docker build with `uv sync --frozen --no-dev`)
- **Web & MCP Framework:** FastAPI + official `mcp` Python SDK (`FastMCP(..., stateless_http=True, json_response=True)` mounted at `/mcp`)
- **HTTP Client & Validation:** `httpx.AsyncClient` (connection pooling, explicit timeouts, bounded retries), `pydantic` v2
- **LLM Client (for `tailor_resume_diff`):** Structured JSON-mode LLM client (configurable provider/model via env)
- **Observability:** Structured JSON logs (`request_id`, `user_id_hash`, `tool_name`, `upstream_latency_ms`, `status`)
- **Quality & CI:** `ruff`, `mypy`, `pytest`, `pytest-asyncio`, GitHub Actions

### Directory Layout
```text
career-mcp/
├── src/
│   └── career_mcp/
│       ├── __init__.py
│       ├── config.py              # Pydantic Settings (MCP_BACKEND=http|fixture, URLs, keys)
│       ├── ports/
│       │   ├── radar.py           # RadarPort Protocol + HttpRadarClient + FixtureRadarClient
│       │   └── agent.py           # AgentPort Protocol + HttpAgentClient + FixtureAgentClient
│       ├── auth/
│       │   └── pat.py             # Bearer PAT extraction, short LRU cache, user_id contextvar
│       ├── diff_verifier/
│       │   ├── generator.py       # Structured JSON diff + gaps[] LLM prompt/schema
│       │   ├── verifier.py        # Deterministic numeric/entity/citation guard
│       │   └── renderer.py        # Clean Markdown (.md) diff & gap formatter
│       ├── mcp/
│       │   ├── server.py          # FastMCP(stateless_http=True, json_response=True)
│       │   ├── resources.py       # career://profile, career://preferences, career://matches/latest
│       │   └── tools.py           # 5 MCP tools wired to auth context + ports
│       └── api/
│           └── app.py             # FastAPI lifespan, /mcp mount, /healthz, auth middleware
├── fixtures/
│   ├── profile.json               # Deterministic candidate profile + fact_ledger
│   ├── preferences.json           # Active scalar/set preference_facts + compiled dealbreakers
│   ├── jobs.json                  # Sample normalized job listings
│   └── matches.json               # Sample sent_matches + match_feedback
├── tests/
│   ├── test_mcp_streamable_http.py # End-to-end Streamable HTTP client tests + user_id isolation
│   ├── test_diff_verifier.py      # 5 deterministic zero-fabrication guard tests
│   └── test_ports_http.py         # Timeout, 502/503 retry, and auth-header contract tests
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── .github/workflows/ci.yml
├── CHANGELOG.md
├── LESSONS.md
├── README.md
└── SPEC.md
```

---

## 3. Typed Ports & Cross-Repo Contracts (`MCP_BACKEND=http|fixture`)

`career-mcp` never connects directly to `radar.*` or `agent.*` databases. All upstream calls pass through two Python `Protocol` interfaces selected at startup via `MCP_BACKEND`:
- `MCP_BACKEND=fixture`: Uses `FixtureRadarClient` and `FixtureAgentClient` backed by `fixtures/*.json` so `uv run pytest`, `docker compose up`, and local Cursor quickstarts run completely standalone without running `job-radar` or `career-agent`.
- `MCP_BACKEND=http`: Uses `HttpRadarClient` and `HttpAgentClient`, authenticating all upstream requests with `Authorization: Bearer <SERVICE_API_KEY>` (`JOB_RADAR_API_KEY` and `CAREER_AGENT_API_KEY` respectively).

### `RadarPort` (Upstream: `job-radar`)
- `search(query: str, filters: SearchFilters, limit: int = 20) -> SearchResponse` -> `POST /v1/search`
- `get_job(job_id: UUID) -> JobDetail` -> `GET /v1/jobs/{job_id}`
- `explain(job_ids: list[UUID], candidate_profile: dict, preference_summary: dict | None) -> ExplainResponse` -> `POST /v1/explain`

### `AgentPort` (Upstream: `career-agent`)
- `verify_pat(token: str) -> AuthenticatedUser` -> `POST /v1/auth/verify-pat` (returns `{user_id, scopes}`)
- `get_profile(user_id: UUID) -> CandidateProfile` -> `GET /v1/users/{id}/profile` (includes `fact_ledger`)
- `get_preferences(user_id: UUID) -> UserPreferences` -> `GET /v1/users/{id}/preferences` (active `scalar`/`set` facts + compiled `dealbreakers`)
- `update_preferences(user_id: UUID, instruction: str) -> PreferenceUpdateResult` -> `POST /v1/users/{id}/preferences`
- `get_matches(user_id: UUID) -> MatchList` -> `GET /v1/users/{id}/matches`
- `submit_feedback(user_id: UUID, job_id: UUID, sentiment: Literal["up", "down"], reason_code: str | None, notes: str | None) -> FeedbackRecord` -> `POST /v1/users/{id}/feedback` (persists `source="mcp"`)

---

## 4. Authentication & MCP Surface

### Authentication & Session Scoping
1. **Incoming Request Auth:** An ASGI/FastAPI middleware guarding `/mcp` extracts `Authorization: Bearer <pat>`. Missing or malformed headers return `HTTP 401 Unauthorized` before reaching MCP handlers.
2. **Server-Side `user_id` Binding:** `verify_pat` calls `AgentPort.verify_pat(token)` (with a short 30–60s in-memory TTL cache keyed by `sha256(token)` to avoid redundant round-trips across rapid consecutive MCP calls). The resolved `user_id` UUID and `scopes` are stored in a per-request `contextvars.ContextVar`.
3. **Zero Untrusted Tenant Parameters:** No MCP resource URI or tool signature accepts a `user_id` argument. Cross-tenant isolation is enforced solely from the verified Bearer PAT.

### Client Compatibility Matrix (v1 vs v2)

| AI Client | Transport | v1 Auth Mechanism | Status & Notes |
| :--- | :--- | :--- | :--- |
| **Cursor** | Streamable HTTP | `headers: {"Authorization": "Bearer ${env:CAREER_MCP_TOKEN}"}` in `mcp.json` | **Works natively in v1** |
| **Claude Desktop** (via config) | `stdio` bridge -> Streamable HTTP | `npx mcp-remote <url> --header "Authorization: Bearer ..."` | **Works in v1** (requires local Node 18+) |
| **Claude Custom Connectors UI** | Streamable HTTP | OAuth 2.1 + PKCE (`S256`) + RFC 9728 + DCR (RFC 7591) | **Deferred to v2** (Free tier capped at 1 connector) |
| **ChatGPT Custom Connectors** | Streamable HTTP | OAuth 2.1 + PKCE + DCR / CIMD (Developer Mode) | **Deferred to v2** (requires Plus+ plan) |

### MCP Server Configuration
```python
mcp = FastMCP("career-mcp", stateless_http=True, json_response=True)
```
Mounted inside FastAPI at `/mcp` using `mcp.session_manager.run()` in the FastAPI lifespan context manager. Stateless mode avoids session-affinity requirements across container restarts and PaaS cold starts.

### MCP Resources (Read-Only Context)
1. **`career://profile`** — Returns the authenticated user's active `candidate_profiles.structured_json`, including canonical `fact_id`s (`exp_0.b_1`, `proj_1.b_0`, `edu_0`) and summary metadata.
2. **`career://preferences`** — Returns active `preference_facts` partitioned into `scalar` (`workplace_mode`, `min_salary_usd`, `target_seniority`) and `set` (`allowed_location`, `excluded_industry`, `excluded_company`, `required_skill`, `target_role`) plus compiled Stage A dealbreakers.
3. **`career://matches/latest`** — Returns the user's most recent `sent_matches` and recorded `match_feedback`.

### MCP Tools (5 Core Tools)
1. **`search_opportunities(query: str, limit: int = 10, overrides: dict | None = None)`**
   - Fetches `AgentPort.get_preferences(user_id)` and translates active `dealbreakers` (`workplace_types`, `country_codes`, `min_salary_usd`, `excluded_industries`, `excluded_companies`) into `RadarPort.search(...)`. Optional `overrides` can narrow filters (e.g., `limit`, `workplace_types`) without silently relaxing hard dealbreakers unless explicitly requested.
2. **`explain_fit(job_id: str)`**
   - Concurrently fetches `AgentPort.get_profile(user_id)` and `AgentPort.get_preferences(user_id)` via `asyncio.gather`, then calls `RadarPort.explain([job_id], profile, prefs)` to return grounded fit reasons (with JD quotes), dealbreaker verification, and open questions.
3. **`update_preferences(instruction: str)`**
   - Delegates natural-language updates (e.g., `"open to Bengaluru too"`, `"exclude crypto"`) to `AgentPort.update_preferences(user_id, instruction)` (`ADD | REMOVE | REPLACE` + cross-key conflict check) and returns the before/after active preference summary.
4. **`submit_feedback(job_id: str, sentiment: Literal["up", "down"], reason_code: str | None = None, notes: str | None = None)`**
   - Calls `AgentPort.submit_feedback(...)` recording `source="mcp"` in `agent.match_feedback`, closing the cross-channel validation loop alongside Telegram inline buttons.
5. **`tailor_resume_diff(job_id: str)`**
   - Concurrently fetches `AgentPort.get_profile(user_id)` (including `fact_ledger`) and `RadarPort.get_job(job_id)` via `asyncio.gather`.
   - Generates a structured JSON diff, passes it through the programmatic zero-fabrication verifier (Section 5), and returns a clean Markdown (`.md`) diff + explicit `gaps[]` list. Never mutates `candidate_profiles` and never auto-submits applications.

---

## 5. Programmatic Zero-Fabrication Guard (`tailor_resume_diff`)

Prompt instructions alone do not prevent LLMs from inventing metrics or copying unowned skills from a job description. `tailor_resume_diff` enforces grounding programmatically in three steps:

1. **Canonical Input (`fact_ledger`):** Provided by `career-agent` inside `candidate_profiles.structured_json`:
   - `fact_by_id`: mapping from immutable IDs (`exp_0.b_0`, `proj_0.b_1`, `edu_0`) to canonical confirmed text.
   - `entities`: normalized allowlist of employers, schools, titles, and date ranges.
   - `skills`: normalized allowlist of technologies/tools present in the confirmed profile.
   - `metrics`: extracted quantitative tokens (numbers, percentages, currency amounts, durations, scales).
2. **Structured Diff Schema (No Unstructured Rewrites):** The LLM must return strict Pydantic-validated JSON:
   - `edits[]`: `{section, target_fact_id, original_text, suggested_text, grounded_fact_ids: list[str], change_type: Literal["rephrase", "reorder", "emphasize"], rationale}`
   - `gaps[]`: `{jd_requirement: str, status: Literal["missing", "partial"], nearest_fact_id: str | None, question_for_user: str}`
3. **Deterministic Python Verifier (Hard Gate):** Before rendering Markdown, `verifier.py` checks every entry in `edits[]`:
   - **Citation Check:** `grounded_fact_ids` is non-empty and every ID exists in `fact_ledger.fact_by_id`; `target_fact_id` matches `original_text`.
   - **Numeric/Metric Invariant:** Extract all numeric/quantitative tokens (`\d+(?:\.\d+)?%?`, currency `$...`, multipliers `2x`, durations) from `suggested_text`. Every extracted token must appear in the concatenated text of its `grounded_fact_ids[]` (blocks fabricated claims like `"cut p99 latency 45%"`).
   - **Entity & Skill Allowlist Check:** Extract proper nouns and technical skill tokens from `suggested_text` that were not already in `original_text`. Any newly introduced entity or technical skill must exist in `fact_ledger.entities` or `fact_ledger.skills` (blocks silently injecting JD keywords like `Kubernetes` or `Rust` when absent from the resume).
   - **Failure Handling:** If any edit fails verification, perform **at most 1** targeted retry passing the exact violation reason; if it fails again, **drop the edit** and emit a `gaps[]` item surfacing the JD requirement as a question for the user.
4. **Markdown Output (`renderer.py`):** Renders verified edits as a clean section-by-section Markdown diff (`- original` / `+ suggested` with `[fact_id]` citations) followed by `## Flagged Gaps (Do Not Fabricate)`.

---

## 6. Hosting Topology, Latency Safeguards & Operational Guardrails

### $0 Multi-Repo Deployment (Render Free) vs. $4–$6/mo VPS
- **$0 Tier (`career-mcp` on Render Free):**
  - **Shallow Health Check:** `GET /healthz` returns `{"status": "ok", "backend": "<http|fixture>"}` without calling `job-radar` or `career-agent`. An optional `GET /healthz?deep=true` probes both upstreams for manual debugging. This prevents Render's platform health probes from wake-cascading all 3 services and exhausting the shared **750 free instance-hours/month** workspace cap.
  - **No Keep-Alive Pings:** Never schedule 10-minute keep-alive pings across all 3 services (`3 × 720h = 2,160h` exhausts the 750h quota in ~10 days). Let idle services sleep after 15 minutes and run a single parallel pre-warm script (`curl` all 3 `/healthz` endpoints concurrently) before live testing sessions.
  - **Cold-Start Mitigation (`asyncio.gather` + Retries):** `HttpRadarClient` and `HttpAgentClient` use `httpx.Timeout(connect=5.0, read=45.0, write=10.0, pool=5.0)` with 1 retry (1s backoff) on `502`/`503` / connect timeout. Independent calls (`get_profile` + `get_preferences`, or `get_profile` + `get_job`) execute concurrently via `asyncio.gather` so waking sleeping services takes ~50s in parallel rather than ~120–150s serially.
- **$4–$6/mo Validation Escape Hatch (Single VPS Docker Compose):**
  - Deploying all 3 repo images (`job-radar`, `career-agent`, `career-mcp`) + Postgres/Redis on a single Hetzner/DigitalOcean VPS behind Caddy auto-TLS eliminates cold starts completely and keeps `career-mcp -> career-agent/job-radar` hops under `2ms` over internal Docker DNS.

---

## 7. 4-Day Sprint Deliverables & Verification Plan

### Day 3 Deliverables (`career-mcp` Build & Live Deploy, ~8–9h)
1. Scaffold `career-mcp` (`pyproject.toml`, `uv.lock`, multi-stage non-root `Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml`).
2. Implement `RadarPort` + `AgentPort` (`http` and `fixture` backends) and Bearer PAT middleware (`verify-pat` + `user_id` context binding).
3. Mount `FastMCP(stateless_http=True, json_response=True)` at `/mcp` with all 3 resources and 5 tools (`search_opportunities`, `explain_fit`, `update_preferences`, `submit_feedback`, `tailor_resume_diff`).
4. Implement deterministic `diff_verifier` + Markdown renderer.
5. **CI Verification (`pytest`):**
   - **Streamable HTTP integration tests:** Verify `HTTP 401` on missing/invalid PAT, cross-user `user_id` isolation across 2 fixture users, all 3 resources, and all 5 tools against `MCP_BACKEND=fixture`.
   - **5 Zero-Fabrication Verifier Tests:** Prove the guard catches and blocks (a) invented `%`/numeric metrics, (b) unowned skills copied from a JD, (c) hallucinated company/role entities, (d) missing/invalid `grounded_fact_ids`, and (e) clean pass + `gaps[]` downgrade on unverified retries.
   - **HTTP Port Tests:** Verify `Authorization: Bearer <SERVICE_API_KEY>` headers, `502`/`503` retry behavior, and shallow vs `?deep=true` `/healthz`.
6. Deploy `career-mcp` to Render Free and verify live end-to-end tool calls from **Cursor** (`~/.cursor/mcp.json`) and **Claude Desktop** (`npx mcp-remote`) against live `job-radar` and `career-agent`.

### Day 4 Deliverables (Cross-Repo E2E, Peer Loop & Repo Proof, ~7–8h)
1. Run parallel pre-warm and validate full cross-repo loop with 2–5 real peers using Cursor / Claude (`mcp-remote`) alongside Telegram, recording `match_feedback` rows with `source="mcp"`.
2. Log 1–2 real observed failure modes as GitHub Issues and add matching regression tests to `tests/`.
3. Finalize `README.md` (3-repo architecture diagram, 1-command `MCP_BACKEND=fixture` quickstart, Cursor & `mcp-remote` client snippets, client OAuth/PAT compatibility matrix, observed CI/verifier results, a real `tailor_resume_diff` flagged-gap example, and `v1` vs `v2` roadmap), `CHANGELOG.md`, and `LESSONS.md`.

---

## 8. `v2` Roadmap (Post-4-Day Sprint)

- **OAuth 2.1 + DCR Support:** Act as an OAuth 2.1 Resource Server (`/.well-known/oauth-protected-resource`) backed by an external DCR-capable IdP (or FastMCP OAuth Proxy) so users can connect natively via **Claude Custom Connectors UI** and **ChatGPT Developer Mode** without `npx mcp-remote`.
- **WeasyPrint PDF & Escaped `.tex` Export:** Add multi-stage runtime libraries (`libpango-1.0-0`, `libpangocairo-1.0-0`, `libpangoft2-1.0-0`, `libharfbuzz0b`, `libfontconfig1`, `libglib2.0-0`, `libgdk-pixbuf-2.0-0`, `shared-mime-info`, `fonts-dejavu-core`) for deterministic ATS-friendly HTML-to-PDF rendering plus optional Jinja2-escaped `.tex` source download.
- **Agent-Ready Discovery & Web Surface:** Add `/.well-known/mcp/server-card.json` (SEP-1649/SEP-2127 static metadata with `Access-Control-Allow-Origin: *`), `llms.txt`, and `Accept: text/markdown` content negotiation.
