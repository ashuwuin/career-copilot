# Changelog

## [0.1.0] - 2026-12-01
- Initial stateless Streamable-HTTP `FastMCP` gateway mounted at `/mcp` (`stateless_http=True, json_response=True`).
- Added typed `RadarPort` and `AgentPort` with `http` (Bearer auth, 45s timeout, 502/503 single retry) and `fixture` backends.
- Added Bearer PAT middleware with `sha256`-keyed short TTL cache and `ContextVar` tenant scoping (zero `user_id` tool args).
- Added 3 MCP resources (`career://profile`, `career://preferences`, `career://matches/latest`) and 5 MCP tools (`search_opportunities`, `explain_fit`, `update_preferences`, `submit_feedback`, `tailor_resume_diff`).
- Implemented deterministic zero-fabrication `diff_verifier` (citation, numeric/metric, and entity/skill checks with max-1 retry and gap downgrade) and Markdown renderer.
- Added shallow `/healthz` (plus `?deep=true` diagnostic probe), multi-stage non-root `Dockerfile`, `docker-compose.yml`, and CI workflow.
