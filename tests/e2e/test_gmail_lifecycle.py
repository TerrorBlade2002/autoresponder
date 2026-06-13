"""Phases 0-4 together: a complete lifecycle driven through the REAL Gmail
connector (FakeGmailService) + the scheduler + perception + policy.

push(interested) -> Stage-1 via Gmail + thread read
  -> +1 day, sweeper -> Stage-2 via Gmail + thread read
    -> push(creator reply after follow-up) -> needs_human + thread re-marked
       UNREAD via Gmail; the now-stale closure job no-ops.
"""
from __future__ import annotations

from connectors.gmail.gmail_connector import GmailConnector
from connectors.gmail.ingestion import GmailIngestionService
from db.models import Lead, Mailbox
from harness.fake_gmail import FakeGmailService, make_message
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock

EMAIL = "brand@gmail.com"
THREAD = "gt"


def _status(sm) -> str:
    with sm() as s:
        return s.query(Lead).filter(Lead.provider_thread_id == THREAD).one().status


def test_gmail_lifecycle_stage1_stage2_then_reply_handoff(
    db_sessionmaker, policy_config, classification_config
):
    svc = FakeGmailService()
    svc.seed_history(
        message=make_message(
            message_id="g1", thread_id=THREAD,
            sender="Creator <creator@example.com>",
            body="Hi, I'm interested! Please share details.",
        )
    )
    connector = GmailConnector(svc, mailbox_email=EMAIL)
    clock = FrozenClock()
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=policy_config, classification_config=classification_config,
        mailbox=connector, clock=clock,
    )
    with db_sessionmaker() as s:
        s.add(Mailbox(provider="gmail", email_address=EMAIL))
        s.commit()
    ingestion = GmailIngestionService(
        sessionmaker=db_sessionmaker, connector=connector, orchestrator=orch
    )

    # 1) Gmail push: interested -> Stage-1 sent via Gmail, thread marked read.
    ingestion.reconcile(email_address=EMAIL, history_id="1")
    assert _status(db_sessionmaker) == "awaiting_details"
    assert len(svc.sent) == 1
    assert all("UNREAD" not in m["labelIds"] for m in svc.store_threads[THREAD])

    # 2) +1 day, sweeper fires the follow-up -> Stage-2 via Gmail.
    clock.advance(days=1)
    orch.run_due_jobs()
    assert _status(db_sessionmaker) == "followup_sent"
    assert len(svc.sent) == 2

    # 3) Gmail push: creator replies after the follow-up -> human handoff.
    svc.seed_history(
        message=make_message(
            message_id="g2", thread_id=THREAD,
            sender="Creator <creator@example.com>",
            body="Actually, is this paid or barter?",
            label_ids=["INBOX", "UNREAD"],
        )
    )
    ingestion.reconcile(email_address=EMAIL, history_id="2")  # g1 re-seen -> dedup no-op
    assert _status(db_sessionmaker) == "needs_human"
    assert len(svc.sent) == 2  # no further automated send
    # Thread explicitly re-marked UNREAD via Gmail + needs-human label applied.
    assert any("UNREAD" in m["labelIds"] for m in svc.store_threads[THREAD])
    assert any(label["name"] == policy_config.labels["needs_human"] for label in svc.store_labels)

    # 4) The closure job scheduled at Stage-2 is now stale -> no-op.
    clock.advance(days=1)
    results = orch.run_due_jobs()
    assert all(r.outcome == "stale_noop" for r in results)
    assert _status(db_sessionmaker) == "needs_human"
