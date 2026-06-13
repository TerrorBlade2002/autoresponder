"""Hybrid strategy: cheap rules first, LLM only when rules are unsure. Pure
composition of two ClassifierPorts — the recommended default. Short-circuit
threshold and fallback behavior are config-driven.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.domain.enums import Intent
from core.domain.models import Classification
from core.ports.classifier import ClassifierPort


class HybridClassifier(ClassifierPort):
    def __init__(
        self,
        config: ClassificationConfig,
        rule_classifier: ClassifierPort,
        llm_classifier: ClassifierPort | None,
    ) -> None:
        self._rule = rule_classifier
        self._llm = llm_classifier
        h = config.hybrid
        self._rule_first = h.get("rule_first", True)
        self._llm_fallback = h.get("llm_fallback", True)
        self._short_circuit = float(h.get("rule_short_circuit_confidence", 0.90))

    def classify(self, text: str) -> Classification:
        if self._rule_first:
            rule_result = self._rule.classify(text)
            confident = (
                rule_result.intent is not Intent.UNKNOWN
                and rule_result.confidence >= self._short_circuit
            )
            if confident or not (self._llm_fallback and self._llm):
                return rule_result
        # Escalate to LLM for ambiguous cases.
        return self._llm.classify(text) if self._llm else self._rule.classify(text)
