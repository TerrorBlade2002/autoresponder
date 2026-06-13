"""Liveness/readiness. Readiness checks Postgres connectivity."""
from __future__ import annotations

from db.base import make_engine
from fastapi import APIRouter
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/ready")
def ready() -> dict:
    try:
        engine = make_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ready", "db": "ok"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "db": f"error: {exc.__class__.__name__}"}
