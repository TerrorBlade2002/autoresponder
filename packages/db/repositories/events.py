"""Lead event repository: the append-only audit trail."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import LeadEvent


def append(
    session: Session,
    *,
    lead_id: uuid.UUID,
    event_type: str,
    old_status: str | None = None,
    new_status: str | None = None,
    reason: str | None = None,
    message_id: uuid.UUID | None = None,
    metadata: dict | None = None,
) -> LeadEvent:
    event = LeadEvent(
        lead_id=lead_id,
        event_type=event_type,
        old_status=old_status,
        new_status=new_status,
        reason=reason,
        message_id=message_id,
        event_metadata=metadata,
    )
    session.add(event)
    return event


def timeline(session: Session, lead_id: uuid.UUID) -> list[LeadEvent]:
    return list(
        session.execute(
            select(LeadEvent)
            .where(LeadEvent.lead_id == lead_id)
            .order_by(LeadEvent.created_at)
        ).scalars()
    )
