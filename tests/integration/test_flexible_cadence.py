"""Config-driven follow-up/closure delay: *_minutes overrides *_hours when > 0,
so the lifecycle is testable in minutes (e.g. against a live inbox). Default stays
24h.
"""
from __future__ import annotations

import dataclasses
from datetime import timedelta

from harness.fake_mailbox import FakeMailboxConnector
from harness.scenario_runner import ScenarioRunner
from orchestration.build import build_orchestrator
from shared.config import get_settings
from shared.time import FrozenClock


def test_default_cadence_is_24h(policy_config):
    assert policy_config.cadence.followup_delay() == timedelta(hours=24)
    assert policy_config.cadence.closure_delay() == timedelta(hours=24)


def test_followup_delay_minutes_overrides_hours(
    db_sessionmaker, policy_config, classification_config
):
    cfg = dataclasses.replace(
        policy_config,
        cadence=dataclasses.replace(policy_config.cadence, followup_delay_minutes=2),
    )
    clock = FrozenClock()
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=cfg, classification_config=classification_config,
        mailbox=FakeMailboxConnector(), clock=clock,
    )
    sc = ScenarioRunner(orch)
    start = clock.now()
    sc.inject(thread_id="fc", body="Interested, please share details")

    # Scheduled 2 minutes out, not 24 hours.
    assert sc.lead("fc").next_followup_at == start + timedelta(minutes=2)

    clock.advance(minutes=1)  # not due yet
    assert orch.run_due_jobs() == []
    assert sc.status("fc") == "awaiting_details"

    clock.advance(minutes=1)  # now due -> follow-up fires
    orch.run_due_jobs()
    assert sc.status("fc") == "followup_sent"
