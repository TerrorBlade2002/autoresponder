"""API composition root. Builds a process-singleton Orchestrator (with a shared
FakeMailbox + a FrozenClock in local/debug mode) so the /debug surface can drive
the whole pipeline statefully across requests.
"""
from __future__ import annotations

from functools import lru_cache

from connectors.mailbox.factory import build_mailbox
from core.config_objects import ClassificationConfig, PolicyConfig
from db.base import get_sessionmaker
from orchestration.build import build_orchestrator
from orchestration.service import Orchestrator
from shared.config import get_settings, load_yaml
from shared.time import FrozenClock, SystemClock


@lru_cache
def build_gmail_ingestion():
    """Build the real Gmail ingestion service (needs the `gmail` extra + creds).
    Tests override the webhook dependency instead of calling this."""
    from connectors.gmail.ingestion import GmailIngestionService
    from connectors.gmail.registry import GmailMailboxRouter

    orchestrator = get_orchestrator()
    mailbox = orchestrator.mailbox
    if isinstance(mailbox, GmailMailboxRouter):
        # Multi-inbox: resolve the per-mailbox connector from the notification's
        # email address — inbox B's push must never be served with inbox A's auth.
        return GmailIngestionService(
            sessionmaker=get_sessionmaker(),
            orchestrator=orchestrator,
            connector_for=mailbox.registry.for_email,
        )
    return GmailIngestionService(
        sessionmaker=get_sessionmaker(),
        connector=mailbox,  # single-connector setup
        orchestrator=orchestrator,
    )


def dispatch_gmail_reconcile(email_address: str, history_id: str) -> None:
    """Single dispatch point for BOTH Pub/Sub transports (push webhook + pull
    consumer): sync = reconcile inline; celery = enqueue. Keeps the two transports
    behaviourally identical."""
    settings = get_settings()
    if settings.processing_mode == "celery":
        from apps.worker.celery_app import reconcile_task

        reconcile_task.delay(email_address, str(history_id))
    else:
        build_gmail_ingestion().reconcile(email_address=email_address, history_id=str(history_id))


@lru_cache
def build_pubsub_subscriber():
    """Build the Pub/Sub PULL subscriber (needs the `gmail` extra + a subscription)."""
    from connectors.gmail.pubsub import build_subscriber

    settings = get_settings()
    return build_subscriber(
        subscription=settings.gmail_pubsub_subscription, token_path=settings.gmail_token_path
    )


@lru_cache
def get_orchestrator() -> Orchestrator:
    settings = get_settings()
    policy_config = PolicyConfig.from_dict(load_yaml(settings.policy_config_path))
    classification_config = ClassificationConfig.from_dict(
        load_yaml(settings.classification_config_path)
    )
    clock = FrozenClock() if settings.clock_mode == "frozen" else SystemClock()
    mailbox = build_mailbox(
        settings.mailbox_provider, settings=settings, sessionmaker=get_sessionmaker()
    )
    return build_orchestrator(
        sessionmaker=get_sessionmaker(),
        settings=settings,
        policy_config=policy_config,
        classification_config=classification_config,
        mailbox=mailbox,
        clock=clock,
    )
