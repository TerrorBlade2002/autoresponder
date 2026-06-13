"""SQLAlchemy engine/session/base. Engine is built from Settings (config-driven).

The default engine is a cached process singleton (one pool per process — /ready
and every composition path share it). `get_sessionmaker(engine)` returns a NEW
sessionmaker bound to that engine instead of mutating shared global state, so a
caller with its own engine can never silently rebind everyone else's sessions.
"""
from __future__ import annotations

from functools import lru_cache

from shared.config import get_settings
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


@lru_cache
def _default_engine():
    return create_engine(get_settings().database_url, pool_pre_ping=True, future=True)


def make_engine(url: str | None = None):
    if url is None:
        return _default_engine()
    return create_engine(url, pool_pre_ping=True, future=True)


def get_sessionmaker(engine=None):
    return sessionmaker(
        bind=engine or _default_engine(), autoflush=False, autocommit=False, future=True
    )
