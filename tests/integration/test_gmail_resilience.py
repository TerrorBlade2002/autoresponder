"""Gmail-side hardening: history.list 404 -> full poll fallback, and watch
renewal persisting the new expiry. Offline via FakeGmailService.
"""
from __future__ import annotations

from connectors.gmail.gmail_connector import GmailConnector
from connectors.gmail.ingestion import GmailIngestionService
from connectors.gmail.watch import renew_watch
from db.models import Lead, Mailbox
from harness.fake_gmail import FakeGmailService, make_message
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock

EMAIL = "brand@gmail.com"


def test_history_expired_falls_back_to_poll(
    db_sessionmaker, policy_config, classification_config
):
    svc = FakeGmailService()
    svc.history_expired = True  # history.list will 404
    svc.seed_message(
        make_message(
            message_id="h1", thread_id="ht1",
            body="Interested, please share details", label_ids=["INBOX", "UNREAD"],
        )
    )
    connector = GmailConnector(svc, mailbox_email=EMAIL)
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=policy_config, classification_config=classification_config,
        mailbox=connector, clock=FrozenClock(),
    )
    with db_sessionmaker() as s:
        s.add(Mailbox(provider="gmail", email_address=EMAIL))
        s.commit()

    ingestion = GmailIngestionService(
        sessionmaker=db_sessionmaker, connector=connector, orchestrator=orch
    )
    count = ingestion.reconcile(email_address=EMAIL, history_id="5")

    assert count == 1  # the poll fallback processed the unread message
    with db_sessionmaker() as s:
        lead = s.query(Lead).filter(Lead.provider_thread_id == "ht1").one()
        assert lead.status == "awaiting_details"


def test_renew_watch_persists_expiry_and_seeds_history(db_sessionmaker):
    svc = FakeGmailService()
    with db_sessionmaker() as s:
        s.add(Mailbox(provider="gmail", email_address=EMAIL))
        s.commit()

    result = renew_watch(
        svc, db_sessionmaker, email_address=EMAIL, topic_name="projects/x/topics/y"
    )

    assert len(svc.watches) == 1
    assert result.history_id == "10001"
    with db_sessionmaker() as s:
        mb = s.query(Mailbox).filter(Mailbox.email_address == EMAIL).one()
        assert mb.watch_expiration_at is not None
        assert mb.last_history_id == "10001"  # seeded because it was empty
