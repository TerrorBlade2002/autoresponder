"""Canonical domain enums — the single vocabulary the whole system speaks.

These mirror CLAUDE.md section 4 (the canonical state machine). DB string
columns are constrained to these values; the policy engine emits these.
"""
from __future__ import annotations

from enum import Enum


class LeadStatus(str, Enum):
    """The 9 canonical lead statuses. `stop_reason` is orthogonal."""

    NEW = "new"
    NOT_INTERESTED = "not_interested"
    DETAILS_COMPLETE = "details_complete"
    AWAITING_DETAILS = "awaiting_details"      # stage-1 sent
    FOLLOWUP_SENT = "followup_sent"            # stage-2 sent
    PARTIAL_DETAILS = "partial_details"
    NEEDS_HUMAN = "needs_human"
    CLOSED_NO_RESPONSE = "closed_no_response"
    FAILED = "failed"


# Statuses that are terminal for automation (a human may still act).
TERMINAL_STATUSES: frozenset[LeadStatus] = frozenset(
    {
        LeadStatus.NOT_INTERESTED,
        LeadStatus.DETAILS_COMPLETE,
        LeadStatus.PARTIAL_DETAILS,
        LeadStatus.NEEDS_HUMAN,
        LeadStatus.CLOSED_NO_RESPONSE,
        LeadStatus.FAILED,
    }
)


class StopReason(str, Enum):
    DETAILS_ALREADY_PRESENT = "details_already_present"
    WHATSAPP_RECEIVED = "whatsapp_received"
    ADDRESS_RECEIVED = "address_received"
    BOTH_DETAILS_RECEIVED = "both_details_received"
    CREATOR_REPLIED_AFTER_FOLLOWUP = "creator_replied_after_followup"
    CLARIFICATION_REQUIRES_HUMAN = "clarification_requires_human"
    CREATOR_REQUESTED_EMAIL_ONLY = "creator_requested_email_only"
    NOT_INTERESTED = "not_interested"
    MAX_FOLLOWUP_REACHED_NO_RESPONSE = "max_followup_reached_no_response"
    API_FAILURE = "api_failure"


class Intent(str, Enum):
    INTERESTED_MISSING_DETAILS = "INTERESTED_MISSING_DETAILS"
    DETAILS_PRESENT = "DETAILS_PRESENT"
    NOT_INTERESTED = "NOT_INTERESTED"
    CLARIFICATION_QUESTION = "CLARIFICATION_QUESTION"
    CONTINUE_ON_EMAIL = "CONTINUE_ON_EMAIL"
    IRRELEVANT_OR_SPAM = "IRRELEVANT_OR_SPAM"
    UNKNOWN = "UNKNOWN"


class PolicyDecision(str, Enum):
    """The output of the pure policy engine (`decide()`)."""

    SEND_INITIAL_REPLY = "SEND_INITIAL_REPLY"
    SCHEDULE_FOLLOWUP = "SCHEDULE_FOLLOWUP"
    SEND_FOLLOWUP = "SEND_FOLLOWUP"
    STOP_DETAILS_RECEIVED = "STOP_DETAILS_RECEIVED"
    STOP_NEEDS_HUMAN = "STOP_NEEDS_HUMAN"
    STOP_NO_RESPONSE = "STOP_NO_RESPONSE"
    STOP_NOT_INTERESTED = "STOP_NOT_INTERESTED"
    NO_OP = "NO_OP"


class Stage(str, Enum):
    """Outbound automated message stages (drives UNIQUE(lead_id, stage))."""

    INITIAL = "stage_1_initial"
    FOLLOWUP_1 = "stage_2_followup_1"


class EventType(str, Enum):
    """lead_events.event_type — the append-only audit vocabulary."""

    INBOUND_REPLY_RECEIVED = "INBOUND_REPLY_RECEIVED"
    INTENT_CLASSIFIED = "INTENT_CLASSIFIED"
    CONTACT_EXTRACTED = "CONTACT_EXTRACTED"
    INITIAL_REPLY_SENT = "INITIAL_REPLY_SENT"
    FOLLOWUP_SCHEDULED = "FOLLOWUP_SCHEDULED"
    FOLLOWUP_SENT = "FOLLOWUP_SENT"
    AUTOMATION_STOPPED = "AUTOMATION_STOPPED"
    THREAD_MARKED_READ = "THREAD_MARKED_READ"
    THREAD_MARKED_UNREAD = "THREAD_MARKED_UNREAD"
    LABEL_APPLIED = "LABEL_APPLIED"
    CRM_SYNC_ATTEMPTED = "CRM_SYNC_ATTEMPTED"
    CRM_SYNC_FAILED = "CRM_SYNC_FAILED"
    ERROR = "ERROR"


class JobType(str, Enum):
    FOLLOWUP_CHECK = "followup_check"
    CLOSURE_CHECK = "closure_check"


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OutboundStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class Direction(str, Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class ValidationStatus(str, Enum):
    NOT_VALIDATED = "not_validated"
    VALID = "valid"
    INVALID = "invalid"


class MailAction(str, Enum):
    """Gmail/mailbox side-effect implied by a lead status (orchestration applies
    it). Decoupled from requires_human_review (a DB flag)."""

    MARK_READ = "mark_read"
    MARK_UNREAD = "mark_unread"
    LEAVE_READ = "leave_read"
    NONE = "none"
