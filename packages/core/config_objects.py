"""Typed, immutable config objects built from the YAML files. The pure core
receives these as arguments — it never reads env vars or files directly. This
keeps the policy engine a pure function and makes every default swappable.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class CadenceConfig:
    max_followups: int = 1
    max_automated_messages: int = 2
    followup_delay_hours: int = 24
    closure_delay_hours: int = 24
    # Optional finer-grained overrides for testing (and short real-time demos):
    # when > 0 they take precedence over the *_hours value above. Default 0 keeps
    # the production 24h cadence.
    followup_delay_minutes: int = 0
    closure_delay_minutes: int = 0
    reply_sla_seconds: int = 120

    def followup_delay(self) -> timedelta:
        if self.followup_delay_minutes > 0:
            return timedelta(minutes=self.followup_delay_minutes)
        return timedelta(hours=self.followup_delay_hours)

    def closure_delay(self) -> timedelta:
        if self.closure_delay_minutes > 0:
            return timedelta(minutes=self.closure_delay_minutes)
        return timedelta(hours=self.closure_delay_hours)


@dataclass(frozen=True)
class ConfidenceConfig:
    min_intent_confidence: float = 0.70
    on_low_confidence: str = "needs_human"


@dataclass(frozen=True)
class RulesConfig:
    partial_details_behavior: str = "stop_handoff"   # stop_handoff | chase_missing
    offer_question_behavior: str = "stage1_and_flag"  # stage1_and_flag | straight_to_human
    explicit_unread_on_handoff: bool = True


@dataclass(frozen=True)
class PolicyConfig:
    """Everything the policy engine and orchestration need — all from config."""

    cadence: CadenceConfig
    confidence: ConfidenceConfig
    rules: RulesConfig
    labels: dict[str, str]
    reliability: dict[str, int]
    retention: dict[str, object]
    crm: dict[str, object]

    @classmethod
    def from_dict(cls, data: dict) -> PolicyConfig:
        return cls(
            cadence=CadenceConfig(**(data.get("cadence") or {})),
            confidence=ConfidenceConfig(**(data.get("confidence") or {})),
            rules=RulesConfig(**(data.get("rules") or {})),
            labels=dict(data.get("labels") or {}),
            reliability=dict(data.get("reliability") or {}),
            retention=dict(data.get("retention") or {}),
            crm=dict(data.get("crm") or {}),
        )


@dataclass(frozen=True)
class ClassificationConfig:
    """Drives the swappable classifier strategy (rule/llm/hybrid/transformer)."""

    strategy: str
    reply_parser: str
    hybrid: dict
    rules: dict[str, list[str]]
    rule_confidence: float
    llm: dict
    transformer: dict
    extraction: dict

    @classmethod
    def from_dict(cls, data: dict) -> ClassificationConfig:
        return cls(
            strategy=data.get("strategy", "hybrid"),
            reply_parser=data.get("reply_parser", "heuristic"),
            hybrid=dict(data.get("hybrid") or {}),
            rules={k: list(v) for k, v in (data.get("rules") or {}).items()},
            rule_confidence=float(data.get("rule_confidence", 0.95)),
            llm=dict(data.get("llm") or {}),
            transformer=dict(data.get("transformer") or {}),
            extraction=dict(data.get("extraction") or {}),
        )
