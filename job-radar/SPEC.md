# `job-radar` — Technical Specification

> **Repository Role:** Standalone Open-Source Hybrid Opportunity Search Engine (Repo 1 of 3 in a 4-day multi-repo sprint; Day 1 primary deliverable). Works completely independently via Docker Compose or HTTP REST API, and serves downstream consumers (`career-agent` and `career-mcp`) strictly over authenticated HTTP.

---

## 1. Purpose & Problem Statement

Public job boards and Applicant Tracking System (ATS) feeds change continuously—roles open, mutate compensation or location rules, and silently close every day. Naive keyword search misses semantic matches (e.g., *"distributed systems"* vs *"high-throughput backend"*), while naive vector search suffers from two classic production failure modes:

1. **HNSW Overfiltering (Under-fetching):** Pre-`0.8.0` `pgvector` HNSW scans pull a fixed candidate pool (`hnsw.ef_search = 40`) *before* applying SQL `WHERE` filters, silently returning `0–3` rows instead of `LIMIT 20` on selective dealbreakers (e.g., `remote` + `salary_max_usd >= 160000` + `excluded_industries`).
2. **Stale Index & Unbounded Enrichment Cost:** Re-running an LLM and embedding model across thousands of unchanged job descriptions on every poll wastes API budget and triggers rate limits, while failing HTTP polls can accidentally deactivate active listings.

`job-radar` solves this with a single-purpose PostgreSQL 17 + `pgvector >= 0.8.0` search engine featuring deterministic ATS normalization, `sha256` change gating, safe soft-deletion (`consecutive_misses >= 2`), `hnsw.iterative_scan` + `FULL OUTER JOIN` Reciprocal Rank Fusion (RRF), and an on-demand grounded LLM explainer.

---

## 2. Repository Layout & Tech Stack

### Tech Stack
- **Language & Packaging:** Python 3.12, `uv` (`pyproject.toml`, `uv.lock`)
- **API & Validation:** FastAPI, Pydantic v2, `httpx` (async HTTP client with retry/backoff)
- **Database:** PostgreSQL 17 + `pgvector >= 0.8.0` (`psycopg` v3 async pool, SQL migrations)
- **Ingestion & Parsing:** Built-in `BaseSourceAdapter` implementations for Greenhouse & Lever (`html.unescape`, BeautifulSoup/lxml text extraction)
- **Enrichment & Embeddings:** OpenAI `gpt-4o-mini` (structured JSON extraction + Stage C explainer) and `text-embedding-3-small` (`dimensions=512`)
- **Ops & CI:** Multi-stage non-root `Dockerfile` (`uv sync --frozen --no-dev`), `docker-compose.yml` (`pgvector/pgvector:pg17` + `api`), GitHub Actions (`ruff`, `mypy`, `pytest`, Docker build, 6-hour ingest cron)

### Repository Layout
```text
job-radar/
├── src/job_radar/
│   ├── api/              # FastAPI app, Bearer auth, /healthz, /v1/* routes
│   ├── db/               # Async psycopg pool, SQL helpers, repositories
│   ├── ingestors/        # BaseSourceAdapter, GreenhouseAdapter, LeverAdapter
│   ├── enrichment/       # Deterministic ATS mapper, FX normalizer, LLM + embedding workers
│   ├── search/           # Stage A filters, Stage B RRF SQL, Stage C JSON explainer
│   └── config.py         # Pydantic BaseSettings
├── migrations/           # Idempotent SQL migrations creating radar.* schema
├── seeds/                # 30–50 public Greenhouse/Lever board definitions
├── benchmarks/           # EXPLAIN ANALYZE HNSW iterative_scan vs naive ef_search scripts
├── tests/                # Unit + Postgres integration pytest suite
├── .github/workflows/
│   ├── ci.yml            # ruff + mypy + pytest + docker build
│   └── ingest.yml        # 6-hour scheduled POST /v1/ingest/run trigger
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── SPEC.md
└── README.md
```

---

## 3. Database Schema (`radar.*` Namespace)

`job-radar` owns an isolated PostgreSQL schema `radar.*` with **zero cross-service foreign keys**. It can run in its own dedicated PostgreSQL database or share a single Neon Free PostgreSQL 17 instance alongside downstream services' schemas (`agent.*`) without table collisions.

### 3.1 `radar.companies`
Registry of monitored ATS job boards.

```sql
CREATE SCHEMA IF NOT EXISTS radar;
CREATE EXTENSION IF NOT EXISTS vector; -- requires pgvector >= 0.8.0

CREATE TABLE radar.companies (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug               TEXT NOT NULL UNIQUE,
    name               TEXT NOT NULL,
    company_norm       TEXT NOT NULL,
    ats_provider       TEXT NOT NULL CHECK (ats_provider IN ('greenhouse', 'lever')),
    board_slug         TEXT NOT NULL,
    industry_tags      TEXT[] NOT NULL DEFAULT '{}',
    poll_interval_mins INT NOT NULL DEFAULT 60,
    is_enabled         BOOL NOT NULL DEFAULT true,
    last_polled_at     TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### 3.2 `radar.jobs`
Canonical normalized job postings, FTS vector, and 512-dim embeddings.

```sql
CREATE TABLE radar.jobs (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id           UUID NOT NULL REFERENCES radar.companies(id) ON DELETE CASCADE,
    external_id          TEXT NOT NULL,
    url                  TEXT NOT NULL,
    title                TEXT NOT NULL,
    company_name         TEXT NOT NULL,
    company_name_norm    TEXT NOT NULL,
    description_plain    TEXT NOT NULL,
    content_hash         TEXT NOT NULL,
    workplace_type       TEXT NOT NULL CHECK (workplace_type IN ('onsite', 'hybrid', 'remote', 'unknown')),
    country_code         TEXT,
    locations_normalized TEXT[] NOT NULL DEFAULT '{}',
    industry_tags        TEXT[] NOT NULL DEFAULT '{}',
    min_yoe              INT,
    max_yoe              INT,
    salary_min           INT,
    salary_max           INT,
    currency             TEXT,
    salary_min_usd       INT,
    salary_max_usd       INT,
    management_required  BOOL,
    hard_requirements    TEXT[] NOT NULL DEFAULT '{}',
    search_tsv           TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(description_plain, '')), 'B')
    ) STORED,
    embedding            VECTOR(512),
    is_active            BOOL NOT NULL DEFAULT true,
    consecutive_misses   INT NOT NULL DEFAULT 0,
    first_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    enriched_at          TIMESTAMPTZ,
    UNIQUE (company_id, external_id)
);
```

### 3.3 `radar.job_ingest_runs`
Per-company audit trail guaranteeing safe soft-deletion.

```sql
CREATE TABLE radar.job_ingest_runs (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id        UUID NOT NULL REFERENCES radar.companies(id) ON DELETE CASCADE,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    status            TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    fetched_count     INT NOT NULL DEFAULT 0,
    new_count         INT NOT NULL DEFAULT 0,
    updated_count     INT NOT NULL DEFAULT 0,
    deactivated_count INT NOT NULL DEFAULT 0,
    error_message     TEXT
);
```

### 3.4 Indexes on `radar.jobs`
Designed to support Stage A dealbreaker predicates and Stage B hybrid RRF without scanning deactivated jobs:

```sql
-- Lexical search (GIN)
CREATE INDEX jobs_search_tsv_gin
    ON radar.jobs USING gin (search_tsv);

-- Array overlap filters for locations & excluded industries (GIN)
CREATE INDEX jobs_locations_gin
    ON radar.jobs USING gin (locations_normalized);

CREATE INDEX jobs_industry_tags_gin
    ON radar.jobs USING gin (industry_tags);

-- Partial HNSW index over active jobs only (smaller RAM footprint, cleaner graph)
CREATE INDEX jobs_embedding_active_hnsw
    ON radar.jobs USING hnsw (embedding vector_cosine_ops)
    WHERE is_active = true;

-- Selective B-tree indexes for Stage A scalar dealbreakers
CREATE INDEX jobs_active_workplace_country_idx
    ON radar.jobs (is_active, workplace_type, country_code);

CREATE INDEX jobs_active_salary_usd_idx
    ON radar.jobs (is_active, salary_max_usd);

CREATE INDEX jobs_company_name_norm_idx
    ON radar.jobs (company_name_norm);
```

> **Why `VECTOR(512)`?** Using OpenAI `text-embedding-3-small` with `dimensions=512` reduces HNSW index RAM by ~3x compared to 1536-dim float32 vectors (critical on 512 MB–1 GB managed Postgres tiers) while preserving strong semantic retrieval quality.

---

## 4. Ingestion, Scale Plan & Enrichment Pipeline

### 4.1 Scale Target (30–50 Public Boards / 2,500–5,000 Jobs)
Indexing only 200–400 rows causes PostgreSQL's planner to prefer sequential scans over HNSW, hiding the exact ANN filtering pitfalls this engine is built to demonstrate. `seeds/` therefore targets **30–50 public Greenhouse and Lever boards yielding 2,500–5,000 active postings**, enough to force HNSW index traversal and exercise `hnsw.iterative_scan = relaxed_order` under selective `WHERE` clauses.

### 4.2 Public ATS Adapter Realities
All adapters implement `BaseSourceAdapter` (`async def fetch_jobs(board_slug: str) -> list[RawJob]`) with shared `httpx` exponential backoff on HTTP `429` / `5xx`:

| Adapter | Public Unauthenticated Endpoint | Verified Payload Nuances & Normalization |
| :--- | :--- | :--- |
| **Greenhouse** | `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` | `?content=true` is required to include descriptions. `content` returns HTML with **escaped HTML entities** (`&lt;p&gt;`, `&amp;#39;`); pipeline runs `html.unescape()` before stripping tags to `description_plain`. |
| **Lever** | `GET https://api.lever.co/v0/postings/{company}?mode=json` | `?mode=json` guarantees a JSON array (otherwise HTML/iframe may be served). Exposes `descriptionPlain` directly, `workplaceType` (`remote\|hybrid\|onsite\|unspecified`), and `categories` (`location`, `team`, `department`, `commitment`, `level`). Respect ~10 req/s steady-state GET pacing. |

### 4.3 Change Detection & Safe Soft-Deletion
1. **Hash Gate (`sha256`):** Compute `content_hash = sha256(normalized_title || '|' || raw_location || '|' || description_plain || '|' || raw_comp)`. If an existing `(company_id, external_id)` row matches `content_hash`, update only `last_seen_at = now()`, `consecutive_misses = 0`, `is_active = true`, and **skip LLM extraction + embedding generation**.
2. **Safe Soft-Deletion:** Only when an ingest run completes with `status = 'success'` (HTTP 200 and valid parsed payload; never on `429`, `5xx`, or timeouts) does the worker increment `consecutive_misses` for active jobs at that `company_id` absent from the fetched ID set. When `consecutive_misses >= 2`, set `is_active = false`.

### 4.4 Tiered Enrichment & Cost Control
1. **Deterministic ATS Field Mapping First:** Extract `company_name`, `company_name_norm`, `workplace_type` (Lever `workplaceType` or Greenhouse location heuristics), `locations_normalized` / `country_code`, and `industry_tags` (inherited from `radar.companies.industry_tags`) in Python before touching an LLM.
2. **Bounded Async Enrichment (`asyncio.Semaphore(5)`):** For new or hash-changed jobs, dispatch two concurrent calls per item (with retry/jitter):
   - **LLM Structured Extraction (`gpt-4o-mini`, JSON schema):** Extracts/normalizes missing fields from truncated `description_plain[:6000]` (`workplace_type` if unknown, `locations_normalized`, `industry_tags`, `min_yoe`, `max_yoe`, `salary_min`, `salary_max`, `currency`, `management_required`, `hard_requirements[]`). Annualize hourly/monthly compensation and compute `salary_min_usd` / `salary_max_usd` via a lightweight FX table so Stage A salary dealbreakers compare apples-to-apples across currencies.
   - **Embedding (`text-embedding-3-small`, `dimensions=512`):** Embeds `title + workplace_type + locations_normalized + description_plain[:4000]`.
3. **Cost & Time Profile (2,500–5,000 Initial Seed):**
   - `gpt-4o-mini` (~1,200 in / 180 out tokens per job) + `text-embedding-3-small` (~750 tokens per job): **~$1.45 total for 5,000 jobs** (and **<$0.15/day** on subsequent 6-hour polls where `sha256` skips ~90–95% of unchanged jobs). With `Semaphore(5)`, initial enrichment completes in ~2–4 minutes.

---

## 5. Three-Stage Hybrid Retrieval

### Stage A — Hard SQL Dealbreakers (`0%` Leak Guarantee)
Every search compiles user dealbreakers into mandatory SQL `WHERE` predicates evaluated inside PostgreSQL (not post-filtered in Python):
- `is_active = true`
- `workplace_type = ANY($workplace_types)` (when specified)
- `(country_code = ANY($country_codes) OR locations_normalized && $locations)` (when specified)
- `salary_max_usd >= $min_salary_usd` (or `(salary_max_usd >= $min_salary_usd OR salary_max_usd IS NULL)` only when `include_undisclosed_salary = true`; defaults to `false` when a strict `min_salary_usd` dealbreaker is enforced)
- `(min_yoe IS NULL OR min_yoe <= $max_yoe)`
- `(management_required IS NOT TRUE)` when user excludes management roles
- `NOT (industry_tags && $excluded_industries)`
- `company_name_norm != ALL($excluded_companies)`
- `id != ALL($exclude_job_ids)` (supports deduplication of previously sent matches in downstream agents)

### Stage B — Hybrid RRF in PostgreSQL (`k = 60`, `<100ms`)
Executed inside a single transaction with `pgvector >= 0.8.0` iterative index scanning enabled so selective Stage A predicates never silently under-fetch:

```sql
BEGIN;
SET LOCAL hnsw.iterative_scan = relaxed_order;
SET LOCAL hnsw.max_scan_tuples = 20000;
SET LOCAL hnsw.scan_mem_multiplier = 2;

WITH params AS (
    SELECT
        NULLIF(trim($1), '') AS raw_query,
        websearch_to_tsquery('english', $1) AS q_ts,
        $2::vector(512) AS q_vec
),
vector_relaxed AS MATERIALIZED (
    SELECT j.id, (j.embedding <=> p.q_vec) AS dist
    FROM radar.jobs j, params p
    WHERE j.is_active = true
      /* + Stage A predicates */
    ORDER BY j.embedding <=> p.q_vec
    LIMIT 60
),
vector_hits AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY dist + 0, id) AS rnk
    FROM vector_relaxed
),
fts_hits AS (
    SELECT
        j.id,
        ROW_NUMBER() OVER (ORDER BY ts_rank_cd(j.search_tsv, p.q_ts) DESC, j.id) AS rnk
    FROM radar.jobs j, params p
    WHERE p.raw_query IS NOT NULL
      AND numnode(p.q_ts) > 0
      AND j.is_active = true
      /* + Stage A predicates */
      AND j.search_tsv @@ p.q_ts
    ORDER BY ts_rank_cd(j.search_tsv, p.q_ts) DESC, j.id
    LIMIT 60
),
fused AS (
    SELECT
        COALESCE(v.id, t.id) AS id,
        COALESCE(1.0 / (60 + v.rnk), 0.0) + COALESCE(1.0 / (60 + t.rnk), 0.0) AS rrf_score,
        v.rnk AS vector_rank,
        t.rnk AS fts_rank
    FROM vector_hits v
    FULL OUTER JOIN fts_hits t ON v.id = t.id
)
SELECT j.id, j.title, j.company_name, j.url, j.workplace_type,
       j.locations_normalized, j.salary_min_usd, j.salary_max_usd,
       j.min_yoe, f.rrf_score, f.vector_rank, f.fts_rank
FROM fused f
JOIN radar.jobs j ON j.id = f.id
ORDER BY f.rrf_score DESC, j.id
LIMIT $limit;
COMMIT;
```

- **`FULL OUTER JOIN`** ensures exact keyword hits missed by ANN top-60 and semantic hits with zero keyword overlap both survive.
- **Stopword / Empty Query Guard:** `numnode(p.q_ts) > 0` safely degrades stopword-only or empty queries to pure vector/filtered retrieval without returning 0 rows.

### Stage C — Grounded LLM Reranker & Explainer (`POST /v1/explain`)
Decoupled from Stage B so interactive searches stay sub-100ms. When invoked (via `POST /v1/explain` or `include_rerank=true` on `/v1/search`), sends the candidate profile + preference summary + up to 15 job records to `gpt-4o-mini` in strict JSON mode, returning per job:
- `fit_score` (`0.0–1.0`)
- `fit_reasons[]`: `{claim: str, jd_quote: str}` (each claim anchored to an exact quote from `description_plain`)
- `open_questions[]`: ambiguities or missing details to probe (e.g., undisclosed equity/timezone overlap)
- `dealbreaker_check`: `{passed: bool, notes: str}`

---

## 6. REST `/v1/*` API Contract

### Authentication
- `GET /healthz` is **public** (used by container/platform health probes).
- All `/v1/*` endpoints require **`Authorization: Bearer <SERVICE_API_KEY>`**, verified in constant time via `hmac.compare_digest` to prevent unauthorized embedding/LLM spend or ingest triggers.

### Endpoints

| Method & Path | Purpose | Request Schema (Key Fields) | Response Schema (Key Fields) |
| :--- | :--- | :--- | :--- |
| `GET /healthz` | Readiness & `pgvector` version check | — | `{status: "ok", db: "ok", pgvector_version: "0.8.x"}` |
| `POST /v1/search` | Stage A dealbreakers + Stage B RRF (+ optional Stage C) | `{query, filters: {workplace_types?, country_codes?, locations?, min_salary_usd?, include_undisclosed_salary: false, max_yoe?, management_required?, excluded_industries?, excluded_companies?, exclude_job_ids?}, limit: 20, include_rerank: false, candidate_context?}` | `{results: [{job_id, title, company_name, url, workplace_type, locations_normalized, industry_tags, salary_min_usd, salary_max_usd, min_yoe, rrf_score, vector_rank, fts_rank, explanation?}], total_candidates, latency_ms}` |
| `GET /v1/jobs/{job_id}` | Full normalized job detail for downstream tools | Path: `job_id: UUID` | `{job_id, company_name, title, url, workplace_type, country_code, locations_normalized, industry_tags, min_yoe, max_yoe, salary_min_usd, salary_max_usd, hard_requirements, description_plain, is_active, last_seen_at}` |
| `POST /v1/explain` | Stage C grounded fit explanation & reranking | `{job_ids: list[UUID] (1..15), candidate_profile: dict, preference_summary?: dict}` | `{explanations: [{job_id, fit_score, fit_reasons: [{claim, jd_quote}], open_questions, dealbreaker_check}]}` |
| `POST /v1/ingest/run` | Trigger ATS sync + enrichment | `{company_slugs?: list[str], enrich: true}` | `{run_id, companies_polled, fetched, inserted, updated, deactivated, errors}` |

---

## 7. Day 1 Deliverables, Verification & Deployment

### Day 1 Sprint Deliverables (~8–9 Hours)
1. **Scaffold & Schema:** `uv` project, `docker-compose.yml` (`pgvector/pgvector:pg17`), `radar.*` SQL migrations + partial HNSW/GIN/B-tree indexes.
2. **Adapters & Seed:** `GreenhouseAdapter` (`?content=true` + `html.unescape`) and `LeverAdapter` (`?mode=json`) seeded with **30–50 public boards (2,500–5,000 jobs)**; `sha256` skip + `consecutive_misses >= 2` on `status='success'`.
3. **Enrichment & Retrieval:** Deterministic ATS mapping + `asyncio.Semaphore(5)` LLM/FX enrichment & `VECTOR(512)` embeddings; Stage A+B RRF query + Stage C `/v1/explain`.
4. **REST API & Deploy:** Bearer-protected `/v1/*` endpoints + `/healthz`, GitHub Actions CI + 6-hour ingest cron, deployed live on **Neon Free** (PG17 + `pgvector >= 0.8.0`) + **Render Free Web Service** (noting 15m idle sleep; warm once before Day 2 integration).

### Verification & Tests
- **Unit & Integration `pytest` Suite:**
  1. Greenhouse `&lt;p&gt;` entity unescaping and Lever `descriptionPlain` / `workplaceType` mapping.
  2. `sha256` content-hash skip (unchanged jobs trigger 0 LLM/embedding calls).
  3. Soft-delete safety: simulated HTTP `429`/`500` poll sets `status='failed'` and leaves `consecutive_misses` untouched; 2 consecutive `status='success'` misses flip `is_active = false`.
  4. **Stage A `0%` Dealbreaker Leak:** Under selective `excluded_industries`, `excluded_companies`, `min_salary_usd`, and `exclude_job_ids`, zero violating jobs leak into `/v1/search` results.
  5. **Stage B RRF Degradation:** Empty/stopword-only queries fall back cleanly to vector + filter hits; exact rare-keyword queries survive via `FULL OUTER JOIN`.
- **`EXPLAIN ANALYZE` HNSW Benchmark (`benchmarks/hnsw_filter_check.py`):**
  - Run against the 2,500–5,000 seeded rows under selective filters (`workplace_type = 'remote' AND salary_max_usd >= 150000` matching <10% of rows), comparing fixed `hnsw.iterative_scan = off` (`ef_search = 40`, demonstrating under-fetching) vs `hnsw.iterative_scan = relaxed_order` (returning full `LIMIT 20` using `jobs_embedding_active_hnsw` and recording `p50`/`p95` query latency).

---

## 8. `v2` Roadmap (Post-4-Day MVP)

- **Additional Source Adapters (`BaseSourceAdapter`):**
  - **Ashby (`GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true`):** Filter strictly on `isListed == true` and ingest native `compensationTiers`.
  - **HN Who's Hiring (`hn.algolia.com/api/v1`):** Discover thread `objectID` via `/search_by_date?tags=story,author_whoishiring`, then fetch `/api/v1/items/{objectID}` in one call (bypassing Algolia's 1,000-hit search pagination cap) and parse top-level `children[]` HTML + company header.
- **OpenAI Batch API Backfill:** Route bulk initial seeds and nightly re-enrichments through OpenAI Batch API for a 50% token cost discount (`gpt-4o-mini` + `text-embedding-3-small`).
- **Vector Memory & FX Enhancements:** Benchmark `halfvec(1536)` vs `VECTOR(512)` recall/RAM tradeoffs and add automated daily ECB/FX rate refreshes.
- **Dedicated Worker Tier:** Migrate from GitHub Actions 6-hour cron triggers to a continuous VPS worker (`docker-compose.yml` on $4–$6/mo Hetzner/DO) for zero cold-start latency.
