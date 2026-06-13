"""ORM models — the 7 tables + the Opus reliability deltas (CLAUDE.md §6).

Reliability spine constraints:
- email_messages: UNIQUE(mailbox_id, provider_message_id)   -> inbox dedup
- leads:          UNIQUE(mailbox_id, provider_thread_id)    -> one lead per thread
- outbound_messages (OUTBOX): UNIQUE(lead_id, stage)        -> stage fires once
- scheduled_jobs: partial UNIQUE(lead_id, job_type) WHERE status='pending'
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class Mailbox(TimestampMixin, Base):
    __tablename__ = "mailboxes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)  # gmail now
    email_address: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_history_id: Mapped[str | None] = mapped_column(String(64))
    watch_expiration_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Per-mailbox OAuth token file — mailbox identity is DATA, not process config,
    # so one process serves all 3 inboxes (falls back to GMAIL_TOKEN_PATH).
    token_path: Mapped[str | None] = mapped_column(String(512))


class EmailMessage(TimestampMixin, Base):
    __tablename__ = "email_messages"
    __table_args__ = (
        UniqueConstraint("mailbox_id", "provider_message_id", name="uq_inbox_dedup"),
        Index("ix_email_messages_thread", "mailbox_id", "provider_thread_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mailboxes.id"), nullable=False)
    provider_message_id: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sender_email: Mapped[str | None] = mapped_column(String(320))
    sender_name: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(Text)
    raw_body: Mapped[str | None] = mapped_column(Text)
    cleaned_body: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    direction: Mapped[str] = mapped_column(String(10), nullable=False)  # inbound/outbound


_LEAD_STATUSES = (
    "new", "not_interested", "details_complete", "awaiting_details", "followup_sent",
    "partial_details", "needs_human", "closed_no_response", "failed",
)


class Lead(TimestampMixin, Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("mailbox_id", "provider_thread_id", name="uq_one_lead_per_thread"),
        # DB-enforced canonical vocabulary: status drift is a bug, catch it here.
        CheckConstraint(
            "status IN ({})".format(", ".join(f"'{s}'" for s in _LEAD_STATUSES)),
            name="ck_leads_status_canonical",
        ),
        Index("ix_leads_status", "status"),
        Index("ix_leads_next_followup", "next_followup_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mailboxes.id"), nullable=False)
    provider_thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    creator_email: Mapped[str | None] = mapped_column(String(320))
    creator_name: Mapped[str | None] = mapped_column(String(255))

    status: Mapped[str] = mapped_column(String(40), nullable=False, default="new")
    stop_reason: Mapped[str | None] = mapped_column(String(60))

    whatsapp_present: Mapped[bool] = mapped_column(Boolean, default=False)
    address_present: Mapped[bool] = mapped_column(Boolean, default=False)
    whatsapp_raw: Mapped[str | None] = mapped_column(Text)
    whatsapp_normalized: Mapped[str | None] = mapped_column(String(32))
    address_raw: Mapped[str | None] = mapped_column(Text)

    followup_count: Mapped[int] = mapped_column(Integer, default=0)
    automated_message_count: Mapped[int] = mapped_column(Integer, default=0)

    last_inbound_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_outbound_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_followup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    requires_human_review: Mapped[bool] = mapped_column(Boolean, default=False)

    # CRM seam
    crm_sync_status: Mapped[str] = mapped_column(String(20), default="not_required")
    crm_lead_id: Mapped[str | None] = mapped_column(String(255))
    crm_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Opus deltas
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # optimistic lock
    retention_delete_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list[LeadEvent]] = relationship(back_populates="lead")

    __mapper_args__ = {"version_id_col": version}


class LeadEvent(Base):
    __tablename__ = "lead_events"
    __table_args__ = (Index("ix_lead_events_lead", "lead_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leads.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    old_status: Mapped[str | None] = mapped_column(String(40))
    new_status: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str | None] = mapped_column(String(60))
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("email_messages.id"))
    event_metadata: Mapped[dict | None] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    lead: Mapped[Lead] = relationship(back_populates="events")


class Classification(Base):
    __tablename__ = "classifications"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("email_messages.id"))
    lead_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("leads.id"))
    intent: Mapped[str] = mapped_column(String(40), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    model_provider: Mapped[str | None] = mapped_column(String(40))
    model_name: Mapped[str | None] = mapped_column(String(80))
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    whatsapp_present: Mapped[bool | None] = mapped_column(Boolean)
    address_present: Mapped[bool | None] = mapped_column(Boolean)
    extracted_json: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OutboundMessage(TimestampMixin, Base):
    """The OUTBOX. UNIQUE(lead_id, stage) makes each automated stage fire once."""

    __tablename__ = "outbound_messages"
    __table_args__ = (
        UniqueConstraint("lead_id", "stage", name="uq_outbox_lead_stage"),
        UniqueConstraint("idempotency_key", name="uq_outbox_idempotency"),
        CheckConstraint(
            "send_status IN ('pending', 'sent', 'failed')",
            name="ck_outbox_send_status_canonical",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leads.id"), nullable=False)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mailboxes.id"), nullable=False)
    stage: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)

    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    provider_thread_id: Mapped[str | None] = mapped_column(String(255))
    template_key: Mapped[str | None] = mapped_column(String(80))
    template_version: Mapped[str | None] = mapped_column(String(20))
    body: Mapped[str | None] = mapped_column(Text)

    send_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/sent/failed
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class ScheduledJob(TimestampMixin, Base):
    """Scheduler source of truth. Partial unique index prevents double-scheduling
    a pending job of the same type for one lead (created in the migration).
    """

    __tablename__ = "scheduled_jobs"
    __table_args__ = (
        Index(
            "uq_one_pending_job_per_lead_type",
            "lead_id",
            "job_type",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_scheduled_jobs_due", "run_at", "status"),
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_jobs_status_canonical",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leads.id"), nullable=False)
    job_type: Mapped[str] = mapped_column(String(30), nullable=False)  # followup/closure check
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
