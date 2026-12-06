from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://switchboard:switchboard@localhost:5432/switchboard"

    llm_provider: Literal["fake", "real"] = "fake"
    supervisor_model: str = "anthropic:claude-haiku-5-5"
    specialist_model: str = "anthropic:claude-sonnet-5-5"
    memory_model: str = "anthropic:claude-haiku-5-5"
    llm_fallback_model: str | None = None
    llm_timeout_s: float = 60
    llm_max_retries: int = 2
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    embeddings_provider: Literal["openai", "fake"] = "fake"

    auto_refund_limit_cents: int = 5000
    max_hops: int = 3
    worker_concurrency: int = 4
    worker_poll_interval: float = 1.0
    run_timeout_s: int = 300
    reap_grace_s: int = 60
    max_attempts: int = 3
    shutdown_grace_s: int = 30

    api_keys: str = ""
    allow_no_auth: bool = False
    cors_origins: str = ""
    log_level: str = "INFO"
    log_json: bool = Field(default=False)

    @property
    def api_key_list(self) -> list[str]:
        return [key.strip() for key in self.api_keys.split(",") if key.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


# USD per million (input, output) tokens, matched by model-name prefix. Models missing here are
# recorded with zero cost.
MODEL_PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "fake-chat": (1.0, 2.0),
    "claude-haiku-5-5": (1.0, 5.0),
    "claude-sonnet-5-5": (3.0, 15.0),
}
