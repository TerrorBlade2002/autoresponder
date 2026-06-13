"""LLMConnector port. Schema-enforced JSON in, structured dict out. Providers
(OpenAI/Gemini/Mock) implement this; the classifier strategy consumes it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class LLMConnector(ABC):
    @abstractmethod
    def complete_json(self, *, prompt: str, schema_keys: list[str]) -> dict:
        """Return a dict adhering to the requested JSON schema keys."""

    @property
    def provider(self) -> str:
        return "unknown"

    @property
    def model_name(self) -> str:
        return "unknown"
