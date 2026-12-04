"""Pydantic Settings configuration for career-mcp."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mcp_backend: Literal["fixture", "http"] = Field(default="fixture")

    job_radar_url: str = Field(default="http://localhost:8000")
    job_radar_api_key: str = Field(default="dev-local-key")

    career_agent_url: str = Field(default="http://localhost:8001")
    career_agent_api_key: str = Field(default="dev-agent-key")

    pat_cache_ttl_seconds: int = Field(default=45, ge=5, le=300)

    openai_api_key: str = Field(default="")
    openai_chat_model: str = Field(default="gpt-4o-mini")
    log_level: str = Field(default="INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
