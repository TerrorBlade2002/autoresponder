from __future__ import annotations

import os
from pathlib import Path

import pytest
from core.config_objects import ClassificationConfig, PolicyConfig
from shared.config import load_yaml

# The /debug surface is off by default (prod-safe); the suite exercises it, so
# enable it for tests unless the environment explicitly says otherwise.
os.environ.setdefault("DEBUG_ENDPOINTS_ENABLED", "true")
# Hermetic tests: never let the suite talk to a real LLM, whatever .env says
# (a live OPENAI key in .env must not make tests slow, flaky, or billable).
# Real env vars beat .env in pydantic-settings, so this pins the provider.
os.environ.setdefault("LLM_PROVIDER", "mock")

ROOT = Path(__file__).resolve().parents[1]
EMAILS = Path(__file__).resolve().parent / "fixtures" / "emails"


@pytest.fixture
def load_email():
    def _load(name: str) -> str:
        return (EMAILS / name).read_text(encoding="utf-8")

    return _load


_TABLES = (
    "lead_events, classifications, outbound_messages, scheduled_jobs, "
    "email_messages, leads, mailboxes"
)


def _truncate(engine) -> None:
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {_TABLES} RESTART IDENTITY CASCADE"))


def _ensure_test_database(base_url: str, test_db: str) -> None:
    """Create the dedicated test database on demand (connecting to the 'postgres'
    maintenance DB), so the suite NEVER touches the dev/live database."""
    from sqlalchemy import create_engine, text

    admin = create_engine(f"{base_url}/postgres", isolation_level="AUTOCOMMIT", future=True)
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": test_db}
            ).first()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{test_db}"'))
    finally:
        admin.dispose()


@pytest.fixture
def db_engine():
    """Engine for a DEDICATED `<db>_test` database — pytest never truncates the
    dev/live DB. Tables are created from the models. Skips if Postgres is down."""
    from db import models  # noqa: F401 - registers all ORM tables
    from db.base import Base
    from shared.config import get_settings
    from sqlalchemy import create_engine, text

    base_url, _, db_name = get_settings().database_url.rpartition("/")
    test_db = f"{db_name}_test"
    try:
        _ensure_test_database(base_url, test_db)
        engine = create_engine(f"{base_url}/{test_db}", future=True)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        pytest.skip("Postgres not available")
    Base.metadata.create_all(engine)
    _truncate(engine)
    yield engine
    _truncate(engine)
    engine.dispose()


@pytest.fixture
def db_sessionmaker(db_engine):
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=db_engine, future=True, expire_on_commit=False)


@pytest.fixture
def policy_config() -> PolicyConfig:
    return PolicyConfig.from_dict(load_yaml(ROOT / "config" / "policy.yaml"))


@pytest.fixture
def classification_config() -> ClassificationConfig:
    return ClassificationConfig.from_dict(load_yaml(ROOT / "config" / "classification.yaml"))


@pytest.fixture
def orchestrator(db_sessionmaker, policy_config, classification_config):
    from harness.fake_mailbox import FakeMailboxConnector
    from orchestration.build import build_orchestrator
    from shared.config import get_settings
    from shared.time import FrozenClock

    return build_orchestrator(
        sessionmaker=db_sessionmaker,
        settings=get_settings(),
        policy_config=policy_config,
        classification_config=classification_config,
        mailbox=FakeMailboxConnector(),
        clock=FrozenClock(),
    )


@pytest.fixture
def scenario(orchestrator):
    from harness.scenario_runner import ScenarioRunner

    return ScenarioRunner(orchestrator)
