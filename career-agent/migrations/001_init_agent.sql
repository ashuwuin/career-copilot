-- Idempotent initial migration for career-agent (agent.* isolated schema)
-- Zero cross-database foreign keys to radar.*

CREATE SCHEMA IF NOT EXISTS agent;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Users (telegram_user_id nullable so MCP-only users can exist)
CREATE TABLE IF NOT EXISTS agent.users (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_user_id BIGINT UNIQUE NULL,
    telegram_chat_id BIGINT NULL,
    digest_enabled   BOOLEAN NOT NULL DEFAULT false,
    timezone         TEXT NOT NULL DEFAULT 'UTC',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Canonical identity & PAT mapping across Telegram and MCP
CREATE TABLE IF NOT EXISTS agent.user_auth_identities (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE,
    provider         TEXT NOT NULL CHECK (provider IN ('pat', 'telegram', 'oauth')),
    external_subject TEXT,
    token_hash       TEXT UNIQUE,
    scopes           TEXT[] NOT NULL DEFAULT '{read,write}',
    expires_at       TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. Versioned candidate profiles + deterministic fact_ledger
CREATE TABLE IF NOT EXISTS agent.candidate_profiles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE,
    version         INT NOT NULL,
    raw_resume_text TEXT NOT NULL,
    structured_json JSONB NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_profile_per_user
    ON agent.candidate_profiles(user_id)
    WHERE is_active = true;

-- 4. Typed scalar/set preference facts with non-destructive supersession
CREATE TABLE IF NOT EXISTS agent.preference_facts (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE,
    category               TEXT NOT NULL CHECK (category IN ('goal', 'dealbreaker', 'constraint')),
    cardinality            TEXT NOT NULL CHECK (cardinality IN ('scalar', 'set')),
    key                    TEXT NOT NULL,
    item_norm              TEXT NOT NULL,
    value_json             JSONB NOT NULL,
    confidence             FLOAT NOT NULL,
    source_message_id      TEXT,
    status                 TEXT NOT NULL CHECK (status IN ('active', 'superseded')) DEFAULT 'active',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_at          TIMESTAMPTZ NULL,
    superseded_by_fact_id  UUID NULL REFERENCES agent.preference_facts(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_pref_fact
    ON agent.preference_facts(user_id, category, key, item_norm)
    WHERE status = 'active';

-- 5. Sent matches (stores job_id UUID + lightweight snapshot, no FK to radar.jobs)
CREATE TABLE IF NOT EXISTS agent.sent_matches (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id             UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE,
    job_id              UUID NOT NULL,
    job_snapshot        JSONB NOT NULL,
    telegram_message_id BIGINT,
    rank                INT NOT NULL,
    match_run_id        UUID NOT NULL,
    fit_reasons         JSONB NOT NULL DEFAULT '[]',
    sent_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, job_id)
);

-- 6. Cross-channel match feedback (telegram | mcp)
CREATE TABLE IF NOT EXISTS agent.match_feedback (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES agent.users(id) ON DELETE CASCADE,
    job_id      UUID NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('telegram', 'mcp')),
    sentiment   TEXT NOT NULL CHECK (sentiment IN ('up', 'down')),
    reason_code TEXT,
    notes       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 7. Automated evaluation run history
CREATE TABLE IF NOT EXISTS agent.eval_runs (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    git_sha            TEXT NOT NULL,
    tier               TEXT NOT NULL CHECK (tier IN ('mock', 'live')),
    metrics_json       JSONB NOT NULL,
    krippendorff_alpha FLOAT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 8. Lightweight Postgres job queue (avoids Redis polling loops on Upstash Free)
CREATE TABLE IF NOT EXISTS agent.job_queue (
    id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_type TEXT NOT NULL,
    payload   JSONB NOT NULL,
    status    TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'failed')),
    run_after TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_job_queue_pending
    ON agent.job_queue(status, run_after)
    WHERE status = 'pending';
