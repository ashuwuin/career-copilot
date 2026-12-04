# How `job-radar` Works — Visual Architecture & Engineering Guide

This guide walks through **everything we built in `job-radar`**, **how the pieces connect**, and **why every engineering choice was made** (including the exact production bugs each choice prevents).

Every major concept is explained in three layers:
1. **Intuition / Analogy** — what's happening in plain English
2. **Visual Diagram** — how data flows and where indexes/guards sit
3. **Exact Code & SQL** — where it lives in this repo

---

## 1. The 10,000-Foot View (System Architecture)

Think of `job-radar` as a **two-sided factory**:
- **Left side (Write / Ingestion Path):** Polls 40 real company job boards (Greenhouse & Lever), cleans messy HTML, skips unchanged jobs using a `sha256` fingerprint, enriches only *new or changed* jobs with an LLM + 512-dim vector embedding, and safely retires closed jobs.
- **Right side (Read / Search Path):** Takes a user query + strict dealbreakers, runs a sub-100ms hybrid search inside PostgreSQL 17 (`pgvector >= 0.8.0` + Full-Text Search fused via Reciprocal Rank Fusion), and optionally calls an LLM *only on the final top results* to explain fit with verbatim quotes.

```mermaid
flowchart LR
    subgraph ATS["Public ATS Job Boards (40 Seeds)"]
        GH["Greenhouse API\n(?content=true)"]
        LV["Lever API\n(?mode=json)"]
    end

    subgraph INGEST["Write Path: src/job_radar/ingestors + enrichment"]
        AD["Adapters + Retry/Backoff\n(html.unescape, rate pacing)"]
        HASH{"sha256\nHash Gate"}
        TOUCH["Touch last_seen_at\n(0 LLM calls!)"]
        MAP["Deterministic Mapper\n(workplace, country, tags)"]
        ENRICH["Semaphore(5) Async Worker\ngpt-4o-mini + 512d embed + FX"]
        SOFT["Safe Soft-Delete\n(misses >= 2 on HTTP 200)"]
    end

    subgraph PG["PostgreSQL 17 + pgvector >= 0.8.0 (radar.* schema)"]
        DB[("radar.jobs\n• GIN: search_tsv, locations, industry\n• Partial HNSW: embedding (active only)\n• B-Tree: workplace, salary_usd, company")]
    end

    subgraph SEARCH["Read Path: src/job_radar/search + api"]
        API["FastAPI /v1/search\n(Bearer hmac.compare_digest)"]
        STGA["Stage A: SQL WHERE\n(0% Dealbreaker Leak)"]
        STGB["Stage B: Iterative HNSW\n+ FTS FULL OUTER JOIN RRF"]
        STGC["Stage C (On-Demand)\n/v1/explain Grounded JSON"]
    end

    GH --> AD
    LV --> AD
    AD --> HASH
    HASH -- "Unchanged" --> TOUCH --> DB
    HASH -- "New / Changed" --> MAP --> ENRICH --> DB
    AD -- "status='success'" --> SOFT --> DB

    API --> STGA --> STGB --> DB
    DB --> STGB --> API
    API -. "optional /v1/explain" .-> STGC
```

### Repo File Map (Where Everything Lives)

| Folder / File | What It Does |
| :--- | :--- |
| `migrations/001_init_radar.sql` | Isolated `radar.*` schema (`companies`, `jobs`, `job_ingest_runs`) + GIN, B-Tree, and Partial HNSW indexes |
| `seeds/boards.json` & `seed_companies.py` | 40 real public Greenhouse & Lever boards + idempotent DB loader |
| `src/job_radar/ingestors/` | `GreenhouseAdapter`, `LeverAdapter`, `sha256` hash gate, retry/backoff, and safe soft-delete orchestrator |
| `src/job_radar/enrichment/` | Zero-LLM deterministic mapper, FX-to-USD salary normalizer, and `Semaphore(5)` OpenAI worker |
| `src/job_radar/search/` | Stage A SQL dealbreaker compiler, Stage B `iterative_scan` + RRF SQL, Stage C grounded JSON explainer |
| `src/job_radar/api/` | FastAPI app, constant-time Bearer auth (`hmac.compare_digest`), `/healthz`, and `/v1/*` routes |
| `benchmarks/hnsw_filter_check.py` | `EXPLAIN ANALYZE` script proving `iterative_scan=relaxed_order` fixes HNSW under-fetching |
| `tests/` | Unit & Postgres integration tests for every invariant |

---

## 2. Database Design: Why `radar.*`, `VECTOR(512)`, and Partial HNSW?

### Analogy: Organizing a Giant Library
Imagine a library with 5,000 active books and 20,000 archived (out-of-print) books:
- If you put archived books on the main shelves, every search wastes time walking past dead books.
- Instead, we build a **Partial HNSW Index (`WHERE is_active = true`)**: the vector graph *only* indexes live jobs.

```text
radar.jobs (Single Table, 3 Specialized Index Families)
├── 1. GIN Indexes (Inverted Lists)
│     ├── search_tsv           --> Fast English keyword search (title weight A, body weight B)
│     ├── locations_normalized --> Fast array overlap (&&) for city/region filters
│     └── industry_tags        --> Fast NOT (industry_tags && excluded_industries)
│
├── 2. Partial HNSW Index (Semantic Vector Graph)
│     └── embedding (VECTOR(512)) WHERE is_active = true
│           └── ~3x smaller RAM than 1536-dim float32!
│               (512 dims × 4 bytes = 2 KB/row vs 6 KB/row)
│
└── 3. Selective B-Tree Indexes (Scalar Dealbreakers)
      ├── (is_active, workplace_type, country_code)
      ├── (is_active, salary_max_usd)
      └── (company_name_norm)
```

### Why `radar.*` Schema Isolation?
In a 3-repo system (`job-radar`, `career-agent`, `career-mcp`), you might host everything on **one** free Neon Postgres 17 instance during MVP, or split them onto separate databases later. Putting all tables in `radar.*` with **zero foreign keys** to other services means `job-radar` is 100% portable and never collides with `agent.*`.

### Recommended Videos (Postgres + pgvector + FTS)
- **Watch first (5 min):** [Master Postgres Full-text Search in 5 Minutes — Supabase](https://www.youtube.com/watch?v=GRwIa-ce7RA) — great visual intro to `tsvector`, `tsquery`, and `GIN`.
- **Deep dive (9 min):** [PostgreSQL indexes: GIN vs GiST for full-text search — JaneExplainsIT](https://www.youtube.com/watch?v=URgcvTRoYS4) — why we picked `GIN` for read-heavy search.
- **pgvector walkthrough (20 min):** [PGVector: Turn PostgreSQL Into A Vector Database — NeuralNine](https://www.youtube.com/watch?v=j1QcPSLj7u0).
- **Production lessons (47 min):** [18 Months of Pgvector Learnings in 47 Minutes — Tiger Data](https://www.youtube.com/watch?v=Ua6LDIOVN1s).

---

## 3. Ingestion Pipeline: Clean Data, Zero Wasted Budget, Zero Accidental Deletes

### 3.1 Real-World ATS Quirks (`src/job_radar/ingestors/`)
Public ATS feeds are messy in very specific ways:
1. **Greenhouse** requires `?content=true` (otherwise descriptions are omitted) and returns **escaped HTML entities inside JSON** like `&lt;p&gt;We&amp;#39;re hiring&lt;/p&gt;`. If you feed that straight to BeautifulSoup, it treats `&lt;p&gt;` as literal text! So `greenhouse.py` runs `html.unescape(html.unescape(raw_html))` *before* stripping HTML tags.
2. **Lever** requires `?mode=json` (otherwise it can return an HTML page) and enforces ~10 req/s steady-state pacing, so `lever.py` includes an `asyncio.Lock` rate pacer (`max_rps=8.0`).

### 3.2 The `sha256` Hash Gate (Cutting Ongoing LLM Cost by ~90–95%)
Every 6 hours, GitHub Actions hits `POST /v1/ingest/run`. Across 40 boards (~3,000–5,000 jobs), ~95% of postings didn't change since 6 hours ago.

```text
Incoming RawJob
   │
   ▼
content_hash = sha256(norm_title | raw_location | description_plain | raw_comp)
   │
   ├── Matches existing radar.jobs.content_hash?
   │      YES ──► UPDATE last_seen_at = now(), consecutive_misses = 0
   │              (0 OpenAI API calls! ~$0.00!)
   │
   └── New or Changed?
          NO  ──► 1. Deterministic Python Mapper (workplace, country, tags)
                  2. asyncio.Semaphore(5):
                       ├── gpt-4o-mini JSON extraction (salary, YOE, hard_requirements)
                       │     └── FX annualizer -> salary_min_usd / salary_max_usd
                       └── text-embedding-3-small (dimensions=512)
                  3. UPSERT into radar.jobs
```

### 3.3 Safe Soft-Deletion State Machine (`consecutive_misses >= 2`)
**The Naive Bug:** If you immediately deactivate every job missing from a poll, a single `HTTP 429 Too Many Requests` or `500` outage wipes out an entire company's jobs!

**Our Fix (`src/job_radar/ingestors/pipeline.py` & `db/repository.py`):**

```mermaid
stateDiagram-v2
    [*] --> Active_0: Job fetched (status='success')
    Active_0: is_active = true\nconsecutive_misses = 0
    Active_1: is_active = true\nconsecutive_misses = 1
    Inactive: is_active = false\nconsecutive_misses >= 2

    Active_0 --> Active_0: Poll FAILED (429 / 500 / timeout)\n(NEVER bump misses!)
    Active_0 --> Active_1: Poll SUCCESS, job absent (1st miss)
    Active_1 --> Active_0: Poll SUCCESS, job reappears
    Active_1 --> Inactive: Poll SUCCESS, job absent (2nd miss)
    Inactive --> Active_0: Job reposted later
```

---

## 4. The Core Search Engine: Why 3 Stages + Iterative HNSW + RRF?

### 4.1 The Classic HNSW Overfiltering Bug (Why `pgvector >= 0.8.0` Matters)

**Analogy:** Imagine asking a friend to grab the **40 closest restaurants** to you (`ef_search = 40`), and *after* they hand you that list of 40, you say: *"Oh, I only want vegan restaurants open past midnight."* Only 2 of the 40 match—so you get **2 results** even though 25 matching restaurants exist a few blocks further away!

That's **HNSW Overfiltering** in pre-`0.8.0` `pgvector`:

```text
NAIVE HNSW (hnsw.iterative_scan = off, ef_search = 40)
┌─────────────────────────────────────────────────┐
│ 1. HNSW grabs fixed pool of 40 nearest vectors  │
│ 2. SQL WHERE filters: remote AND salary >= 150k │
│ 3. Only 2 of those 40 pass  ──► Returns 2 rows! │  <-- Silent under-fetching!
└─────────────────────────────────────────────────┘

OUR ENGINE (pgvector >= 0.8.0: SET LOCAL hnsw.iterative_scan = relaxed_order)
┌─────────────────────────────────────────────────┐
│ 1. HNSW grabs batch of nearest vectors          │
│ 2. Applies SQL WHERE filters                    │
│ 3. Fewer than LIMIT 60 passed?                  │
│      YES ──► Keep walking the HNSW graph        │
│              (up to max_scan_tuples = 20,000)   │
│ 4. Returns FULL 20/20 qualifying results!       │  <-- 0% dealbreaker leak + full recall!
└─────────────────────────────────────────────────┘
```

You can prove this live on your own seeded database using `benchmarks/hnsw_filter_check.py`.

**Recommended Videos (HNSW):**
- **Visual & concise (8 min):** [Vector Database Search - HNSW Explained — DataMListic](https://www.youtube.com/watch?v=77QH0Y2PYKg)
- **Step-by-step algorithm (13 min):** [Vector Database Search: HNSW Algorithm Explained — Redis](https://www.youtube.com/watch?v=cZyTZ-EMskI)

---

### 4.2 Why Hybrid Search + Reciprocal Rank Fusion (RRF)?

Neither vector search nor keyword search is enough on its own:
- **Keyword search (FTS)** nails exact rare terms (`"pgvector"`, `"Kafka"`, `"CUDA"`), but misses synonyms (`"distributed systems"` vs `"high-throughput backend"`).
- **Vector search (HNSW)** nails semantic meaning, but can blur exact tool names or acronyms.
- **Why not just add their raw scores?** Cosine distance is in `[0, 2]` while Postgres `ts_rank_cd` is unbounded—adding raw scores lets one scale drown out the other.

**Reciprocal Rank Fusion (RRF)** ignores raw scores and fuses **ranks** using a clean formula (`k = 60` dampens extreme top-1 spikes):

$$\text{RRF}(d) = \frac{1}{60 + \text{rank}_{\text{vector}}(d)} + \frac{1}{60 + \text{rank}_{\text{fts}}(d)}$$

```text
Query: "distributed systems postgres"

  Vector Top-60 (HNSW)                 FTS Top-60 (GIN tsvector)
  ────────────────────                 ─────────────────────────
  #1  Job A (semantic match)           #1  Job C (exact keyword match)
  #2  Job B (both!)                    #2  Job B (both!)
  #3  Job D                            #3  Job E

                     │                     │
                     └─── FULL OUTER JOIN ─┘
                                │
                                ▼
  Fused Ranking (k = 60):
  1. Job B: 1/(60+2) + 1/(60+2) = 0.0323   <-- Wins because BOTH agree!
  2. Job A: 1/(60+1) + 0        = 0.0164   <-- Semantic-only still survives!
  3. Job C: 0        + 1/(60+1) = 0.0164   <-- Exact-keyword-only still survives!
```

**Two subtle SQL safeguards in `src/job_radar/search/rrf.py`:**
1. **`FULL OUTER JOIN`** (not `INNER JOIN`): if a job has an exact rare keyword hit missed by vector top-60, or a great semantic hit with zero keyword overlap, it **still survives**.
2. **`numnode(p.q_ts) > 0`**: if someone types only stopwords (like `"the and of"`), Postgres `websearch_to_tsquery` produces an empty query node. Our guard skips the FTS branch cleanly and falls back to vector + Stage A filters instead of returning 0 rows.

**Recommended Video (RRF):**
- **Clear walkthrough (8 min):** [Understanding Reciprocal Rank Fusion in Hybrid Search — TechViz](https://www.youtube.com/watch?v=6dDvfGrxFns)

---

### 4.3 Why Stage C (`/v1/explain`) Is Decoupled from Stage B

```text
Stage A (SQL WHERE)     ──►  ~1 ms   (0% dealbreaker leak, deterministic)
Stage B (HNSW + FTS)    ──►  ~30 ms  (sub-100ms interactive search)
Stage C (gpt-4o-mini)   ──► ~1500 ms (ONLY called on-demand for top 1-15 jobs!)
```

By keeping Stage C behind `POST /v1/explain` (or opt-in `include_rerank=true`), interactive search stays snappy and cheap, while users who want deep fit analysis get **evidence-grounded JSON**: every `fit_reasons[]` claim must include a verbatim `jd_quote` from `description_plain`, plus `open_questions[]` to ask the recruiter.

---

## 5. Security & Operations Choices

1. **Constant-Time Bearer Auth (`src/job_radar/api/auth.py`):**
   All `/v1/*` routes verify `Authorization: Bearer <SERVICE_API_KEY>` using `hmac.compare_digest` (prevents timing side-channel attacks and stops strangers from burning your OpenAI credits). `GET /healthz` stays public so Render/Docker health probes work without secrets.
2. **Multi-Stage Non-Root `Dockerfile`:**
   Stage 1 (`builder`) uses `uv` to install dependencies into `/app/.venv`. Stage 2 (`runtime`) copies *only* `.venv` and app code into a slim Python image running as a non-root `app` user—smaller image, smaller attack surface.
3. **Zero-Cost Automation (`.github/workflows/ingest.yml`):**
   Instead of paying for an always-on background worker, GitHub Actions runs every 6 hours, wakes Render with `GET /healthz`, and triggers `POST /v1/ingest/run`.

---

## 6. How to Explore & Test It Yourself

1. **Read the schema first:** [`migrations/001_init_radar.sql`](./migrations/001_init_radar.sql)
2. **Trace an ingest:** [`src/job_radar/ingestors/pipeline.py`](./src/job_radar/ingestors/pipeline.py) → [`greenhouse.py`](./src/job_radar/ingestors/greenhouse.py) → [`enrichment/worker.py`](./src/job_radar/enrichment/worker.py)
3. **Trace a search:** [`src/job_radar/search/filters.py`](./src/job_radar/search/filters.py) → [`src/job_radar/search/rrf.py`](./src/job_radar/search/rrf.py) → [`src/job_radar/api/app.py`](./src/job_radar/api/app.py)
4. **Run the benchmark after seeding:** `uv run python benchmarks/hnsw_filter_check.py --runs 15`
