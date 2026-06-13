"""ContactExtractorPort — rule-first contact/address extraction on the parsed
latest reply only. Implementations may consult an LLM to confirm "shared in
THIS reply" but must never scan full quoted history/signatures.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from core.domain.models import ContactExtraction


class ContactExtractorPort(ABC):
    @abstractmethod
    def extract(self, parsed_reply_text: str) -> ContactExtraction: ...
