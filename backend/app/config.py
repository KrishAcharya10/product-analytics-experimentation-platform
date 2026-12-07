"""Runtime configuration. All values can be overridden with PA_* environment variables."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PA_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg2://analytics@localhost:5433/pa"

    # --- ingestion -----------------------------------------------------
    max_batch_size: int = 1000
    max_event_bytes: int = 32_768
    # Events whose timestamp is further in the future than this are rejected (client clock skew).
    max_future_skew_s: int = 300
    # Events older than this are rejected outright (beyond analytical retention).
    max_event_age_days: int = 730
    # Events received more than this after they happened are accepted but flagged late.
    late_threshold_s: int = 6 * 3600
    # Token bucket per client: sustained events/sec and burst capacity.
    rate_limit_events_per_s: float = 5000.0
    rate_limit_burst: float = 20000.0
    rate_limit_enabled: bool = True
    # Optional shared write key; empty disables the check (local development).
    write_key: str = ""

    # --- privacy -------------------------------------------------------
    # Salt for hashing deleted user ids. Override in any shared deployment.
    privacy_salt: str = "local-dev-salt"
    raw_retention_days: int = 400
    invalid_retention_days: int = 30

    # --- cors ----------------------------------------------------------
    cors_origins: str = "http://localhost:5173,http://localhost:8080"


@lru_cache
def get_settings() -> Settings:
    return Settings()
