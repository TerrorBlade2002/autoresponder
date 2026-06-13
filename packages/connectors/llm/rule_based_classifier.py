"""Cheap, deterministic, config-driven keyword classifier. Zero external deps.
Keyword groups live in classification.yaml -> rules (no hardcoded phrases).

Phrases match on WORD BOUNDARIES, never raw substrings — "uninterested" must not
fire the "interested" rule (a substring hit would short-circuit the LLM at high
confidence and misroute the lead).
"""
from __future__ import annotations

import re

from core.config_objects import ClassificationConfig
from core.domain.enums import Intent
from core.domain.models import Classification
from core.ports.classifier import ClassifierPort

# Precedence: a not-interested/continue/clarification signal outranks interest.
_INTENT_ORDER: list[tuple[str, Intent]] = [
    ("not_interested", Intent.NOT_INTERESTED),
    ("continue_on_email", Intent.CONTINUE_ON_EMAIL),
    ("clarification_question", Intent.CLARIFICATION_QUESTION),
    ("interested", Intent.INTERESTED_MISSING_DETAILS),
]


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    # Letters/digits must not touch either end of the phrase, so "uninterested"
    # or "disinterestedly" never match "interested"; punctuation/whitespace may.
    return re.compile(rf"(?<![a-z0-9]){re.escape(phrase.lower())}(?![a-z0-9])")


class RuleBasedClassifier(ClassifierPort):
    def __init__(self, config: ClassificationConfig) -> None:
        self._confidence = config.rule_confidence
        self._patterns: dict[str, list[re.Pattern[str]]] = {
            key: [_phrase_pattern(p) for p in phrases]
            for key, phrases in config.rules.items()
        }

    def classify(self, text: str) -> Classification:
        haystack = (text or "").lower()
        for rule_key, intent in _INTENT_ORDER:
            patterns = self._patterns.get(rule_key, [])
            if any(p.search(haystack) for p in patterns):
                return Classification(
                    intent=intent,
                    confidence=self._confidence,
                    reason_category=f"rule:{rule_key}",
                    model_provider="rule_based",
                    model_name="keyword_v1",
                )
        # No rule fired -> defer (hybrid will escalate to LLM).
        return Classification(
            intent=Intent.UNKNOWN,
            confidence=0.0,
            reason_category="rule:no_match",
            model_provider="rule_based",
            model_name="keyword_v1",
        )
