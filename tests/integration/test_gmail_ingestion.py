"""Phase 4 end-to-end: a Gmail Pub/Sub push -> history.list reconcile -> the real
Orchestrator (whose mailbox IS the GmailConnector) -> Stage-1 sent via Gmail and
the thread marked read. Plus the webhook route decoding. All offline via fakes.
"""
from __future__ import annotations

import base64
import json

from connectors.gmail.gmail_connector import GmailConnector
from connectors.gmail.ingestion import GmailIngestionService
from db.models import Lead, Mailbox
from harness.fake_gmail import FakeGmailService, make_message
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock


def test_push_reconcile_creates_lead_and_sends_stage1_via_gmail(
    db_sessionmaker, policy_config, classification_config
):
    svc = FakeGmailService()
    svc.seed_history(
        message=make_message(
            message_id="g1", thread_id="gt1",
            sender="Creator <creator@example.com>",
            body="Hi, I'm interested! Please share details.",
        )
    )
    connector = GmailConnector(svc, mailbox_email="brand@gmail.com")
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker,
        settings=get_settings(),
        policy_config=policy_config,
        classification_config=classification_config,
        mailbox=connector,
        clock=FrozenClock(),
    )
    with db_sessionmaker() as s:
        mb = Mailbox(provider="gmail", email_address="brand@gmail.com")
        s.add(mb)
        s.commit()
        mailbox_id = mb.id

    ingestion = GmailIngestionService(
        sessionmaker=db_sessionmaker, connector=connector, orchestrator=orch
    )
    processed = ingestion.reconcile(email_address="brand@gmail.com", history_id="555")
    assert processed == 1

    with db_sessionmaker() as s:
        lead = s.query(Lead).filter(Lead.provider_thread_id == "gt1").one()
        assert lead.status == "awaiting_details"
        assert s.get(Mailbox, mailbox_id).last_history_id == "555"

    # Stage-1 actually went out via Gmail, and the thread was marked read.
    assert len(svc.sent) == 1
    assert "UNREAD" not in svc.store_threads["gt1"][0]["labelIds"]


def test_reconcile_is_idempotent_on_repeat(db_sessionmaker, policy_config, classification_config):
    svc = FakeGmailService()
    svc.seed_history(
        message=make_message(message_id="g2", thread_id="gt2", body="Interested, share details")
    )
    connector = GmailConnector(svc, mailbox_email="brand@gmail.com")
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=policy_config, classification_config=classification_config,
        mailbox=connector, clock=FrozenClock(),
    )
    with db_sessionmaker() as s:
        s.add(Mailbox(provider="gmail", email_address="brand@gmail.com"))
        s.commit()
    ingestion = GmailIngestionService(
        sessionmaker=db_sessionmaker, connector=connector, orchestrator=orch
    )
    ingestion.reconcile(email_address="brand@gmail.com", history_id="1")
    ingestion.reconcile(email_address="brand@gmail.com", history_id="2")  # same message again
    assert len(svc.sent) == 1  # inbox dedup -> not double-processed


def test_webhook_decodes_envelope_and_reconciles():
    from fastapi.testclient import TestClient

    from apps.api.main import create_app
    from apps.api.routes.webhooks import gmail_ingestion_provider

    calls = []

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            calls.append((email_address, history_id))
            return 1

    app = create_app()
    app.dependency_overrides[gmail_ingestion_provider] = lambda: FakeIngestion()
    client = TestClient(app)

    data = base64.b64encode(
        json.dumps({"emailAddress": "brand@gmail.com", "historyId": 999}).encode()
    ).decode()
    resp = client.post("/webhooks/gmail", json={"message": {"data": data}})
    assert resp.status_code == 204
    assert calls == [("brand@gmail.com", "999")]
