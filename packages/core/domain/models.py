"""Pure domain value objects used by the core engine. These are framework-free
(no SQLAlchemy, no Gmail, no pydantic-settings) so the policy engine stays a
pure function of its inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .enums import Intent, LeadStatus


@dataclass(frozen=True)
class ParsedReply:
    """Output of reply parsing: the latest reply text only, noise stripped."""

    latest_reply: str
    quoted_history_removed: bool = False
    signature_removed: bool = False


@dataclass(frozen=True)
class ContactExtraction:
    """Result of contact extraction on the parsed latest reply only."""

    whatsapp_present: bool = False
    address_present: bool = False
    phone_raw: str | None = None
    phone_normalized: str | None = None
    address_raw: str | None = None
    confidence: float = 0.0


@dataclass(frozen=True)
class Classification:
    intent: Intent
    confidence: float
    whatsapp_present: bool = False
    address_present: bool = False
    should_handoff: bool = False
    reason_category: str | None = None
    model_provider: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    raw_output: dict | None = None


@dataclass(frozen=True)
class LeadState:
    """The minimal lead snapshot the policy engine reasons over."""

    status: LeadStatus
    followup_count: int = 0
    automated_message_count: int = 0
    whatsapp_present: bool = False
    address_present: bool = False
    last_inbound_message_at: datetime | None = None
    last_outbound_message_at: datetime | None = None
    next_followup_at: datetime | None = None


@dataclass(frozen=True)
class InboundEvent:
    """An inbound reply, already parsed/extracted/classified."""

    classification: Classification
    contact: ContactExtraction
    received_at: datetime
    is_reply_to_followup: bool = False  # did this arrive after a bot follow-up?


@dataclass(frozen=True)
class TimerEvent:
    """A scheduled tick (followup_check / closure_check) firing."""

    job_type: str
    fired_at: datetime
    creator_replied_since_last_bot: bool = False


@dataclass(frozen=True)
class Perceived:
    """Full output of the perception pipeline for one inbound reply."""

    parsed_reply: str
    contact: ContactExtraction
    classification: Classification


@dataclass(frozen=True)
class Decision:
    """Output of the policy engine: what to do + how to record it."""

    decision: str                       # PolicyDecision value
    new_status: LeadStatus
    stop_reason: str | None = None
    requires_human_review: bool = False
    metadata: dict = field(default_factory=dict)
