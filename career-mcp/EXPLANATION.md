# How `career-mcp` Works — Visual Architecture & Engineering Guide

This guide walks through **how `career-mcp` connects Cursor and Claude Desktop to `job-radar` and `career-agent`**, why it owns **zero database tables**, how **PAT tenant isolation** works, and how the **programmatic zero-fabrication verifier** stops LLMs from hallucinating resume metrics or unowned skills.

---

## 1. The 10,000-Foot View (Stateless MCP Gateway)

Think of `career-mcp` as a **bouncer + translator + fact-checker** sitting in front of your two backend services:
1. **Bouncer (Auth Middleware):** Checks `Authorization: Bearer <PAT>`, resolves `user_id` via `career-agent` (cached 45s by `sha256(token)`), and locks it into a Python `ContextVar` for that request.
2. **Translator (FastMCP Streamable HTTP):** Exposes 3 read-only MCP resources and 5 MCP tools at `/mcp` (`stateless_http=True, json_response=True`) with **zero `user_id` arguments** exposed to the LLM.
3. **Fact-Checker (`diff_verifier`):** Runs a deterministic Python audit on every tailored resume edit before returning Markdown, blocking invented percentages (`75%`) or unowned JD keywords (`Kubernetes`, `Rust`).

```mermaid
flowchart LR
    subgraph CLIENTS["AI Hosts"]
        CUR["Cursor\n(Native Streamable HTTP + Bearer PAT)"]
        CLD["Claude Desktop\n(npx mcp-remote + Bearer PAT)"]
    end

    subgraph GW["career-mcp (Stateless FastAPI + FastMCP at /mcp)"]
        MW["PAT Auth Middleware\nsha256 45s TTL Cache -> ContextVar(user_id)"]
        MCP["FastMCP (stateless_http=True)\n• 3 Resources: profile, preferences, matches\n• 5 Tools: search, explain, prefs, feedback, tailor"]
        VER["Zero-Fabrication Diff Verifier\n1. Citation Check\n2. Numeric/Metric Invariant\n3. Entity & Skill Allowlist"]
        PORTS["Typed Ports (MCP_BACKEND=http|fixture)\nasyncio.gather + 45s timeout + 502/503 retry"]
    end

    subgraph UP["Upstream Services (Bearer SERVICE_API_KEY)"]
        JR["job-radar\n(/v1/search, /v1/jobs, /v1/explain)"]
        CA["career-agent\n(/v1/auth/verify-pat, /v1/users/*)"]
    end

    CUR --> MW
    CLD --> MW
    MW -- "Missing/Bad PAT -> 401" --> CUR
    MW -- "Bound user_id" --> MCP
    MCP --> VER
    MCP --> PORTS
    PORTS --> JR
    PORTS --> CA
```

---

## 2. Why Zero `user_id` Parameters? (Per-Request `ContextVar` Tenant Isolation)

**The Classic Multi-Tenant MCP Bug:**
If you define `@mcp.tool() async def get_profile(user_id: str)`, an LLM (or a prompt-injected job description!) can pass someone else's `user_id` and read their resume.

**Our Fix (`src/career_mcp/auth/pat.py` & `api/app.py`):**
```text
HTTP Request: POST /mcp/
Header: Authorization: Bearer pat_alice_demo
   │
   ▼
PatAuthenticator.authenticate()
   ├── sha256("pat_alice_demo") in 45s TTL cache?
   │      HIT  ──► returns AuthenticatedUser(user_id=Alice)
   │      MISS ──► POST career-agent /v1/auth/verify-pat -> cache 45s
   │
   ▼
ContextVar.set(Alice) ──► MCP Tool runs ──► get_current_user() == Alice
                                              (LLM cannot spoof Bob!)
   │
   ▼
finally: ContextVar.reset()
```

---

## 3. Programmatic Zero-Fabrication Guard (`tailor_resume_diff`)

**Why prompt instructions fail:** Telling an LLM *"please don't invent metrics"* still fails ~5–15% of the time when a JD mentions *"Kubernetes"* or *"reduce latency"*.

**Our 3-Gate Deterministic Python Verifier (`src/career_mcp/diff_verifier/verifier.py`):**

```mermaid
flowchart TD
    IN["Inputs via asyncio.gather()\n• candidate fact_ledger (career-agent)\n• job detail (job-radar)"]
    GEN["Structured JSON Diff Generator\nedits[] + gaps[]"]
    G1{"Gate 1: Citation Check\ngrounded_fact_ids valid?\noriginal_text exact match?"}
    G2{"Gate 2: Numeric Invariant\nEvery number/%/$ in suggested_text\nexists in grounded_fact_ids?"}
    G3{"Gate 3: Entity & Skill Allowlist\nAny newly added skill/entity\nin fact_ledger.skills/entities?"}
    PASS["Verified Edit\nRender ```diff``` + [fact_id]"]
    RETRY{"First failure?"}
    DROP["Drop Edit -> Downgrade to\n## Flagged Gaps (Do Not Fabricate)"]

    IN --> GEN --> G1
    G1 -- "Pass" --> G2
    G2 -- "Pass" --> G3
    G3 -- "Pass" --> PASS
    G1 -- "Fail" --> RETRY
    G2 -- "Fail" --> RETRY
    G3 -- "Fail" --> RETRY
    RETRY -- "Yes (max 1 retry\nwith exact violation)" --> GEN
    RETRY -- "No (2nd failure)" --> DROP
```

---

## 4. Free-Tier PaaS Safeguards (Avoiding Cold-Start Cascades)

1. **Shallow `/healthz`:** Returns `{"status": "ok", "backend": "http|fixture"}` *without* pinging `job-radar` or `career-agent`—so Render's health checks don't wake all 3 services and burn through your 750 free hours/month. Use `/healthz?deep=true` only when manually debugging.
2. **Parallel Upstream Fan-Out (`asyncio.gather`):** `explain_fit` fetches `profile + preferences` concurrently, and `tailor_resume_diff` fetches `profile + job` concurrently—so waking two sleeping Render containers takes ~50s in parallel instead of ~120s serially.
3. **Resilient Retries:** `HttpRadarClient` and `HttpAgentClient` use `httpx.Timeout(connect=5.0, read=45.0, ...)` and retry once (1s backoff) on `502`/`503` or connect timeout.

---

## 5. Recommended Videos (MCP & FastMCP)
- **Fast overview (8 min):** [How Model Context Protocol (MCP) actually works — Google Cloud Tech](https://www.youtube.com/watch?v=cGuyrANVi4A)
- **Clear visual breakdown (15 min):** [Model Context Protocol Clearly Explained — codebasics](https://www.youtube.com/watch?v=tzrwxLNHtRY)
- **Hands-on Python server (26 min):** [Build Anything With a CUSTOM MCP Server - Python Tutorial — Tech With Tim](https://www.youtube.com/watch?v=-8k9lGpGQ6g)
