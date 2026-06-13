"""Lead repository: get-or-create per (mailbox, thread), and snapshot -> LeadState."""
from __future__ import annotations

import uuid

from core.domain.enums import LeadStatus
from core.domain.models import LeadState
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import Lead

from .locks import advisory_xact_lock


def get_or_create(
    session: Session,
    *,
    mailbox_id: uuid.UUID,
    provider_thread_id: str,
    creator_email: str | None = None,
    creator_name: str | None = None,
) -> Lead:
    def _find() -> Lead | None:
        return session.execute(
            select(Lead).where(
                Lead.mailbox_id == mailbox_id,
                Lead.provider_thread_id == provider_thread_id,
            )
        ).scalar_one_or_none()

    lead = _find()
    if lead is None:
        try:
            # Savepoint guard: two first-messages on one thread can race here;
            # uq_one_lead_per_thread fires for the loser, who adopts the winner's
            # lead instead of failing the whole ingest.
            with session.begin_nested():
                lead = Lead(
                    mailbox_id=mailbox_id,
                    provider_thread_id=provider_thread_id,
                    creator_email=creator_email,
                    creator_name=creator_name,
                    status=LeadStatus.NEW.value,
                )
                session.add(lead)
                session.flush()
        except IntegrityError:
            lead = _find()
    return lead


def get_locked(session: Session, lead_id: uuid.UUID) -> Lead | None:
    advisory_xact_lock(session, lead_id)
    return session.get(Lead, lead_id)


def list_leads(
    session: Session, *, status: str | None = None, limit: int = 50, offset: int = 0
) -> list[Lead]:
    query = select(Lead).order_by(Lead.created_at.desc())
    if status:
        query = query.where(Lead.status == status)
    return list(session.execute(query.limit(limit).offset(offset)).scalars())


def funnel_counts(session: Session) -> dict[str, dict[str, int]]:
    """Counts grouped by status and by stop_reason — the analytics funnel."""
    by_status = {
        s: n
        for s, n in session.execute(select(Lead.status, func.count()).group_by(Lead.status)).all()
    }
    by_stop_reason = {
        (r or "none"): n
        for r, n in session.execute(
            select(Lead.stop_reason, func.count()).group_by(Lead.stop_reason)
        ).all()
    }
    total = session.execute(select(func.count()).select_from(Lead)).scalar_one()
    return {"total": total, "by_status": by_status, "by_stop_reason": by_stop_reason}


def to_state(lead: Lead) -> LeadState:
    return LeadState(
        status=LeadStatus(lead.status),
        followup_count=lead.followup_count,
        automated_message_count=lead.automated_message_count,
        whatsapp_present=lead.whatsapp_present,
        address_present=lead.address_present,
        last_inbound_message_at=lead.last_inbound_message_at,
        last_outbound_message_at=lead.last_outbound_message_at,
        next_followup_at=lead.next_followup_at,
    )
