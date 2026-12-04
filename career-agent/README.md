# `career-agent`

**A Telegram career assistant that actually remembers your rules across chats.**
Upload your PDF resume, tell it what you want in plain English (*"remote only, no crypto, min $170k"*), and get job matches that **never violate your dealbreakers** or repeat jobs you've already seen.

---

## How It Works (Visual Overview)

```mermaid
flowchart LR
    U["You on Telegram\n(Text or PDF Resume)"] --> R["Stage 1: Ordered Router\n1. Save Resume\n2. Update Preferences\n3. Log Feedback"]
    R --> M[("Memory\n• Versioned Resume\n• Active Preferences\n• Sent Matches")]
    R --> A["Stage 2: Bounded AI Loop\n(Max 4 Tool Steps)"]
    M --> A
    A --> S["job-radar Search\n(Dealbreakers locked server-side)"]
    S --> U
```

**Why two stages?**
If you send *"Here's my new resume, no fintech roles, show me matches"* in one message, Stage 1 guarantees your resume and *"no fintech"* rule are saved **before** Stage 2 searches for jobs.

---

## How Memory Works (No Accidental Wipes)

Most chat bots overwrite your preferences when you add a new one. `career-agent` splits memory into **single values** vs **lists** and keeps history:

```text
You: "no fintech"           ──► Excluded: [fintech]
You: "no crypto"            ──► Excluded: [fintech, crypto]    (keeps fintech!)
You: "fintech is fine now"  ──► Excluded: [crypto]             (removes only fintech!)
You: "open to Bengaluru"    ──► Locations: [remote_in, bengaluru_in]
```

If you say something contradictory (*"remote only"* + *"onsite Bengaluru"*), it flags the conflict and asks you to clarify instead of guessing.

---

## Quickstart ($0 Standalone Mode — No API Keys Needed)

```bash
uv sync --dev
uv run pytest -v                 # Runs 16 deterministic eval tests in <1s
uv run python evals/run_live.py  # Runs 5 golden scenarios x 3 runs (Krippendorff's α)
```

Start the API locally on port `8001`:

```bash
SEARCH_BACKEND=fixture STORAGE_BACKEND=memory uv run uvicorn career_agent.main:app --port 8001
curl http://localhost:8001/healthz
```

---

## Telegram Commands

| Command | What It Does |
| :--- | :--- |
| `/start` | Sets up your account |
| *(Upload PDF)* | Parses your resume into verified facts with `[Confirm & Save]` / `[Discard]` |
| `/profile` | Shows your active resume version and extracted skills |
| `/prefs` | Shows your current rules and dealbreakers |
| `/matches` | Fetches fresh matches with 👍 / 👎 feedback buttons |
| `/token` | Generates a Personal Access Token to connect **Cursor** or **Claude Desktop** (`career-mcp`) |

## Deep Dive
Want the full architecture, `fact_ledger` design, Redis budget, and YouTube references? Read [`EXPLANATION.md`](./EXPLANATION.md).
