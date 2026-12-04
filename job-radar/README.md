# `job-radar`

**A fast hybrid job search engine built on PostgreSQL 17 + `pgvector`.**
It pulls real jobs from 40+ company boards (Greenhouse & Lever), filters out your hard dealbreakers with **0% leaks**, and combines **meaning search (vectors)** + **exact keyword search** in under 100ms.

---

## How It Works (Visual Overview)

```mermaid
flowchart LR
    A["40+ Company Boards\n(Greenhouse & Lever)"] --> B["Change Gate\n(sha256 skips ~95% unchanged)"]
    B --> C["Enrich New Jobs Only\n(Salary -> USD + 512d Vector)"]
    C --> D[("PostgreSQL 17 + pgvector\n(Active Jobs Only)")]
    Q["Your Search +\nHard Dealbreakers"] --> E["Stage A: SQL Filter\n(0% Leak)"]
    E --> F["Stage B: Vector + Keyword\n(Reciprocal Rank Fusion)"]
    D --> F
    F --> R["Top Matches (<100ms)"]
    R -. "Optional" .-> G["Stage C: AI Fit Check\n(Quotes exact JD lines)"]
```

---

## Why Not Just Use Basic Search?

| Problem with Basic Search | How `job-radar` Fixes It |
| :--- | :--- |
| **Keyword search misses meaning** (*"distributed systems"* misses *"high-throughput backend"*) | Fuses **vector search** + **full-text search** using Reciprocal Rank Fusion (RRF) |
| **Vector search breaks on filters** (returns 2 results instead of 20 when filtering by salary + remote) | Uses `pgvector 0.8+` `hnsw.iterative_scan = relaxed_order` to keep scanning until full results are found |
| **AI enrichment gets expensive fast** | `sha256` hash gate skips unchanged jobs (~95% of polls cost **$0**) |
| **API glitches delete live jobs** | Only retires a job after **2 clean misses in a row**—never on `429`/`500` errors |

---

## What a Search Looks Like

```json
// POST /v1/search
{
  "query": "distributed systems python postgres",
  "filters": {
    "workplace_types": ["remote"],
    "min_salary_usd": 160000,
    "excluded_industries": ["crypto"]
  },
  "limit": 10
}
```

Every filter above runs **inside PostgreSQL `WHERE`**, so a crypto or under-budget job can never slip through.

---

## Quickstart (3 Commands)

```bash
cp .env.example .env           # Add your DATABASE_URL & OPENAI_API_KEY
docker compose up --build -d   # Starts Postgres 17 (pgvector) + API on :8000
curl http://localhost:8000/healthz
```

Seed the 40 company boards and run your first sync:

```bash
docker compose exec api python seeds/seed_companies.py
curl -X POST http://localhost:8000/v1/ingest/run \
  -H "Authorization: Bearer dev-local-key" \
  -H "Content-Type: application/json" \
  -d '{"enrich": true}'
```

---

## Run Locally (`uv`)

```bash
uv sync --dev
uv run pytest -v                                # Run tests
uv run python benchmarks/hnsw_filter_check.py   # Compare naive vs iterative HNSW
```

## Deep Dive
Want the full step-by-step walkthrough with analogies, SQL breakdowns, and YouTube references? Read [`EXPLANATION.md`](./EXPLANATION.md).
