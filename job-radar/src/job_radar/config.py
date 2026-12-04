"""Application settings loaded from environment variables via Pydantic BaseSettings."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for job-radar."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="postgresql://radar:radar@localhost:5432/job_radar",
        description="PostgreSQL 17 connection URI with pgvector >= 0.8.0",
    )
    service_api_key: str = Field(
        default="dev-local-key",
        description="Bearer token required on all /v1/* endpoints",
    )

    openai_api_key: str = Field(default="", description="OpenAI API key for enrichment & Stage C")
    openai_chat_model: str = Field(default="gpt-4o-mini")
    openai_embedding_model: str = Field(default="text-embedding-3-small")
    openai_embedding_dimensions: int = Field(default=512, ge=64, le=1536)

    enrichment_concurrency: int = Field(default=5, ge=1, le=20)
    http_timeout_seconds: float = Field(default=20.0, gt=0)
    lever_rate_limit_rps: float = Field(default=8.0, gt=0)
    log_level: str = Field(default="INFO")

    hnsw_max_scan_tuples: int = Field(default=20000, ge=1000)
    hnsw_scan_mem_multiplier: int = Field(default=2, ge=1, le=16)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
