# Engineering Lessons Learned

1. **Prompting alone never stops resume metric fabrication.** Enforcing a deterministic Python verifier over a canonical `fact_ledger` (checking citations, numeric/percentage tokens, and newly introduced skills/entities) turns a probabilistic prompt into a hard guarantee—and downgrading unverified edits into `## Flagged Gaps` turns failures into helpful questions.
2. **Never let `/healthz` wake upstream free-tier services.** On Render Free (750 shared instance-hours/month), a deep health check on `career-mcp` would wake `job-radar` and `career-agent` on every platform probe. Keeping `/healthz` shallow and gating upstream probes behind `?deep=true` protects free-tier quota.
3. **Never expose `user_id` as an MCP tool argument.** Binding the verified `user_id` strictly inside a per-request `ContextVar` from the Bearer PAT middleware guarantees cross-tenant isolation even under prompt injection.
4. **Parallelize independent upstream reads (`asyncio.gather`).** Fetching `profile` + `preferences` (or `profile` + `job`) concurrently halves worst-case cold-start latency across sleeping PaaS containers.
