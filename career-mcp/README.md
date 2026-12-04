# `career-mcp`

**Use your job search engine, saved preferences, and an anti-hallucination resume tailor directly inside Cursor or Claude Desktop.**

---

## How It Works (Visual Overview)

```mermaid
flowchart LR
    C["Cursor / Claude Desktop\n(Bearer PAT Token)"] --> G["career-mcp Gateway\n(Stateless /mcp)"]
    G --> V["Zero-Fabrication Guard\nBlocks invented numbers\n& unowned JD skills"]
    G --> JR["job-radar\n(Hybrid Search)"]
    G --> CA["career-agent\n(Profile & Memory)"]
```

- **Zero database tables:** Pure stateless gateway.
- **No `user_id` leaks:** Your token binds your identity on the server—the AI can't read another user's profile.
- **Zero resume fabrication:** Every suggested bullet edit is checked by Python code against your verified resume before you see it.

---

## What the Zero-Fabrication Guard Actually Does

When you ask Cursor to tailor your resume for a job that requires **Kubernetes** (which you *don't* have):

```diff
### Experience — grounded in [exp_0.b_0]
- Cut p99 search latency by 42% using Postgres partial indexes.
+ Reduced p99 search latency by 42% using Postgres partial indexes.

## Flagged Gaps (Do Not Fabricate)
- Kubernetes [missing]: The job requires 'Kubernetes', which is not in your confirmed profile.
  Do you have hands-on experience with Kubernetes to add?
```

If an LLM tries to sneak in `"75%"` or `"Kubernetes"` or `"Meta"`, the Python verifier **blocks the edit** and turns it into a question under **Flagged Gaps**.

---

## What Tools You Get in Cursor / Claude

| Tool / Resource | What You Can Ask Your AI |
| :--- | :--- |
| `search_opportunities` | *"Find me remote backend roles that match my rules"* |
| `explain_fit` | *"Why am I a good fit for this role? Quote the JD."* |
| `update_preferences` | *"I'm open to Bengaluru too, and exclude crypto"* |
| `submit_feedback` | *"Thumbs up on this role — great tech stack"* |
| `tailor_resume_diff` | *"Tailor my resume for this job without making anything up"* |
| `career://profile`, `career://preferences`, `career://matches/latest` | Read-only context loaded straight into your AI chat |

---

## Quickstart ($0 Standalone Mode)

```bash
uv sync --dev
uv run pytest -v   # Runs all 11 tests (including 5 anti-hallucination tests)
```

Start locally on port `8002`:

```bash
MCP_BACKEND=fixture uv run uvicorn career_mcp.api.app:app --port 8002
curl http://localhost:8002/healthz
```

### Connect Cursor (`~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "career-mcp": {
      "url": "http://localhost:8002/mcp",
      "headers": {
        "Authorization": "Bearer pat_alice_demo"
      }
    }
  }
}
```

## Deep Dive
Want the full walkthrough of PAT isolation, the 3-gate verifier, cold-start safeguards, and YouTube videos? Read [`EXPLANATION.md`](./EXPLANATION.md).
