"""Integration: prove Phase 0 (config, classifier factory, FakeMailbox, Clock)
and Phase 1 (pure policy engine) compose into a coherent mini-orchestration —
WITHOUT real Gmail/LLM/DB. This is the seam where the two phases meet.

Mini-orchestration per inbound reply:
  inject into FakeMailbox -> classify via config-built classifier -> build
  InboundEvent -> decide() -> apply the implied Gmail action (mark read/unread)
  via mail_action_for_status. Extraction is still mocked (lands in Phase 2).
"""
from __future__ import annotations

from datetime import timedelta

from connectors.llm.factory import build_classifier
from core.domain.enums import LeadStatus, MailAction, PolicyDecision, Stage
from core.domain.models import ContactExtraction, InboundEvent, LeadState
from core.services.policy_engine import decide, mail_action_for_status
from harness.fake_mailbox import FakeMailboxConnector
from harness.mock_llm import MockLLMConnector
from shared.time import FrozenClock

MAILBOX = "mbx-1"


def _classifier(classification_config):
    # Config-driven hybrid (rule-first -> MockLLM fallback) built via the factory.
    return build_classifier(
        classification_config, llm=MockLLMConnector(), strategy_override="hybrid"
    )


def _apply_mail_action(mb: FakeMailboxConnector, thread_id: str, status: LeadStatus) -> None:
    action = mail_action_for_status(status)
    if action is MailAction.MARK_READ:
        mb.mark_read(MAILBOX, thread_id)
    elif action is MailAction.MARK_UNREAD:
        mb.mark_unread(MAILBOX, thread_id)


def _process_fresh_inbound(
    mb, thread_id, body, classifier, policy_config, contact=None
):
    """Simulate the inbound worker for a brand-new lead."""
    inbound = mb.inject_inbound(mailbox_id=MAILBOX, thread_id=thread_id, body=body)
    classification = classifier.classify(inbound.raw_body)
    event = InboundEvent(
        classification=classification,
        contact=contact or ContactExtraction(),
        received_at=inbound.received_at,
    )
    decision = decide(LeadState(status=LeadStatus.NEW), event, policy_config)
    return decision


def test_interested_reply_sends_stage1_and_marks_thread_read(
    policy_config, classification_config
):
    mb = FakeMailboxConnector()
    clf = _classifier(classification_config)

    decision = _process_fresh_inbound(
        mb, "t-interested", "Hi! Interested, please share more details.", clf, policy_config
    )
    assert decision.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert decision.new_status is LeadStatus.AWAITING_DETAILS
    assert decision.metadata["stage"] == Stage.INITIAL.value

    # Orchestration sends Stage-1 then applies the implied action (mark read).
    mb.send_reply(MAILBOX, "t-interested", "Could you share your WhatsApp and address?")
    _apply_mail_action(mb, "t-interested", decision.new_status)

    assert len(mb.sent) == 1
    assert mb.unread["t-interested"] is False  # marked read after Stage-1


def test_not_interested_reply_stops_cleanly(policy_config, classification_config):
    mb = FakeMailboxConnector()
    clf = _classifier(classification_config)
    decision = _process_fresh_inbound(
        mb, "t-no", "Not interested, please remove me.", clf, policy_config
    )
    assert decision.new_status is LeadStatus.NOT_INTERESTED
    assert decision.requires_human_review is False
    assert len(mb.sent) == 0


def test_continue_on_email_marks_unread_for_human(policy_config, classification_config):
    mb = FakeMailboxConnector()
    clf = _classifier(classification_config)
    decision = _process_fresh_inbound(
        mb, "t-human", "Let's just continue on email please.", clf, policy_config
    )
    assert decision.new_status is LeadStatus.NEEDS_HUMAN
    assert decision.requires_human_review is True

    _apply_mail_action(mb, "t-human", decision.new_status)
    mb.apply_label(MAILBOX, "t-human", policy_config.labels["needs_human"])
    assert mb.unread["t-human"] is True
    assert policy_config.labels["needs_human"] in mb.labels["t-human"]


def test_offer_question_sends_stage1_and_flags_human(policy_config, classification_config):
    mb = FakeMailboxConnector()
    clf = _classifier(classification_config)
    decision = _process_fresh_inbound(
        mb, "t-offer", "Sounds good — but what's the offer?", clf, policy_config
    )
    # Config default: stage1_and_flag.
    assert decision.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert decision.requires_human_review is True


def test_extracted_whatsapp_only_is_partial(policy_config, classification_config):
    mb = FakeMailboxConnector()
    clf = _classifier(classification_config)
    # Simulate the (Phase-2) extractor having found a WhatsApp number in the reply.
    decision = _process_fresh_inbound(
        mb,
        "t-partial",
        "Interested! my whatsapp is +91 98765 43210",
        clf,
        policy_config,
        contact=ContactExtraction(whatsapp_present=True, phone_raw="+91 98765 43210"),
    )
    assert decision.new_status is LeadStatus.PARTIAL_DETAILS


def test_clock_and_config_drive_followup_scheduling(policy_config):
    """Clock (Phase 0) + cadence config (Phase 0) + engine hint (Phase 1) compose
    to compute the +1-day follow-up run time, no real waiting."""
    from core.domain.enums import JobType
    from core.domain.models import TimerEvent

    clock = FrozenClock()
    # After Stage-1, orchestration would schedule followup_check at now + delay.
    run_at = clock.now() + timedelta(hours=policy_config.cadence.followup_delay_hours)
    assert (run_at - clock.now()) == timedelta(days=1)

    # Fast-forward to the follow-up tick; silent lead -> Stage-2.
    clock.advance(days=1)
    state = LeadState(
        status=LeadStatus.AWAITING_DETAILS, automated_message_count=1, followup_count=0
    )
    ev = TimerEvent(job_type=JobType.FOLLOWUP_CHECK.value, fired_at=clock.now())
    decision = decide(state, ev, policy_config)
    assert decision.decision == PolicyDecision.SEND_FOLLOWUP.value
    assert decision.new_status is LeadStatus.FOLLOWUP_SENT
