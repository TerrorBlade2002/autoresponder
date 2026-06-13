"""Hardening of the classification layer: word-boundary rule matching, the
config-driven rule confidence, the safer MockLLM default (unknown text must not
look interested), LLM parse-failure -> UNKNOWN, and the OpenAI adapter driven
through a fake client (offline, no `openai` package needed).
"""
from __future__ import annotations

import dataclasses
import json

from connectors.llm.llm_classifier import LLMClassifier
from connectors.llm.openai_llm import OpenAILLMConnector
from connectors.llm.rule_based_classifier import RuleBasedClassifier
from core.domain.enums import Intent
from core.ports.llm import LLMConnector
from harness.mock_llm import MockLLMConnector


# --- word-boundary rule matching --------------------------------------------
def test_uninterested_is_not_interested(classification_config):
    clf = RuleBasedClassifier(classification_config)
    assert clf.classify("I'm uninterested, sorry.").intent is Intent.NOT_INTERESTED


def test_word_boundary_blocks_substring_hits(classification_config):
    # Strip the explicit negation keywords so only the boundary logic decides.
    rules = dict(classification_config.rules)
    rules["not_interested"] = ["not interested"]
    cfg = dataclasses.replace(classification_config, rules=rules)
    clf = RuleBasedClassifier(cfg)
    # "uninterested" contains the substring "interested" but must NOT fire it.
    assert clf.classify("uninterested.").intent is Intent.UNKNOWN
    # A genuine standalone hit still works, punctuation adjacent.
    assert clf.classify("Interested!").intent is Intent.INTERESTED_MISSING_DETAILS


def test_rule_confidence_comes_from_config(classification_config):
    cfg = dataclasses.replace(classification_config, rule_confidence=0.77)
    result = RuleBasedClassifier(cfg).classify("not interested")
    assert result.confidence == 0.77


# --- MockLLM default: unknown text routes to the gate ------------------------
def test_mock_llm_unknown_text_is_low_confidence_unknown():
    out = MockLLMConnector().complete_json(
        prompt="...\nReply text:\n'''I am out of office until Monday.'''",
        schema_keys=[],
    )
    assert out["intent"] == Intent.UNKNOWN.value
    assert out["confidence"] < 0.70  # below the gate -> needs_human


def test_mock_llm_detects_contact_like_a_real_llm():
    out = MockLLMConnector().complete_json(
        prompt="...\nReply text:\n'''Sure! my whatsapp is +91 98765 43210'''",
        schema_keys=[],
    )
    assert out["whatsapp_present"] is True


# --- LLM failure -> UNKNOWN (parse failure routes to human, never guesses) ---
class _ExplodingLLM(LLMConnector):
    @property
    def provider(self) -> str:
        return "boom"

    @property
    def model_name(self) -> str:
        return "boom-1"

    def complete_json(self, *, prompt: str, schema_keys: list[str]) -> dict:
        raise RuntimeError("provider down")


def test_llm_classifier_failure_returns_unknown_zero_confidence(classification_config):
    result = LLMClassifier(classification_config, _ExplodingLLM()).classify("hello")
    assert result.intent is Intent.UNKNOWN
    assert result.confidence == 0.0
    assert result.reason_category == "llm_error"


# --- OpenAI adapter through a DI fake client ---------------------------------
class _FakeChoices:
    def __init__(self, content: str):
        self.message = type("M", (), {"content": content})()


class _FakeOpenAIClient:
    def __init__(self, payload: dict):
        self.requests: list[dict] = []
        self._payload = payload
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.requests.append(kwargs)
                return type("R", (), {"choices": [_FakeChoices(json.dumps(outer._payload))]})()

        self.chat = type("C", (), {"completions": _Completions()})()


def test_openai_adapter_builds_strict_schema_and_parses_json():
    payload = {
        "intent": "NOT_INTERESTED", "confidence": 0.92, "reason_category": "decline",
        "whatsapp_present": False, "address_present": False, "should_handoff": False,
    }
    client = _FakeOpenAIClient(payload)
    llm = OpenAILLMConnector(
        api_key="k", model_name="gpt-4o-mini", temperature=0.0,
        max_output_tokens=300, client=client,
    )
    out = llm.complete_json(
        prompt="classify this", schema_keys=list(payload.keys())
    )
    assert out == payload

    req = client.requests[0]
    assert req["model"] == "gpt-4o-mini"
    assert req["temperature"] == 0.0
    assert req["max_tokens"] == 300
    schema = req["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert set(schema["schema"]["required"]) == set(payload.keys())
    assert schema["schema"]["properties"]["whatsapp_present"] == {"type": "boolean"}
    assert schema["schema"]["additionalProperties"] is False


def test_openai_adapter_end_to_end_through_llm_classifier(classification_config):
    payload = {
        "intent": "CLARIFICATION_QUESTION", "confidence": 0.88, "reason_category": "offer",
        "whatsapp_present": False, "address_present": False, "should_handoff": False,
    }
    llm = OpenAILLMConnector(api_key="k", client=_FakeOpenAIClient(payload))
    result = LLMClassifier(classification_config, llm).classify("what's the offer?")
    assert result.intent is Intent.CLARIFICATION_QUESTION
    assert result.model_provider == "openai"
    assert result.raw_output == payload
