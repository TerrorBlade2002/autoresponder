"""Failure-path hardening: outbox send retry, outbox exhaustion -> dead-letter,
job-processing failure -> dead-letter, and the scheduler tick. These cover the
`failed` status and the retry/relay drivers that the happy-path tests don't.
"""
from __future__ import annotations

import dataclasses

from harness.fake_mailbox import FakeMailboxConnector
from harness.scenario_runner import ScenarioRunner
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock


def _orch(db_sessionmaker, policy_config, classification_config, *, mailbox):
    return build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=policy_config, classification_config=classification_config,
        mailbox=mailbox, clock=FrozenClock(),
    )


def test_stage1_send_failure_is_retried_then_succeeds(
    db_sessionmaker, policy_config, classification_config
):
    mb = FakeMailboxConnector(fail_sends=1)  # first send throws, then works
    orch = _orch(db_sessionmaker, policy_config, classification_config, mailbox=mb)
    sc = ScenarioRunner(orch)

    sc.inject(thread_id="r1", body="Interested, please share details")
    # Lead state committed; send did NOT happen and the thread is NOT marked read.
    assert sc.status("r1") == "awaiting_details"
    assert len(mb.sent) == 0
    assert sc.is_unread("r1") is True

    # The relay sweep retries the pending outbox -> now succeeds.
    orch.relay_pending_outbox()
    assert len(mb.sent) == 1
    assert sc.is_unread("r1") is False
    assert policy_config.labels["initial_sent"] in sc.labels("r1")


def test_outbox_exhaustion_dead_letters_lead(
    db_sessionmaker, policy_config, classification_config
):
    cfg = dataclasses.replace(
        policy_config,
        reliability={**policy_config.reliability, "max_send_attempts": 2},
    )
    mb = FakeMailboxConnector(fail_sends=999)  # never succeeds
    orch = _orch(db_sessionmaker, cfg, classification_config, mailbox=mb)
    sc = ScenarioRunner(orch)

    sc.inject(thread_id="r2", body="Interested, please share details")  # attempt 1
    assert sc.status("r2") == "awaiting_details"
    orch.relay_pending_outbox()  # attempt 2 == max -> exhausted -> dead-letter

    assert sc.status("r2") == "failed"
    assert sc.lead("r2").requires_human_review is True
    assert "ERROR" in sc.timeline("r2")
    assert len(mb.sent) == 0


def test_job_processing_failure_dead_letters(
    db_sessionmaker, policy_config, classification_config, monkeypatch
):
    cfg = dataclasses.replace(
        policy_config, reliability={**policy_config.reliability, "max_job_attempts": 1}
    )
    orch = _orch(db_sessionmaker, cfg, classification_config, mailbox=FakeMailboxConnector())
    sc = ScenarioRunner(orch)
    sc.inject(thread_id="r3", body="Interested, please share details")  # schedules followup
    sc.advance(days=1)

    # Simulate an unexpected error in the job's side-effects.
    def boom(_lead_id):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(orch, "_operate_side_effects", boom)
    results = orch.run_due_jobs()

    assert any(r.outcome == "error" for r in results)
    assert sc.status("r3") == "failed"
    assert "ERROR" in sc.timeline("r3")


def test_scheduler_tick_runs_due_jobs_and_relays(
    db_sessionmaker, policy_config, classification_config
):
    from apps.scheduler.main import tick

    mb = FakeMailboxConnector()
    orch = _orch(db_sessionmaker, policy_config, classification_config, mailbox=mb)
    sc = ScenarioRunner(orch)
    sc.inject(thread_id="r4", body="Interested, please share details")
    sc.advance(days=1)

    counts = tick(orch)
    assert counts["jobs"] == 1
    assert sc.status("r4") == "followup_sent"
    assert len(mb.sent) == 2
