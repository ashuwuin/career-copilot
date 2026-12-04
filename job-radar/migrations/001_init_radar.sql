-- Idempotent initial migration for job-radar (radar.* isolated schema)
-- Requires PostgreSQL 17 and pgvector >= 0.8.0 (for hnsw.iterative_scan)

CREATE SCHEMA IF NOT EXISTS radar;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Registry of monitored ATS job boards
CREATE TABLE IF NOT EXISTS radar.companies (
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

-- 2. Canonical normalized job postings, FTS tsvector, and 512-dim embeddings
CREATE TABLE IF NOT EXISTS radar.jobs (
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

-- 3. Per-company ingest audit trail guaranteeing safe soft-deletion
CREATE TABLE IF NOT EXISTS radar.job_ingest_runs (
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

-- Indexes on radar.jobs
-- Lexical full-text search (GIN)
CREATE INDEX IF NOT EXISTS jobs_search_tsv_gin
    ON radar.jobs USING gin (search_tsv);

-- Array overlap filters for locations & excluded industries (GIN)
CREATE INDEX IF NOT EXISTS jobs_locations_gin
    ON radar.jobs USING gin (locations_normalized);

CREATE INDEX IF NOT EXISTS jobs_industry_tags_gin
    ON radar.jobs USING gin (industry_tags);

-- Partial HNSW index over active jobs only (smaller RAM footprint, cleaner graph)
CREATE INDEX IF NOT EXISTS jobs_embedding_active_hnsw
    ON radar.jobs USING hnsw (embedding vector_cosine_ops)
    WHERE is_active = true;

-- Selective B-tree indexes for Stage A scalar dealbreakers
CREATE INDEX IF NOT EXISTS jobs_active_workplace_country_idx
    ON radar.jobs (is_active, workplace_type, country_code);

CREATE INDEX IF NOT EXISTS jobs_active_salary_usd_idx
    ON radar.jobs (is_active, salary_max_usd);

CREATE INDEX IF NOT EXISTS jobs_company_name_norm_idx
    ON radar.jobs (company_name_norm);

-- Lookup index for ingest run history
CREATE INDEX IF NOT EXISTS job_ingest_runs_company_started_idx
    ON radar.job_ingest_runs (company_id, started_at DESC);
