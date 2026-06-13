"""Gemini LLMConnector. Stub seam — enable with the `llm` extra and GEMINI_API_KEY."""
from __future__ import annotations

from core.ports.llm import LLMConnector


class GeminiLLMConnector(LLMConnector):
    def __init__(self, *, api_key: str, model_name: str = "gemini-1.5-flash") -> None:
        self._api_key = api_key
        self._model = model_name

    @property
    def provider(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._model

    def complete_json(self, *, prompt: str, schema_keys: list[str]) -> dict:  # pragma: no cover
        raise NotImplementedError(
            "GeminiLLMConnector is a registered seam (swap via LLM_PROVIDER=gemini); "
            "OpenAILLMConnector is the implemented provider. Mirror its DI-client "
            "pattern here when Gemini is needed."
        )
