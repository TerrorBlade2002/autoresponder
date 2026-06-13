"""Gmail push webhook. Gmail `users.watch` publishes to Pub/Sub, which POSTs a
push envelope here; we decode {emailAddress, historyId} and reconcile via
history.list. The handler is thin + idempotent (inbox dedup handles repeats).
"""
from __future__ import annotations

import base64
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from shared.config import get_settings

router = APIRouter()


def _enqueue_reconcile(email_address: str, history_id: str) -> None:
    """Hand the push to a Celery worker (PROCESSING_MODE=celery). Imported lazily
    so the default sync path never touches Celery."""
    from apps.worker.celery_app import reconcile_task

    reconcile_task.delay(email_address, history_id)


class PubSubMessage(BaseModel):
    data: str | None = None
    messageId: str | None = None


class PubSubEnvelope(BaseModel):
    message: PubSubMessage
    subscription: str | None = None


def gmail_ingestion_provider():
    """Dependency seam — overridden in tests; builds the real service in prod."""
    from apps.api.composition import build_gmail_ingestion

    return build_gmail_ingestion()


@router.post("/gmail", status_code=204)
def gmail_push(
    envelope: PubSubEnvelope,
    token: str | None = None,
    ingestion=Depends(gmail_ingestion_provider),  # noqa: B008 - FastAPI DI pattern
) -> Response:
    # Shared-token verification: when WEBHOOK_SHARED_TOKEN is set, the push
    # subscription must include ?token=<value> in its push endpoint URL —
    # otherwise anyone who finds the URL can trigger reconciles. Empty setting
    # (local/pull-mode setups) keeps the endpoint open for backward compat.
    expected = getattr(get_settings(), "webhook_shared_token", "")
    if expected and token != expected:
        raise HTTPException(status_code=403, detail="invalid webhook token")
    if not envelope.message.data:
        return Response(status_code=204)
    payload = json.loads(base64.b64decode(envelope.message.data))
    email, history_id = payload["emailAddress"], str(payload["historyId"])

    if get_settings().processing_mode == "celery":
        # Enqueue and ack Pub/Sub immediately; a worker does the reconcile.
        _enqueue_reconcile(email, history_id)
    else:
        # Default: process inline (well within the 2-min SLA at this scale).
        ingestion.reconcile(email_address=email, history_id=history_id)
    return Response(status_code=204)
