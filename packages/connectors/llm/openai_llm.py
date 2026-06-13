"""OpenAI LLMConnector — schema-enforced JSON via Structured Outputs.

The OpenAI `client` is dependency-injected (mirrors GmailConnector's DI
`service`) so every path is testable offline with a fake; the real client is
built lazily only when none is provided, keeping the `openai` package an
optional extra (`pip install -e ".[llm]"` + OPENAI_API_KEY).
"""
from __future__ import annotations

import json

from core.ports.llm import LLMConnector

# JSON-schema types per known response key; anything unknown is a string.
_KEY_TYPES: dict[str, dict] = {
    "intent": {"type": "string"},
    "confidence": {"type": "number"},
    "reason_category": {"type": "string"},
    "whatsapp_present": {"type": "boolean"},
    "address_present": {"type": "boolean"},
    "should_handoff": {"type": "boolean"},
}


def _json_schema(schema_keys: list[str]) -> dict:
    """Strict object schema over the configured response keys."""
    properties = {k: _KEY_TYPES.get(k, {"type": "string"}) for k in schema_keys}
    return {
        "name": "reply_classification",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


class OpenAILLMConnector(LLMConnector):
    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gpt-4o-mini",
        temperature: float = 0.0,
        max_output_tokens: int = 300,
        client=None,
    ) -> None:
        self._api_key = api_key
        self._model = model_name
        self._temperature = temperature
        self._max_tokens = max_output_tokens
        self._client = client

    @property
    def provider(self) -> str:
        return "openai"

    @property
    def model_name(self) -> str:
        return self._model

    def _get_client(self):
        if self._client is None:  # pragma: no cover - needs the `llm` extra
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError(
                    "LLM_PROVIDER=openai needs the `llm` extra: pip install -e '.[llm]'"
                ) from exc
            self._client = OpenAI(api_key=self._api_key)
        return self._client

    def complete_json(self, *, prompt: str, schema_keys: list[str]) -> dict:
        response = self._get_client().chat.completions.create(
            model=self._model,
            temperature=self._temperature,
            max_tokens=self._max_tokens,
            response_format={"type": "json_schema", "json_schema": _json_schema(schema_keys)},
            messages=[{"role": "user", "content": prompt}],
        )
        return json.loads(response.choices[0].message.content)
