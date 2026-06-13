"""Deterministic LLM + classifier mocks for tests and offline runs.

- MockLLMConnector: returns scripted JSON, or a simple keyword-derived default,
  so the hybrid/LLM strategies run end-to-end with no network.
- MockClassifier: directly scriptable ClassifierPort for unit tests.
"""
from __future__ import annotations

import re

from core.domain.enums import Intent
from core.domain.models import Classification
from core.ports.classifier import ClassifierPort
from core.ports.llm import LLMConnector

# Phone-like run of 8+ digits (separators allowed) — what a real LLM would spot.
_PHONE_RE = re.compile(r"\d(?:[\s().\-]*\d){7,}")
_ADDRESS_HINTS = ("address", "road", "street", "ship to", "shipping", "pincode", "zip")


class MockLLMConnector(LLMConnector):
    """Scriptable LLM. Provide `scripted` (list consumed in order) or rely on a
    keyword-based default so hybrid escalation still produces sane output.
    """

    def __init__(self, scripted: list[dict] | None = None) -> None:
        self._scripted = list(scripted or [])
        self.calls: list[str] = []

    @property
    def provider(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "mock-llm-v1"

    def complete_json(self, *, prompt: str, schema_keys: list[str]) -> dict:
        self.calls.append(prompt)
        if self._scripted:
            return self._scripted.pop(0)
        return self._default_from_prompt(prompt)

    @staticmethod
    def _default_from_prompt(prompt: str) -> dict:
        # Judge only the reply text, not the prompt scaffolding (which contains
        # the intent enum names and would otherwise always look "interested").
        text = prompt.split("Reply text:")[-1].lower()
        has_phone = _PHONE_RE.search(text) is not None
        has_address = any(k in text for k in _ADDRESS_HINTS)

        confidence = 0.85
        if "not interested" in text or "uninterested" in text or "no thanks" in text:
            intent = Intent.NOT_INTERESTED.value
        elif "offer" in text or "retainer" in text or "paid" in text:
            intent = Intent.CLARIFICATION_QUESTION.value
        elif has_phone or has_address:
            intent = Intent.DETAILS_PRESENT.value
        elif "interested" in text or "share" in text or "sounds good" in text:
            intent = Intent.INTERESTED_MISSING_DETAILS.value
        else:
            # Unrecognized text must NOT default to interested: a real LLM would
            # be unsure, and the confidence gate then routes it to a human.
            intent = Intent.UNKNOWN.value
            confidence = 0.4
        return {
            "intent": intent,
            "confidence": confidence,
            "reason_category": "mock_default",
            "whatsapp_present": has_phone,
            "address_present": has_address,
            "should_handoff": intent == Intent.CLARIFICATION_QUESTION.value,
        }


class MockClassifier(ClassifierPort):
    """Returns a fixed Classification, or pops from a scripted queue."""

    def __init__(
        self,
        fixed: Classification | None = None,
        scripted: list[Classification] | None = None,
    ) -> None:
        self._fixed = fixed
        self._scripted = list(scripted or [])

    def classify(self, text: str) -> Classification:
        if self._scripted:
            return self._scripted.pop(0)
        if self._fixed:
            return self._fixed
        return Classification(
            intent=Intent.INTERESTED_MISSING_DETAILS,
            confidence=0.9,
            reason_category="mock_fixed",
            model_provider="mock",
            model_name="mock-classifier-v1",
        )
