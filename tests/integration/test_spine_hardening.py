"""Hardening of the reliability spine and Gmail layer:

- stale-RUNNING reaper: a job orphaned by a crashed worker is reclaimed after
  its lease and the follow-up still goes out;
- duplicate-send window closed: a mailbox-state failure AFTER a successful send
  must never roll the recorded send back into PENDING (no duplicate email);
- sticky requires_human_review: a later automated transition can't clear it;
- LLM-confirm (decision 5): an extractor false positive is vetoed by the LLM;
- concurrent first-messages on one thread: savepoint guard, exactly one lead;
- multi-inbox registry/router: each mailbox is served by ITS OWN connector;
- webhook shared-token verification.
"""
from __future__ import annotations

import threading

from connectors.extraction.factory import build_contact_extractor
from connectors.gmail.ingestion import GmailIngestionService
from connectors.gmail.registry import GmailConnectorRegistry, GmailMailboxRouter
from connectors.llm.llm_classifier import LLMClassifier
from connectors.parsing.factory import build_reply_parser
from core.domain.enums import LeadStatus, PolicyDecision
from core.services.perception_service import PerceptionService
from db.models import Mailbox, OutboundMessage
from db.repositories import jobs as jobs_repo
from harness.fake_gmail import FakeGmailService, make_message
from harness.mock_llm import MockLLMConnector
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock


# --- stale-RUNNING reaper ----------------------------------------------------
def test_reaper_reclaims_job_orphaned_by_crashed_worker(scenario):
    scenario.inject(thread_id="reap", body="Interested, please share details")
    scenario.advance(days=1)

    # Simulate a worker that claimed the job (PENDING -> RUNNING) then died.
    with scenario.sm() as s:
        claimed = jobs_repo.claim_due(s, now=scenario.o.clock.now(), limit=10)
        assert len(claimed) == 1
        s.commit()

    # Before the lease expires nothing is reclaimed (no double-fire) ...
    assert scenario.o.run_due_jobs() == []
    # ... after the lease (job_lease_seconds=600) the sweeper reclaims and runs it.
    scenario.o.clock.advance(minutes=11)
    results = scenario.o.run_due_jobs()
    assert [r.outcome for r in results] == [PolicyDecision.SEND_FOLLOWUP.value]
    assert scenario.status("reap") == LeadStatus.FOLLOWUP_SENT.value
    assert scenario.sent_count == 2  # stage-1 + exactly one stage-2


# --- duplicate-send window ---------------------------------------------------
def test_mailbox_state_failure_after_send_never_duplicates_the_send(
    scenario, monkeypatch
):
    # mark_read explodes AFTER the send succeeded (e.g. a label/modify API 500).
    def boom(mailbox_id, thread_id):
        raise RuntimeError("modify API down")

    monkeypatch.setattr(scenario.o.mailbox, "mark_read", boom)
    r = scenario.inject(thread_id="dup-send", body="Interested, please share details")
    assert scenario.sent_count == 1  # the email went out

    # The send was committed as SENT despite the later failure...
    with scenario.sm() as s:
        row = s.query(OutboundMessage).filter_by(lead_id=r.lead_id).one()
        assert row.send_status == "sent"

    # ...so neither a relay sweep nor a direct retry re-sends the stage.
    scenario.o.relay_pending_outbox()
    scenario.o._operate_side_effects(r.lead_id)
    assert scenario.sent_count == 1


# --- sticky requires_human_review --------------------------------------------
def test_human_flag_survives_the_automated_followup(scenario):
    # Offer question -> Stage-1 goes out AND a human is flagged for the substance.
    scenario.inject(thread_id="flag", body="Sounds interesting — what's the offer?")
    assert scenario.lead("flag").requires_human_review is True

    scenario.advance(days=1)
    scenario.run_due()  # Stage-2 fires (requires_human_review=False on the Decision)
    assert scenario.status("flag") == LeadStatus.FOLLOWUP_SENT.value
    assert scenario.lead("flag").requires_human_review is True  # NOT clobbered


# --- decision 5: LLM confirms the extractor ----------------------------------
def _perception_with_llm(classification_config, llm):
    return PerceptionService(
        build_reply_parser("heuristic"),
        build_contact_extractor(classification_config),
        LLMClassifier(classification_config, llm),
        llm_confirms_contact=True,
    )


def test_llm_vetoes_extractor_false_positive(classification_config):
    # "10000000" (8 digits) looks like a phone to the regex; the LLM says no
    # contact was shared -> the false positive must not flip whatsapp_present.
    llm = MockLLMConnector(scripted=[{
        "intent": "CLARIFICATION_QUESTION", "confidence": 0.9, "reason_category": "rate",
        "whatsapp_present": False, "address_present": False, "should_handoff": False,
    }])
    perceived = _perception_with_llm(classification_config, llm).perceive(
        "My rate is 10000000 per video. What's the budget?"
    )
    assert perceived.contact.whatsapp_present is False
    assert perceived.contact.phone_raw is None


def test_llm_confirmation_keeps_genuine_contact(classification_config):
    llm = MockLLMConnector(scripted=[{
        "intent": "DETAILS_PRESENT", "confidence": 0.9, "reason_category": "shared",
        "whatsapp_present": True, "address_present": False, "should_handoff": False,
    }])
    perceived = _perception_with_llm(classification_config, llm).perceive(
        "Reach me on +91 98765 43210"
    )
    assert perceived.contact.whatsapp_present is True
    assert perceived.contact.phone_normalized == "+919876543210"


# --- concurrent lead creation -------------------------------------------------
def test_concurrent_first_messages_create_exactly_one_lead(scenario):
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def worker(i: int) -> None:
        try:
            barrier.wait()
            scenario.inject(
                thread_id="race", body="Interested, share details", message_id=f"race-{i}"
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"racing ingest raised: {errors}"
    from db.models import Lead

    with scenario.sm() as s:
        assert s.query(Lead).filter(Lead.provider_thread_id == "race").count() == 1


# --- multi-inbox registry/router ---------------------------------------------
def test_router_serves_each_mailbox_with_its_own_connector(
    db_sessionmaker, policy_config, classification_config
):
    svc_a = FakeGmailService(mailbox_email="a@x.com")
    svc_b = FakeGmailService(mailbox_email="b@x.com")
    services = {"tok_a": svc_a, "tok_b": svc_b}

    with db_sessionmaker() as s:
        mb_a = Mailbox(provider="gmail", email_address="a@x.com", token_path="tok_a")
        mb_b = Mailbox(provider="gmail", email_address="b@x.com", token_path="tok_b")
        s.add_all([mb_a, mb_b])
        s.commit()
        mb_b_id = mb_b.id

    registry = GmailConnectorRegistry(
        sessionmaker=db_sessionmaker,
        settings=get_settings(),
        service_factory=lambda token_path: services[token_path],
    )
    router = GmailMailboxRouter(registry)
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=policy_config, classification_config=classification_config,
        mailbox=router, clock=FrozenClock(),
    )
    ingestion = GmailIngestionService(
        sessionmaker=db_sessionmaker, orchestrator=orch, connector_for=registry.for_email
    )

    # A push for inbox B must be reconciled and replied to via B's connector...
    svc_b.seed_history(message=make_message(
        message_id="b1", thread_id="bt1", body="Hi, I'm interested! Share details."
    ))
    processed = ingestion.reconcile(email_address="b@x.com", history_id="9")
    assert processed == 1
    assert len(svc_b.sent) == 1
    assert svc_a.sent == []  # inbox A's auth was never touched

    # ...and the router resolved B's connector from the lead's mailbox_id alone.
    assert registry.for_mailbox_id(str(mb_b_id)) is registry.for_email("b@x.com")

    # The registry renews watches for every active gmail mailbox.
    emails = {m.email_address for m in registry.active_gmail_mailboxes()}
    assert {"a@x.com", "b@x.com"} <= emails


# --- webhook shared-token verification ----------------------------------------
def test_webhook_rejects_bad_token_and_accepts_good_one(monkeypatch):
    import base64
    import json

    from fastapi.testclient import TestClient

    import apps.api.routes.webhooks as webhooks
    from apps.api.main import create_app

    monkeypatch.setattr(
        webhooks, "get_settings",
        lambda: type("S", (), {
            "processing_mode": "sync", "webhook_shared_token": "s3cret",
        })(),
    )
    calls = []

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            calls.append((email_address, history_id))
            return 1

    app = create_app()
    app.dependency_overrides[webhooks.gmail_ingestion_provider] = lambda: FakeIngestion()
    client = TestClient(app)
    data = base64.b64encode(
        json.dumps({"emailAddress": "x@y.com", "historyId": 1}).encode()
    ).decode()
    body = {"message": {"data": data}}

    assert client.post("/webhooks/gmail", json=body).status_code == 403
    assert client.post("/webhooks/gmail?token=wrong", json=body).status_code == 403
    assert calls == []
    assert client.post("/webhooks/gmail?token=s3cret", json=body).status_code == 204
    assert calls == [("x@y.com", "1")]
