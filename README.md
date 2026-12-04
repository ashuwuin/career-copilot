# Career Copilot

**A 3-service AI career search & resume tailoring system** combining PostgreSQL 17 + `pgvector` hybrid search, versioned cross-session agent memory, and a stateless Streamable-HTTP MCP gateway for Cursor and Claude Desktop.

```mermaid
flowchart LR
    subgraph CLIENTS["User Surfaces"]
        TG["Telegram Bot\n(PDF Resume + Chat + 👍/👎)"]
        IDE["Cursor / Claude Desktop\n(MCP Streamable HTTP)"]
    end

    subgraph SERVICES["Three Isolated Services"]
        MCP["career-mcp (:8002)\n• Bearer PAT -> ContextVar isolation\n• 3-Gate Zero-Fabrication Verifier"]
        AGENT["career-agent (:8001)\n• Ordered Multi-Intent Router\n• Versioned scalar/set Memory\n• 16 Deterministic CI Evals"]
        RADAR["job-radar (:8000)\n• 40 Greenhouse & Lever Seeds\n• Stage A 0%-Leak SQL Filters\n• Stage B Iterative HNSW + RRF"]
    end

    subgraph DATA["Isolated Data Stores"]
        PG[("PostgreSQL 17 + pgvector >= 0.8.0\nradar.*  |  agent.*")]
        RD[("Redis\n4 Short-TTL Keys")]
    end

    TG --> AGENT
    IDE --> MCP
    MCP --> AGENT
    MCP --> RADAR
    AGENT --> RADAR
    AGENT --> PG
    AGENT --> RD
    RADAR --> PG
```

## Architecture at a Glance

| Service | Role | Key Engineering Highlights | Docs |
| :--- | :--- | :--- | :--- |
| **[`job-radar/`](./job-radar)** | Hybrid Opportunity Search Engine | `pgvector >= 0.8.0` `hnsw.iterative_scan = relaxed_order` + `tsvector`/GIN `FULL OUTER JOIN` RRF (`k=60`), Stage A zero-leak SQL dealbreakers, `sha256` change-gated ATS ingestion, safe 2-miss soft-deletes | [README](./job-radar/README.md) · [Visual Guide](./job-radar/EXPLANATION.md) |
| **[`career-agent/`](./career-agent)** | Stateful Conversational Agent | Deterministic priority router (`UPLOAD_RESUME → UPDATE_PREFERENCE → FEEDBACK → SEARCH`), typed `scalar`/`set` non-destructive preference supersession + conflict detection, validated PDF `fact_ledger`, bounded native tool-calling loop (`max_steps=4`), Krippendorff's α eval runner | [README](./career-agent/README.md) · [Visual Guide](./career-agent/EXPLANATION.md) |
| **[`career-mcp/`](./career-mcp)** | Stateless MCP Gateway | Streamable-HTTP `MCPServer` (`stateless_http=True, json_response=True`) at `/mcp`, `sha256`-cached Bearer PAT `ContextVar` tenant isolation (zero `user_id` tool args), deterministic 3-gate Python verifier that blocks fabricated resume metrics & unowned JD skills | [README](./career-mcp/README.md) · [Visual Guide](./career-mcp/EXPLANATION.md) |

## What the Zero-Fabrication Guard Looks Like

When tailoring a resume for a role requiring **Kubernetes** (absent from the candidate's verified `fact_ledger`), `career-mcp` blocks any fabricated metrics or unowned skills and converts missing requirements into explicit questions:

```diff
### Experience — grounded in [exp_0.b_0]
- Cut p99 search latency by 42% using Postgres partial indexes.
+ Reduced p99 search latency by 42% using Postgres partial indexes.

## Flagged Gaps (Do Not Fabricate)
- Kubernetes [missing]: The job requires 'Kubernetes', which is not in your confirmed profile.
  Do you have hands-on experience with Kubernetes to add?
```

## Run All Tests Locally ($0 Standalone Mode)

Each service is cleanly isolated with its own `pyproject.toml`, `uv.lock`, `Dockerfile`, and test suite (`ruff`, `mypy`, `pytest` all passing):

```bash
# 1. job-radar (hybrid search & ingestion unit tests)
cd job-radar && uv sync --dev && uv run ruff check . && uv run mypy src && uv run pytest -v

# 2. career-agent (16 deterministic CI evals + Krippendorff's α suite)
cd ../career-agent && uv sync --dev && uv run ruff check . && uv run mypy career_agent && uv run pytest -v

# 3. career-mcp (11 tests: 5 zero-fabrication verifier tests + Streamable HTTP + tenant isolation)
cd ../career-mcp && uv sync --dev && uv run ruff check . && uv run mypy src && uv run pytest -v
```

## Tech Stack

- **Backend & Protocols:** Python 3.12, FastAPI, Pydantic v2, `httpx`, `aiogram` v3, official `mcp` Python SDK (`MCPServer` Streamable HTTP)
- **Data & Retrieval:** PostgreSQL 17, `pgvector >= 0.8.0` (Partial HNSW + `iterative_scan`), `tsvector`/GIN Full-Text Search, Reciprocal Rank Fusion, Redis
- **Quality & Ops:** `uv`, `ruff`, `mypy`, `pytest`, `krippendorff`, multi-stage non-root Dockerfiles, GitHub Actions CI & scheduled crons
