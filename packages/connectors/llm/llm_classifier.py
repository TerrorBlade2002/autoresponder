"""LLM-backed classifier. Delegates to an LLMConnector for schema-enforced JSON,
then maps to a canonical Classification. Model/prompt are config-driven and
recorded for traceability.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.domain.enums import Intent
from core.domain.models import Classification
from core.ports.classifier import ClassifierPort
from core.ports.llm import LLMConnector

_PROMPT_TEMPLATE = (
    "You classify a creator's email reply to a brand-collaboration outreach.\n"
    "Return JSON with keys: intent, confidence, reason_category, "
    "whatsapp_present, address_present, should_handoff.\n"
    "intent must be one of: {intents}.\n\n"
    "Reply text:\n'''{text}'''"
)


class LLMClassifier(ClassifierPort):
    def __init__(self, config: ClassificationConfig, llm: LLMConnector) -> None:
        self._cfg = config
        self._llm = llm
        self._schema_keys = list(config.llm.get("response_schema", []))
        self._prompt_version = config.llm.get("prompt_version", "v1")

    def classify(self, text: str) -> Classification:
        prompt = _PROMPT_TEMPLATE.format(
            intents=", ".join(i.value for i in Intent), text=text or ""
        )
        try:
            out = self._llm.complete_json(prompt=prompt, schema_keys=self._schema_keys)
        except Exception as exc:  # noqa: BLE001 - provider/parse failure
            # Spec: parse failure routes to human instead of guessing — return
            # UNKNOWN at zero confidence so the engine's gate hands it off.
            return Classification(
                intent=Intent.UNKNOWN,
                confidence=0.0,
                reason_category="llm_error",
                model_provider=self._llm.provider,
                model_name=self._llm.model_name,
                prompt_version=self._prompt_version,
                raw_output={"error": str(exc)},
            )
        intent = _coerce_intent(out.get("intent"))
        return Classification(
            intent=intent,
            confidence=float(out.get("confidence", 0.0)),
            whatsapp_present=bool(out.get("whatsapp_present", False)),
            address_present=bool(out.get("address_present", False)),
            should_handoff=bool(out.get("should_handoff", False)),
            reason_category=out.get("reason_category"),
            model_provider=self._llm.provider,
            model_name=self._llm.model_name,
            prompt_version=self._prompt_version,
            raw_output=out,
        )


def _coerce_intent(value: object) -> Intent:
    try:
        return Intent(str(value))
    except ValueError:
        return Intent.UNKNOWN
