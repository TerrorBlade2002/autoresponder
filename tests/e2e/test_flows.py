"""End-to-end flows on fakes (FakeMailbox + MockLLM + FrozenClock + Postgres),
driven by the ScenarioRunner. Asserts DB state + Gmail actions + lead_events for
Flows A/B/C/D plus inbox dedup and scheduler idempotency. No real Gmail/LLM/wait.
"""
from __future__ import annotations

from core.domain.enums import LeadStatus, PolicyDecision


def test_flow_a_interested_then_silent_through_closure(scenario, policy_config):
    """Stage-1 -> silent +1d -> Stage-2 -> silent +1d -> closed_no_response."""
    r = scenario.inject(thread_id="A", body="Hi, I'm interested! Please share details.")
    assert r.status == LeadStatus.AWAITING_DETAILS.value
    assert scenario.sent_count == 1
    assert scenario.is_unread("A") is False  # marked read after Stage-1
    assert policy_config.labels["initial_sent"] in scenario.labels("A")

    scenario.advance(days=1)
    scenario.run_due()
    assert scenario.status("A") == LeadStatus.FOLLOWUP_SENT.value
    assert scenario.sent_count == 2
    assert scenario.is_unread("A") is False

    scenario.advance(days=1)
    scenario.run_due()
    assert scenario.status("A") == LeadStatus.CLOSED_NO_RESPONSE.value
    assert scenario.is_unread("A") is True  # system acted -> unread for visibility
    assert policy_config.labels["no_response"] in scenario.labels("A")


def test_flow_b_reply_after_stage1_hands_off_to_human(scenario):
    scenario.inject(thread_id="B", body="Interested, share details", message_id="b1")
    scenario.inject(thread_id="B", body="Actually, is this paid or barter?", message_id="b2")
    assert scenario.status("B") == LeadStatus.NEEDS_HUMAN.value
    assert scenario.is_unread("B") is True

    # The previously scheduled follow-up is now stale and must NOT fire.
    scenario.advance(days=1)
    results = scenario.run_due()
    assert all(j.outcome == "stale_noop" for j in results)
    assert scenario.status("B") == LeadStatus.NEEDS_HUMAN.value
    assert scenario.sent_count == 1


def test_flow_c_details_present_completes_without_followup(scenario, policy_config):
    r = scenario.inject(
        thread_id="C",
        body="My WhatsApp is 9876543210 and my address is 12 MG Road, Bengaluru 560001.",
    )
    assert r.status == LeadStatus.DETAILS_COMPLETE.value
    assert scenario.sent_count == 0
    assert scenario.is_unread("C") is False  # leave read
    assert policy_config.labels["qualified"] in scenario.labels("C")
    # No job scheduled -> nothing to run.
    scenario.advance(days=2)
    assert scenario.run_due() == []


def test_flow_d_partial_details_handoff(scenario, policy_config):
    r = scenario.inject(thread_id="D", body="Sure! my whatsapp is +91 98765 43210")
    assert r.status == LeadStatus.PARTIAL_DETAILS.value
    assert scenario.sent_count == 0
    assert scenario.is_unread("D") is True
    assert policy_config.labels["needs_human"] in scenario.labels("D")


def test_inbox_dedup_is_a_noop(scenario):
    r1 = scenario.inject(thread_id="E", body="Interested, share details", message_id="dup")
    r2 = scenario.inject(thread_id="E", body="Interested, share details", message_id="dup")
    assert r1.duplicate is False
    assert r2.duplicate is True
    assert scenario.sent_count == 1  # not double-sent


def test_scheduler_run_due_is_idempotent(scenario):
    scenario.inject(thread_id="F", body="Interested, share details")
    scenario.advance(days=1)
    first = scenario.run_due()
    assert any(j.outcome == PolicyDecision.SEND_FOLLOWUP.value for j in first)
    # Closure is now scheduled at +1d; running again immediately is a no-op.
    assert scenario.run_due() == []
    assert scenario.sent_count == 2


def test_timeline_captures_each_stage(scenario):
    scenario.inject(thread_id="G", body="Interested, share details")
    tl = scenario.timeline("G")
    for expected in (
        "INBOUND_REPLY_RECEIVED",
        "INTENT_CLASSIFIED",
        "FOLLOWUP_SCHEDULED",
        "INITIAL_REPLY_SENT",
        "THREAD_MARKED_READ",
        "LABEL_APPLIED",
    ):
        assert expected in tl
