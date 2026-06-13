"""The policy engine — the pure brain of the system.

`decide(state, event, config) -> Decision` is a PURE function: no I/O, no clock,
no Gmail, no DB. It maps (current lead state + an event) to a single Decision
(what to do, the new status, stop reason, human-review flag, and scheduling
hints in metadata). Orchestration (Phase 3) executes the side effects.

Every business knob comes from `PolicyConfig` (loaded from config/policy.yaml) —
nothing here is hardcoded. This mirrors CLAUDE.md §3 (business rules) and §4
(canonical state machine).

Events:
  - InboundEvent: a creator reply, already parsed/extracted/classified.
  - TimerEvent:   a scheduled tick (followup_check / closure_check) firing.
"""
from __future__ import annotations

from core.config_objects import PolicyConfig
from core.domain.enums import (
    Intent,
    JobType,
    LeadStatus,
    MailAction,
    PolicyDecision,
    Stage,
    StopReason,
)
from core.domain.models import Decision, InboundEvent, LeadState, TimerEvent

# ---------------------------------------------------------------------------
# Status -> Gmail action mapping (pure; used by orchestration). CLAUDE.md §4.
# ---------------------------------------------------------------------------
_MAIL_ACTION: dict[LeadStatus, MailAction] = {
    LeadStatus.NEW: MailAction.NONE,
    LeadStatus.AWAITING_DETAILS: MailAction.MARK_READ,
    LeadStatus.FOLLOWUP_SENT: MailAction.MARK_READ,
    LeadStatus.DETAILS_COMPLETE: MailAction.LEAVE_READ,
    LeadStatus.PARTIAL_DETAILS: MailAction.MARK_UNREAD,
    LeadStatus.NEEDS_HUMAN: MailAction.MARK_UNREAD,
    LeadStatus.CLOSED_NO_RESPONSE: MailAction.MARK_UNREAD,
    LeadStatus.NOT_INTERESTED: MailAction.NONE,
    LeadStatus.FAILED: MailAction.MARK_UNREAD,
}


def mail_action_for_status(status: LeadStatus) -> MailAction:
    return _MAIL_ACTION.get(status, MailAction.NONE)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def decide(
    state: LeadState, event: InboundEvent | TimerEvent, config: PolicyConfig
) -> Decision:
    if isinstance(event, InboundEvent):
        return _decide_inbound(state, event, config)
    if isinstance(event, TimerEvent):
        return _decide_timer(state, event, config)
    raise TypeError(f"Unsupported event type: {type(event)!r}")


# ---------------------------------------------------------------------------
# Inbound reply handling
# ---------------------------------------------------------------------------
# Settled / human-owned states: automation must never re-engage. A qualified
# lead must not be asked for details again, and a thread a human owns must not
# receive automated replies. (PARTIAL_DETAILS stays out of this set on purpose:
# a later message can still upgrade it to details_complete.)
_SETTLED_STATUSES = frozenset(
    {LeadStatus.DETAILS_COMPLETE, LeadStatus.NEEDS_HUMAN, LeadStatus.FAILED}
)


def _decide_inbound(
    state: LeadState, event: InboundEvent, config: PolicyConfig
) -> Decision:
    # 0) Settled leads: NO_OP — no new automated message, no status overwrite.
    #    Orchestration still records any newly shared contact info, and the
    #    status-driven mail action re-marks needs_human/failed threads unread.
    if state.status in _SETTLED_STATUSES:
        return _noop(state)

    clf = event.classification
    # Details already stored on the lead count too — a partial lead sending the
    # missing field must complete, never be re-asked for what it gave.
    whatsapp = (
        event.contact.whatsapp_present or clf.whatsapp_present or state.whatsapp_present
    )
    address = (
        event.contact.address_present or clf.address_present or state.address_present
    )
    engaged = state.automated_message_count >= 1  # bot already messaged this lead?

    # 1) Both details present -> success, regardless of stage. The goal is met.
    #    Spec rule 1: on the INITIAL reply the reason is details_already_present
    #    (nothing was ever chased); after a bot message it's both_details_received.
    if whatsapp and address:
        reason = (
            StopReason.BOTH_DETAILS_RECEIVED if engaged else StopReason.DETAILS_ALREADY_PRESENT
        )
        return Decision(
            decision=PolicyDecision.STOP_DETAILS_RECEIVED.value,
            new_status=LeadStatus.DETAILS_COMPLETE,
            stop_reason=reason.value,
            requires_human_review=False,
            metadata={"whatsapp_present": True, "address_present": True},
        )

    # 2) Exactly one detail (partial). Behavior is config-driven.
    if whatsapp ^ address:
        return _decide_partial(state, event, config, whatsapp=whatsapp, address=address)

    # 3) No details shared.
    # 3a) Lead already engaged by a bot message -> any further reply is a human
    #     hand-off (creator is conversing), except an explicit "not interested".
    if engaged:
        if clf.intent is Intent.NOT_INTERESTED:
            return _not_interested()
        return Decision(
            decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
            new_status=LeadStatus.NEEDS_HUMAN,
            stop_reason=StopReason.CREATOR_REPLIED_AFTER_FOLLOWUP.value,
            requires_human_review=True,
        )

    # 3b) Fresh lead (no bot message yet). Apply the confidence gate on intent —
    #     low confidence / parse failure routes to human instead of guessing.
    if clf.confidence < config.confidence.min_intent_confidence:
        return Decision(
            decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
            new_status=LeadStatus.NEEDS_HUMAN,
            stop_reason=StopReason.CLARIFICATION_REQUIRES_HUMAN.value,
            requires_human_review=True,
            metadata={"low_confidence": True, "confidence": clf.confidence},
        )

    intent = clf.intent

    if intent is Intent.NOT_INTERESTED:
        return _not_interested()

    if intent is Intent.IRRELEVANT_OR_SPAM:
        # No follow-up, no human attention. Bucketed as terminal "not interested".
        return _not_interested(spam=True)

    if intent is Intent.CONTINUE_ON_EMAIL:
        return Decision(
            decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
            new_status=LeadStatus.NEEDS_HUMAN,
            stop_reason=StopReason.CREATOR_REQUESTED_EMAIL_ONLY.value,
            requires_human_review=True,
        )

    if intent is Intent.CLARIFICATION_QUESTION:
        return _decide_clarification(state, event, config)

    if intent in (Intent.INTERESTED_MISSING_DETAILS, Intent.DETAILS_PRESENT):
        # Interested but missing details -> send Stage-1 and schedule follow-up.
        if state.automated_message_count == 0:
            return _send_initial()
        return _noop(state)

    # UNKNOWN (passing the gate is unlikely) -> be safe, hand to human.
    return Decision(
        decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
        new_status=LeadStatus.NEEDS_HUMAN,
        stop_reason=StopReason.CLARIFICATION_REQUIRES_HUMAN.value,
        requires_human_review=True,
        metadata={"intent": intent.value},
    )


def _decide_partial(
    state: LeadState,
    event: InboundEvent,
    config: PolicyConfig,
    *,
    whatsapp: bool,
    address: bool,
) -> Decision:
    reason = (
        StopReason.WHATSAPP_RECEIVED.value if whatsapp else StopReason.ADDRESS_RECEIVED.value
    )

    # Alternative behavior: spend the remaining automated message chasing only the
    # missing field. Config-gated (default is stop_handoff).
    if config.rules.partial_details_behavior == "chase_missing":
        budget_left = (
            state.followup_count < config.cadence.max_followups
            and state.automated_message_count < config.cadence.max_automated_messages
        )
        if budget_left:
            missing = "address" if whatsapp else "whatsapp"
            first_contact = state.automated_message_count == 0
            stage = Stage.INITIAL if first_contact else Stage.FOLLOWUP_1
            decision = (
                PolicyDecision.SEND_INITIAL_REPLY.value
                if first_contact
                else PolicyDecision.SEND_FOLLOWUP.value
            )
            new_status = (
                LeadStatus.AWAITING_DETAILS if first_contact else LeadStatus.FOLLOWUP_SENT
            )
            schedule = (
                JobType.FOLLOWUP_CHECK.value
                if first_contact
                else JobType.CLOSURE_CHECK.value
            )
            return Decision(
                decision=decision,
                new_status=new_status,
                stop_reason=None,
                requires_human_review=False,
                metadata={
                    "stage": stage.value,
                    "schedule": schedule,
                    "missing_field": missing,
                    "captured_whatsapp": whatsapp,
                    "captured_address": address,
                },
            )

    # Default: stop + hand off, capturing the partial detail.
    return Decision(
        decision=PolicyDecision.STOP_DETAILS_RECEIVED.value,
        new_status=LeadStatus.PARTIAL_DETAILS,
        stop_reason=reason,
        requires_human_review=True,
        metadata={"whatsapp_present": whatsapp, "address_present": address},
    )


def _decide_clarification(
    state: LeadState, event: InboundEvent, config: PolicyConfig
) -> Decision:
    clf = event.classification
    # "What's the offer?/retainer?" — interested + simple logistics question.
    # Default: send Stage-1 templated reply AND flag a human for the substance.
    simple_logistics = not clf.should_handoff
    first_contact = state.automated_message_count == 0
    if (
        config.rules.offer_question_behavior == "stage1_and_flag"
        and simple_logistics
        and first_contact
    ):
        return Decision(
            decision=PolicyDecision.SEND_INITIAL_REPLY.value,
            new_status=LeadStatus.AWAITING_DETAILS,
            stop_reason=None,
            requires_human_review=True,  # flag a human to answer the question
            metadata={
                "stage": Stage.INITIAL.value,
                "schedule": JobType.FOLLOWUP_CHECK.value,
                "flag_reason": "offer_question_needs_human",
            },
        )

    # Genuinely complex / negotiation, or configured straight_to_human.
    return Decision(
        decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
        new_status=LeadStatus.NEEDS_HUMAN,
        stop_reason=StopReason.CLARIFICATION_REQUIRES_HUMAN.value,
        requires_human_review=True,
    )


# ---------------------------------------------------------------------------
# Timer (scheduled job) handling
# ---------------------------------------------------------------------------
def _decide_timer(
    state: LeadState, event: TimerEvent, config: PolicyConfig
) -> Decision:
    # A creator reply since the last bot message always wins -> human takes over.
    if event.creator_replied_since_last_bot:
        return Decision(
            decision=PolicyDecision.STOP_NEEDS_HUMAN.value,
            new_status=LeadStatus.NEEDS_HUMAN,
            stop_reason=StopReason.CREATOR_REPLIED_AFTER_FOLLOWUP.value,
            requires_human_review=True,
        )

    if event.job_type == JobType.FOLLOWUP_CHECK.value:
        budget_left = (
            state.followup_count < config.cadence.max_followups
            and state.automated_message_count < config.cadence.max_automated_messages
        )
        if budget_left:
            return Decision(
                decision=PolicyDecision.SEND_FOLLOWUP.value,
                new_status=LeadStatus.FOLLOWUP_SENT,
                stop_reason=None,
                requires_human_review=False,
                metadata={
                    "stage": Stage.FOLLOWUP_1.value,
                    "schedule": JobType.CLOSURE_CHECK.value,
                },
            )
        return _closed_no_response()

    if event.job_type == JobType.CLOSURE_CHECK.value:
        return _closed_no_response()

    raise ValueError(f"Unknown job_type: {event.job_type!r}")


# ---------------------------------------------------------------------------
# Small decision builders (kept DRY + readable)
# ---------------------------------------------------------------------------
def _send_initial() -> Decision:
    return Decision(
        decision=PolicyDecision.SEND_INITIAL_REPLY.value,
        new_status=LeadStatus.AWAITING_DETAILS,
        stop_reason=None,
        requires_human_review=False,
        metadata={"stage": Stage.INITIAL.value, "schedule": JobType.FOLLOWUP_CHECK.value},
    )


def _not_interested(spam: bool = False) -> Decision:
    return Decision(
        decision=PolicyDecision.STOP_NOT_INTERESTED.value,
        new_status=LeadStatus.NOT_INTERESTED,
        stop_reason=StopReason.NOT_INTERESTED.value,
        requires_human_review=False,
        metadata={"spam": True} if spam else {},
    )


def _closed_no_response() -> Decision:
    return Decision(
        decision=PolicyDecision.STOP_NO_RESPONSE.value,
        new_status=LeadStatus.CLOSED_NO_RESPONSE,
        stop_reason=StopReason.MAX_FOLLOWUP_REACHED_NO_RESPONSE.value,
        requires_human_review=False,  # system acted; thread still marked unread
    )


def _noop(state: LeadState) -> Decision:
    return Decision(
        decision=PolicyDecision.NO_OP.value,
        new_status=state.status,
        stop_reason=None,
        requires_human_review=False,
    )
