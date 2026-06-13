"""Read/admin API: list leads (filter by status), lead detail (with timeline,
classifications, outbound), and an analytics funnel. Backed by Postgres.
"""
from __future__ import annotations

import uuid

from db.models import Classification, Lead, OutboundMessage
from db.repositories import events as events_repo
from db.repositories import leads as leads_repo
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

router = APIRouter(tags=["leads"])


def _sm():
    from apps.api.composition import get_orchestrator

    return get_orchestrator().sm


def _summary(lead: Lead) -> dict:
    return {
        "id": str(lead.id),
        "status": lead.status,
        "stop_reason": lead.stop_reason,
        "creator_email": lead.creator_email,
        "provider_thread_id": lead.provider_thread_id,
        "whatsapp_present": lead.whatsapp_present,
        "address_present": lead.address_present,
        "followup_count": lead.followup_count,
        "automated_message_count": lead.automated_message_count,
        "requires_human_review": lead.requires_human_review,
        "crm_sync_status": lead.crm_sync_status,
        "created_at": lead.created_at.isoformat() if lead.created_at else None,
    }


@router.get("/leads")
def list_leads(
    status: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    with _sm()() as s:
        rows = leads_repo.list_leads(s, status=status, limit=limit, offset=offset)
        return {"count": len(rows), "leads": [_summary(r) for r in rows]}


@router.get("/leads/{lead_id}")
def get_lead(lead_id: str) -> dict:
    with _sm()() as s:
        lead = s.get(Lead, uuid.UUID(lead_id))
        if lead is None:
            raise HTTPException(404, "lead not found")
        classifications = list(
            s.execute(
                select(Classification).where(Classification.lead_id == lead.id)
            ).scalars()
        )
        outbound = list(
            s.execute(
                select(OutboundMessage).where(OutboundMessage.lead_id == lead.id)
            ).scalars()
        )
        return {
            **_summary(lead),
            "whatsapp_raw": lead.whatsapp_raw,
            "address_raw": lead.address_raw,
            "crm_lead_id": lead.crm_lead_id,
            "next_followup_at": (
                lead.next_followup_at.isoformat() if lead.next_followup_at else None
            ),
            "timeline": [
                {
                    "event_type": e.event_type,
                    "new_status": e.new_status,
                    "reason": e.reason,
                    "metadata": e.event_metadata,
                    "created_at": e.created_at.isoformat() if e.created_at else None,
                }
                for e in events_repo.timeline(s, lead.id)
            ],
            "classifications": [
                {"intent": c.intent, "confidence": c.confidence, "model_provider": c.model_provider}
                for c in classifications
            ],
            "outbound": [
                {"stage": o.stage, "send_status": o.send_status, "template_key": o.template_key}
                for o in outbound
            ],
        }


@router.get("/analytics/funnel")
def funnel() -> dict:
    with _sm()() as s:
        return leads_repo.funnel_counts(s)
