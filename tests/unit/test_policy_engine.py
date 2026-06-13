"""Exhaustive unit tests for the pure policy engine (Phase 1). Zero external
deps — just (state, event, config) -> Decision. Covers every business rule in
CLAUDE.md §3, the 9-state machine §4, both config toggles, timer ticks, and the
status->Gmail-action map.
"""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest
from core.domain.enums import (
    Intent,
    JobType,
    LeadStatus,
    MailAction,
    PolicyDecision,
    Stage,
    StopReason,
)
from core.domain.models import (
    Classification,
    ContactExtraction,
    InboundEvent,
    LeadState,
    TimerEvent,
)
from core.services.policy_engine import decide, mail_action_for_status

NOW = datetime(2026, 6, 7, tzinfo=UTC)


# --- builders ---------------------------------------------------------------
def make_state(
    status: LeadStatus = LeadStatus.NEW,
    *,
    automated_message_count: int = 0,
    followup_count: int = 0,
    whatsapp_present: bool = False,
    address_present: bool = False,
) -> LeadState:
    return LeadState(
        status=status,
        automated_message_count=automated_message_count,
        followup_count=followup_count,
        whatsapp_present=whatsapp_present,
        address_present=address_present,
    )


def make_inbound(
    intent: Intent = Intent.INTERESTED_MISSING_DETAILS,
    *,
    confidence: float = 0.95,
    whatsapp: bool = False,
    address: bool = False,
    should_handoff: bool = False,
) -> InboundEvent:
    return InboundEvent(
        classification=Classification(
            intent=intent, confidence=confidence, should_handoff=should_handoff
        ),
        contact=ContactExtraction(whatsapp_present=whatsapp, address_present=address),
        received_at=NOW,
    )


# --- fresh-lead inbound (no bot message yet) --------------------------------
def test_both_details_present_is_success(policy_config):
    d = decide(make_state(), make_inbound(whatsapp=True, address=True), policy_config)
    assert d.new_status is LeadStatus.DETAILS_COMPLETE
    assert d.decision == PolicyDecision.STOP_DETAILS_RECEIVED.value
    # Spec rule 1: details in the INITIAL reply -> details_already_present.
    assert d.stop_reason == StopReason.DETAILS_ALREADY_PRESENT.value
    assert d.requires_human_review is False


def test_both_details_wins_over_low_confidence(policy_config):
    # Deterministic details beat the intent confidence gate.
    d = decide(
        make_state(),
        make_inbound(intent=Intent.UNKNOWN, confidence=0.0, whatsapp=True, address=True),
        policy_config,
    )
    assert d.new_status is LeadStatus.DETAILS_COMPLETE


def test_only_whatsapp_is_partial_handoff(policy_config):
    d = decide(make_state(), make_inbound(whatsapp=True), policy_config)
    assert d.new_status is LeadStatus.PARTIAL_DETAILS
    assert d.stop_reason == StopReason.WHATSAPP_RECEIVED.value
    assert d.requires_human_review is True


def test_only_address_is_partial_handoff(policy_config):
    d = decide(make_state(), make_inbound(address=True), policy_config)
    assert d.new_status is LeadStatus.PARTIAL_DETAILS
    assert d.stop_reason == StopReason.ADDRESS_RECEIVED.value


def test_interested_missing_details_sends_stage1(policy_config):
    d = decide(make_state(), make_inbound(Intent.INTERESTED_MISSING_DETAILS), policy_config)
    assert d.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert d.new_status is LeadStatus.AWAITING_DETAILS
    assert d.metadata["stage"] == Stage.INITIAL.value
    assert d.metadata["schedule"] == JobType.FOLLOWUP_CHECK.value
    assert d.requires_human_review is False


def test_not_interested_stops(policy_config):
    d = decide(make_state(), make_inbound(Intent.NOT_INTERESTED), policy_config)
    assert d.new_status is LeadStatus.NOT_INTERESTED
    assert d.decision == PolicyDecision.STOP_NOT_INTERESTED.value


def test_spam_is_terminal_no_human(policy_config):
    d = decide(make_state(), make_inbound(Intent.IRRELEVANT_OR_SPAM), policy_config)
    assert d.new_status is LeadStatus.NOT_INTERESTED
    assert d.requires_human_review is False
    assert d.metadata.get("spam") is True


def test_continue_on_email_handoff(policy_config):
    d = decide(make_state(), make_inbound(Intent.CONTINUE_ON_EMAIL), policy_config)
    assert d.new_status is LeadStatus.NEEDS_HUMAN
    assert d.stop_reason == StopReason.CREATOR_REQUESTED_EMAIL_ONLY.value


def test_low_confidence_routes_to_human(policy_config):
    d = decide(
        make_state(),
        make_inbound(Intent.INTERESTED_MISSING_DETAILS, confidence=0.5),
        policy_config,
    )
    assert d.new_status is LeadStatus.NEEDS_HUMAN
    assert d.metadata.get("low_confidence") is True


# --- clarification / offer-retainer routing (config toggle) -----------------
def test_offer_question_default_sends_stage1_and_flags_human(policy_config):
    # offer_question_behavior=stage1_and_flag, simple logistics (should_handoff=False)
    d = decide(
        make_state(),
        make_inbound(Intent.CLARIFICATION_QUESTION, should_handoff=False),
        policy_config,
    )
    assert d.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert d.new_status is LeadStatus.AWAITING_DETAILS
    assert d.requires_human_review is True
    assert d.metadata["flag_reason"] == "offer_question_needs_human"


def test_complex_clarification_goes_straight_to_human(policy_config):
    d = decide(
        make_state(),
        make_inbound(Intent.CLARIFICATION_QUESTION, should_handoff=True),
        policy_config,
    )
    assert d.new_status is LeadStatus.NEEDS_HUMAN
    assert d.stop_reason == StopReason.CLARIFICATION_REQUIRES_HUMAN.value


def test_offer_question_straight_to_human_toggle(policy_config):
    cfg = dataclasses.replace(
        policy_config,
        rules=dataclasses.replace(policy_config.rules, offer_question_behavior="straight_to_human"),
    )
    d = decide(make_state(), make_inbound(Intent.CLARIFICATION_QUESTION), cfg)
    assert d.new_status is LeadStatus.NEEDS_HUMAN


def test_partial_chase_missing_toggle_spends_followup(policy_config):
    cfg = dataclasses.replace(
        policy_config,
        rules=dataclasses.replace(policy_config.rules, partial_details_behavior="chase_missing"),
    )
    d = decide(make_state(), make_inbound(whatsapp=True), cfg)
    assert d.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert d.new_status is LeadStatus.AWAITING_DETAILS
    assert d.metadata["missing_field"] == "address"


# --- engaged lead (bot already messaged) ------------------------------------
def test_reply_after_bot_without_details_is_handoff(policy_config):
    state = make_state(LeadStatus.AWAITING_DETAILS, automated_message_count=1)
    d = decide(state, make_inbound(Intent.INTERESTED_MISSING_DETAILS), policy_config)
    assert d.new_status is LeadStatus.NEEDS_HUMAN
    assert d.stop_reason == StopReason.CREATOR_REPLIED_AFTER_FOLLOWUP.value


def test_reply_after_bot_not_interested_stops_clean(policy_config):
    state = make_state(LeadStatus.FOLLOWUP_SENT, automated_message_count=2, followup_count=1)
    d = decide(state, make_inbound(Intent.NOT_INTERESTED), policy_config)
    assert d.new_status is LeadStatus.NOT_INTERESTED


def test_reply_after_bot_with_both_details_is_success(policy_config):
    state = make_state(LeadStatus.FOLLOWUP_SENT, automated_message_count=2, followup_count=1)
    d = decide(state, make_inbound(whatsapp=True, address=True), policy_config)
    assert d.new_status is LeadStatus.DETAILS_COMPLETE


def test_reply_after_bot_with_partial_is_partial(policy_config):
    state = make_state(LeadStatus.AWAITING_DETAILS, automated_message_count=1)
    d = decide(state, make_inbound(address=True), policy_config)
    assert d.new_status is LeadStatus.PARTIAL_DETAILS
    assert d.stop_reason == StopReason.ADDRESS_RECEIVED.value


# --- settled leads must never re-enter automation ---------------------------
def test_qualified_lead_is_never_asked_for_details_again(policy_config):
    """Live-found bug: a second 'interested' message on a details_complete lead
    restarted automation and sent Stage-1 to a creator we already qualified."""
    state = make_state(
        LeadStatus.DETAILS_COMPLETE, whatsapp_present=True, address_present=True
    )
    d = decide(state, make_inbound(Intent.INTERESTED_MISSING_DETAILS), policy_config)
    assert d.decision == PolicyDecision.NO_OP.value
    assert d.new_status is LeadStatus.DETAILS_COMPLETE


def test_needs_human_lead_gets_no_automated_reply(policy_config):
    state = make_state(LeadStatus.NEEDS_HUMAN)
    d = decide(state, make_inbound(Intent.INTERESTED_MISSING_DETAILS), policy_config)
    assert d.decision == PolicyDecision.NO_OP.value
    assert d.new_status is LeadStatus.NEEDS_HUMAN


def test_failed_lead_stays_with_humans(policy_config):
    d = decide(make_state(LeadStatus.FAILED), make_inbound(), policy_config)
    assert d.decision == PolicyDecision.NO_OP.value


def test_partial_lead_completes_when_missing_field_arrives(policy_config):
    """Stored partial detail + the missing one in a new reply = complete —
    the lead must never be re-asked for what it already gave."""
    state = make_state(LeadStatus.PARTIAL_DETAILS, whatsapp_present=True)
    d = decide(state, make_inbound(address=True), policy_config)
    assert d.new_status is LeadStatus.DETAILS_COMPLETE
    assert d.decision == PolicyDecision.STOP_DETAILS_RECEIVED.value


def test_partial_lead_chatter_stays_partial(policy_config):
    state = make_state(LeadStatus.PARTIAL_DETAILS, whatsapp_present=True)
    d = decide(state, make_inbound(Intent.INTERESTED_MISSING_DETAILS), policy_config)
    assert d.new_status is LeadStatus.PARTIAL_DETAILS  # stored whatsapp still counts
    assert d.decision == PolicyDecision.STOP_DETAILS_RECEIVED.value


# --- timer events -----------------------------------------------------------
def test_followup_check_sends_stage2_when_silent(policy_config):
    state = make_state(LeadStatus.AWAITING_DETAILS, automated_message_count=1, followup_count=0)
    ev = TimerEvent(job_type=JobType.FOLLOWUP_CHECK.value, fired_at=NOW)
    d = decide(state, ev, policy_config)
    assert d.decision == PolicyDecision.SEND_FOLLOWUP.value
    assert d.new_status is LeadStatus.FOLLOWUP_SENT
    assert d.metadata["stage"] == Stage.FOLLOWUP_1.value
    assert d.metadata["schedule"] == JobType.CLOSURE_CHECK.value


def test_followup_check_handoff_if_creator_replied(policy_config):
    state = make_state(LeadStatus.AWAITING_DETAILS, automated_message_count=1)
    ev = TimerEvent(
        job_type=JobType.FOLLOWUP_CHECK.value, fired_at=NOW, creator_replied_since_last_bot=True
    )
    d = decide(state, ev, policy_config)
    assert d.new_status is LeadStatus.NEEDS_HUMAN
    assert d.stop_reason == StopReason.CREATOR_REPLIED_AFTER_FOLLOWUP.value


def test_followup_check_closes_when_budget_exhausted(policy_config):
    state = make_state(LeadStatus.FOLLOWUP_SENT, automated_message_count=2, followup_count=1)
    ev = TimerEvent(job_type=JobType.FOLLOWUP_CHECK.value, fired_at=NOW)
    d = decide(state, ev, policy_config)
    assert d.new_status is LeadStatus.CLOSED_NO_RESPONSE


def test_closure_check_closes_when_silent(policy_config):
    state = make_state(LeadStatus.FOLLOWUP_SENT, automated_message_count=2, followup_count=1)
    ev = TimerEvent(job_type=JobType.CLOSURE_CHECK.value, fired_at=NOW)
    d = decide(state, ev, policy_config)
    assert d.new_status is LeadStatus.CLOSED_NO_RESPONSE
    assert d.stop_reason == StopReason.MAX_FOLLOWUP_REACHED_NO_RESPONSE.value
    assert d.requires_human_review is False


def test_closure_check_handoff_if_creator_replied(policy_config):
    state = make_state(LeadStatus.FOLLOWUP_SENT, automated_message_count=2, followup_count=1)
    ev = TimerEvent(
        job_type=JobType.CLOSURE_CHECK.value, fired_at=NOW, creator_replied_since_last_bot=True
    )
    d = decide(state, ev, policy_config)
    assert d.new_status is LeadStatus.NEEDS_HUMAN


# --- status -> Gmail action map ---------------------------------------------
@pytest.mark.parametrize(
    "status,action",
    [
        (LeadStatus.AWAITING_DETAILS, MailAction.MARK_READ),
        (LeadStatus.FOLLOWUP_SENT, MailAction.MARK_READ),
        (LeadStatus.DETAILS_COMPLETE, MailAction.LEAVE_READ),
        (LeadStatus.PARTIAL_DETAILS, MailAction.MARK_UNREAD),
        (LeadStatus.NEEDS_HUMAN, MailAction.MARK_UNREAD),
        (LeadStatus.CLOSED_NO_RESPONSE, MailAction.MARK_UNREAD),
        (LeadStatus.NOT_INTERESTED, MailAction.NONE),
        (LeadStatus.FAILED, MailAction.MARK_UNREAD),
    ],
)
def test_mail_action_mapping(status, action):
    assert mail_action_for_status(status) is action
