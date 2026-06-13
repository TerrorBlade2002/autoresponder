"""Outbox repository — the transactional outbox for sends. enqueue() is
idempotent per (lead_id, stage); the relay later performs the real send.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from core.domain.enums import OutboundStatus
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import OutboundMessage


def lead_ids_with_pending(
    session: Session, *, max_attempts: int, limit: int = 50
) -> list[uuid.UUID]:
    """Leads with a still-retryable pending send (attempts < max). The relay sweep
    iterates these. Distinct lead ids, oldest first."""
    return list(
        session.execute(
            select(OutboundMessage.lead_id)
            .where(
                OutboundMessage.send_status == OutboundStatus.PENDING.value,
                OutboundMessage.attempts < max_attempts,
            )
            .distinct()
            .limit(limit)
        ).scalars()
    )


def exhausted(session: Session, *, max_attempts: int) -> list[OutboundMessage]:
    """Pending sends that have hit the attempt cap — to be dead-lettered."""
    return list(
        session.execute(
            select(OutboundMessage).where(
                OutboundMessage.send_status == OutboundStatus.PENDING.value,
                OutboundMessage.attempts >= max_attempts,
            )
        ).scalars()
    )


def record_failed_attempt(session: Session, row: OutboundMessage, *, error: str) -> None:
    """Transient send failure: count the attempt but keep the row PENDING so the
    relay sweep retries it (vs mark_failed, which is terminal)."""
    row.error_message = error
    row.attempts = (row.attempts or 0) + 1


def enqueue(
    session: Session,
    *,
    lead_id: uuid.UUID,
    mailbox_id: uuid.UUID,
    provider_thread_id: str,
    stage: str,
    template_key: str,
    template_version: str,
    body: str,
) -> OutboundMessage | None:
    """Insert a pending outbox row. Returns None if this stage is already
    enqueued/sent for the lead (idempotent under retries)."""
    existing = session.execute(
        select(OutboundMessage).where(
            OutboundMessage.lead_id == lead_id, OutboundMessage.stage == stage
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None
    row = OutboundMessage(
        lead_id=lead_id,
        mailbox_id=mailbox_id,
        provider_thread_id=provider_thread_id,
        stage=stage,
        idempotency_key=f"{lead_id}:{stage}",
        template_key=template_key,
        template_version=template_version,
        body=body,
        send_status=OutboundStatus.PENDING.value,
    )
    session.add(row)
    session.flush()
    return row


def pending_for_lead(session: Session, lead_id: uuid.UUID) -> list[OutboundMessage]:
    return list(
        session.execute(
            select(OutboundMessage)
            .where(
                OutboundMessage.lead_id == lead_id,
                OutboundMessage.send_status == OutboundStatus.PENDING.value,
            )
            .order_by(OutboundMessage.created_at)  # Stage-1 before Stage-2
        ).scalars()
    )


def mark_sent(
    session: Session, row: OutboundMessage, *, provider_message_id: str, when: datetime
) -> None:
    row.send_status = OutboundStatus.SENT.value
    row.provider_message_id = provider_message_id
    row.sent_at = when


def mark_failed(session: Session, row: OutboundMessage, *, error: str) -> None:
    row.send_status = OutboundStatus.FAILED.value
    row.error_message = error
    row.attempts = (row.attempts or 0) + 1
