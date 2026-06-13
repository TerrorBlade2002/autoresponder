"""Contact-extractor factory. Rule-based now; a validation/LLM-confirming
extractor can be registered here later without touching core."""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.ports.extractor import ContactExtractorPort

from .rule_contact_extractor import RuleContactExtractor


def build_contact_extractor(config: ClassificationConfig) -> ContactExtractorPort:
    return RuleContactExtractor(config)
