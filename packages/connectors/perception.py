"""Composition root for the perception pipeline. Assembles a PerceptionService
from config-selected connectors (reply parser, contact extractor, classifier +
LLM provider). This is where concrete implementations are chosen; core stays pure.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.ports.llm import LLMConnector
from core.services.perception_service import PerceptionService

from .extraction.factory import build_contact_extractor
from .llm.factory import build_classifier, build_llm_provider
from .parsing.factory import build_reply_parser


def build_perception_service(
    classification_config: ClassificationConfig,
    *,
    settings,
    llm: LLMConnector | None = None,
) -> PerceptionService:
    parser = build_reply_parser(classification_config.reply_parser)
    extractor = build_contact_extractor(classification_config)
    llm_provider = llm or build_llm_provider(
        settings.llm_provider, settings=settings, llm_config=classification_config.llm
    )
    classifier = build_classifier(classification_config, llm=llm_provider)
    return PerceptionService(
        parser,
        extractor,
        classifier,
        llm_confirms_contact=bool(
            classification_config.extraction.get("llm_confirms_contact", False)
        ),
    )
