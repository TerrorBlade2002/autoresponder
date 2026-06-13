"""Email message repository: inbox dedup + inbound/outbound inserts."""
from __future__ import annotations

import uuid
from datetime import datetime

from core.domain.enums import Direction
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import EmailMessage


def exists(session: Session, mailbox_id: uuid.UUID, provider_message_id: str) -> bool:
    return session.execute(
        select(EmailMessage.id).where(
            EmailMessage.mailbox_id == mailbox_id,
            EmailMessage.provider_message_id == provider_message_id,
        )
    ).first() is not None


def insert_inbound(
    session: Session,
    *,
    mailbox_id: uuid.UUID,
    provider_message_id: str,
    provider_thread_id: str,
    sender_email: str | None,
    sender_name: str | None,
    subject: str | None,
    raw_body: str,
    cleaned_body: str | None,
    received_at: datetime,
) -> EmailMessage:
    msg = EmailMessage(
        mailbox_id=mailbox_id,
        provider_message_id=provider_message_id,
        provider_thread_id=provider_thread_id,
        sender_email=sender_email,
        sender_name=sender_name,
        subject=subject,
        raw_body=raw_body,
        cleaned_body=cleaned_body,
        received_at=received_at,
        direction=Direction.INBOUND.value,
    )
    session.add(msg)
    session.flush()
    return msg


def insert_outbound(
    session: Session,
    *,
    mailbox_id: uuid.UUID,
    provider_message_id: str,
    provider_thread_id: str,
    body: str,
    sent_at: datetime,
) -> EmailMessage:
    msg = EmailMessage(
        mailbox_id=mailbox_id,
        provider_message_id=provider_message_id,
        provider_thread_id=provider_thread_id,
        sender_email=None,
        subject=None,
        raw_body=body,
        cleaned_body=body,
        received_at=sent_at,
        direction=Direction.OUTBOUND.value,
    )
    session.add(msg)
    session.flush()
    return msg
