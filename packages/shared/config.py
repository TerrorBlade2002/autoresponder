"""Layered, typed configuration. NO business value is hardcoded in source.

Precedence (low -> high): YAML config files -> environment variables -> .env.
`Settings` holds process/infra + connector selection; the richer policy and
classification settings are loaded from YAML into typed objects so the pure
core never reads env or files directly (it receives config as arguments).
"""
from __future__ import annotations

from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnv(str, Enum):
    local = "local"
    dev = "dev"
    prod = "prod"


class Settings(BaseSettings):
    """Process-level settings + connector selection (the swap points)."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_env: AppEnv = AppEnv.local
    log_level: str = "INFO"
    log_json: bool = False
    # Safe-by-default: /debug/* (inject-reply, advance-clock...) must be opted
    # into explicitly (.env sets true for local dev/demo; never in prod).
    debug_endpoints_enabled: bool = False
    clock_mode: str = "system"  # system | frozen (frozen for local/debug demos)
    # When set, Pub/Sub push must call /webhooks/gmail?token=<value> (configure
    # the push subscription endpoint URL accordingly). Empty = no check.
    webhook_shared_token: str = ""
    # Execution model: sync = inline webhook + apps/scheduler loop (default);
    # celery = enqueue to Redis, run apps.worker.celery_app worker + beat.
    processing_mode: str = "sync"  # sync | celery

    # Postgres
    postgres_user: str = "mosaic"
    postgres_password: str = "mosaic"
    postgres_db: str = "mosaic"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Redis
    redis_host: str = "localhost"
    redis_port: int = 6379

    # Config file paths
    policy_config_path: str = "config/policy.yaml"
    classification_config_path: str = "config/classification.yaml"
    templates_config_path: str = "config/templates.yaml"

    # Connector selection — swap implementations without touching core.
    mailbox_provider: str = "fake"
    classifier_strategy: str = "hybrid"
    llm_provider: str = "mock"
    crm_provider: str = "mock"
    validation_provider: str = "noop"

    # LLM creds (only when provider != mock)
    openai_api_key: str = ""
    gemini_api_key: str = ""

    # Gmail (only when mailbox_provider == gmail)
    gmail_token_path: str = "secrets/gmail_token.json"
    gmail_user_email: str = ""
    gmail_pubsub_topic: str = ""           # for users.watch (push + pull both need it)
    gmail_pubsub_subscription: str = ""    # projects/<p>/subscriptions/<s> for PULL ingestion

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/0"


def load_yaml(path: str | Path) -> dict[str, Any]:
    """Load a YAML config file into a plain dict (empty dict if missing)."""
    p = Path(path)
    if not p.exists():
        return {}
    with p.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache
def get_settings() -> Settings:
    return Settings()
