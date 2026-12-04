"""Application settings loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for career-agent."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    search_backend: Literal["fixture", "http"] = Field(default="fixture")
    storage_backend: Literal["memory", "postgres"] = Field(default="memory")

    database_url: str = Field(default="postgresql://agent:agent@localhost:5432/career_agent")
    redis_url: str = Field(default="")

    service_api_key: str = Field(default="dev-agent-key")
    job_radar_url: str = Field(default="http://localhost:8000")
    job_radar_api_key: str = Field(default="dev-local-key")

    telegram_bot_token: str = Field(default="")
    telegram_webhook_secret: str = Field(default="dev-webhook-secret")

    openai_api_key: str = Field(default="")
    openai_chat_model: str = Field(default="gpt-4o-mini")

    redis_dedup_ttl_seconds: int = Field(default=86400, ge=60)
    redis_ctx_ttl_seconds: int = Field(default=7200, ge=60)
    log_level: str = Field(default="INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
