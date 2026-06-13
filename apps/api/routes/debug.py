"""Debug/test surface — drive the whole pipeline over HTTP with no real Gmail,
no real LLM, and no real 1-day wait. Flag-gated by DEBUG_ENDPOINTS_ENABLED.
"""
from __future__ import annotations

import uuid

from core.config_objects import ClassificationConfig, PolicyConfig
from db.models import Mailbox
from db.repositories import events as events_repo
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from shared.config import get_settings, load_yaml
from shared.time import FrozenClock
from sqlalchemy import select

router = APIRouter()


def _orch():
    """Resolve the orchestrator lazily so tests can override it."""
    from apps.api.composition import get_orchestrator

    return get_orchestrator()


class InjectReplyRequest(BaseModel):
    thread_id: str
    body: str
    message_id: str | None = None
    mailbox_email: str = "brand@gmail.com"
    sender_email: str = "creator@example.com"


class AdvanceClockRequest(BaseModel):
    minutes: int = 0
    hours: int = 0
    days: int = 0


class ReconcileRequest(BaseModel):
    history_id: str
    email: str | None = None  # defaults to GMAIL_USER_EMAIL


def _get_or_create_mailbox(session, email: str) -> uuid.UUID:
    mb = session.execute(
        select(Mailbox).where(Mailbox.email_address == email)
    ).scalar_one_or_none()
    if mb is None:
        mb = Mailbox(provider="gmail", email_address=email)
        session.add(mb)
        session.commit()
    return mb.id


@router.get("/config")
def show_config() -> dict:
    """Echo the effective (config-driven) settings — proves nothing is hardcoded."""
    s = get_settings()
    policy = PolicyConfig.from_dict(load_yaml(s.policy_config_path))
    clf = ClassificationConfig.from_dict(load_yaml(s.classification_config_path))
    return {
        "connectors": {
            "mailbox_provider": s.mailbox_provider,
            "classifier_strategy": s.classifier_strategy,
            "llm_provider": s.llm_provider,
            "crm_provider": s.crm_provider,
            "validation_provider": s.validation_provider,
        },
        "clock_mode": s.clock_mode,
        "cadence": policy.cadence.__dict__,
        "rules": policy.rules.__dict__,
        "reply_parser": clf.reply_parser,
        "classifier_strategy_effective": clf.strategy,
    }


@router.post("/inject-reply")
def inject_reply(req: InjectReplyRequest) -> dict:
    orch = _orch()
    with orch.sm() as s:
        mailbox_id = _get_or_create_mailbox(s, req.mailbox_email)
    result = orch.ingest_and_process(
        mailbox_id=mailbox_id,
        provider_message_id=req.message_id or f"msg_{uuid.uuid4().hex[:10]}",
        provider_thread_id=req.thread_id,
        raw_body=req.body,
        sender_email=req.sender_email,
    )
    return {
        "lead_id": str(result.lead_id) if result.lead_id else None,
        "status": result.status,
        "decision": result.decision,
        "duplicate": result.duplicate,
    }


@router.post("/advance-clock")
def advance_clock(req: AdvanceClockRequest) -> dict:
    orch = _orch()
    if not isinstance(orch.clock, FrozenClock):
        raise HTTPException(400, "Clock is not frozen; set CLOCK_MODE=frozen to fast-forward.")
    now = orch.clock.advance(minutes=req.minutes, hours=req.hours, days=req.days)
    return {"now": now.isoformat()}


@router.post("/run-due-jobs")
def run_due_jobs() -> dict:
    results = _orch().run_due_jobs()
    return {
        "ran": len(results),
        "jobs": [
            {"lead_id": str(r.lead_id), "outcome": r.outcome, "error": r.error}
            for r in results
        ],
    }


@router.get("/lead/{lead_id}/timeline")
def lead_timeline(lead_id: str) -> dict:
    orch = _orch()
    with orch.sm() as s:
        rows = events_repo.timeline(s, uuid.UUID(lead_id))
        return {
            "lead_id": lead_id,
            "events": [
                {
                    "event_type": e.event_type,
                    "old_status": e.old_status,
                    "new_status": e.new_status,
                    "reason": e.reason,
                    "metadata": e.event_metadata,
                    "created_at": e.created_at.isoformat() if e.created_at else None,
                }
                for e in rows
            ],
        }


# --- Live-Gmail testing helpers (only meaningful when MAILBOX_PROVIDER=gmail) ---
def _require_gmail():
    s = get_settings()
    if s.mailbox_provider != "gmail":
        raise HTTPException(400, "MAILBOX_PROVIDER must be 'gmail' for /debug/gmail/*")
    return s


@router.post("/gmail/poll")
def gmail_poll(email: str | None = None) -> dict:
    """Process the inbox's current unread messages now — lets you test the live
    inbound→Stage-1 path WITHOUT a Pub/Sub subscription (just send + poll).
    `?email=` polls a specific registered mailbox (default: GMAIL_USER_EMAIL)."""
    s = _require_gmail()
    from apps.api.composition import build_gmail_ingestion

    processed = build_gmail_ingestion().poll(email_address=email or s.gmail_user_email)
    return {"processed": processed}


@router.post("/gmail/reconcile")
def gmail_reconcile(req: ReconcileRequest) -> dict:
    """Manually trigger a history.list reconcile (simulate a Pub/Sub push)."""
    s = _require_gmail()
    from apps.api.composition import build_gmail_ingestion

    processed = build_gmail_ingestion().reconcile(
        email_address=req.email or s.gmail_user_email, history_id=req.history_id
    )
    return {"processed": processed}


@router.post("/gmail/watch")
def gmail_watch() -> dict:
    """Start/renew the Gmail push watch for the configured mailbox + topic."""
    s = _require_gmail()
    if not s.gmail_pubsub_topic:
        raise HTTPException(400, "GMAIL_PUBSUB_TOPIC is not set")
    from connectors.gmail.auth import build_service
    from connectors.gmail.watch import renew_watch
    from db.base import get_sessionmaker

    service = build_service(token_path=s.gmail_token_path)
    result = renew_watch(
        service, get_sessionmaker(),
        email_address=s.gmail_user_email, topic_name=s.gmail_pubsub_topic,
    )
    return {"history_id": result.history_id, "expiration_ms": result.expiration_ms}


@router.post("/gmail/pull")
def gmail_pull(max_messages: int = 10) -> dict:
    """One-shot Pub/Sub PULL: drain pending notifications and process them. Lets
    you test the real push-notification path WITHOUT ngrok or a long-running
    consumer (Gmail publishes -> subscription holds -> pull here)."""
    s = _require_gmail()
    if not s.gmail_pubsub_subscription:
        raise HTTPException(400, "GMAIL_PUBSUB_SUBSCRIPTION is not set")
    from connectors.gmail.pubsub import pull_and_dispatch

    from apps.api.composition import build_pubsub_subscriber, dispatch_gmail_reconcile

    processed = pull_and_dispatch(
        build_pubsub_subscriber(), dispatch_gmail_reconcile, max_messages=max_messages
    )
    return {"pulled": processed}
