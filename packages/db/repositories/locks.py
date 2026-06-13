"""Per-lead Postgres advisory lock — serializes the inbound processor against the
follow-up sweeper so two workers can't mutate one lead concurrently. Transaction-
scoped: released automatically at commit/rollback.
"""
from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session


def advisory_xact_lock(session: Session, lead_id: uuid.UUID) -> None:
    # Map the UUID to a signed 64-bit key for pg_advisory_xact_lock.
    key = int.from_bytes(lead_id.bytes[:8], "big", signed=True)
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
