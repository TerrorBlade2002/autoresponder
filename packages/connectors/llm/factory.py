"""Classifier + LLM-provider factories. The ONLY place that maps a config string
to a concrete implementation — add a new strategy/provider by registering it
here; nothing else changes.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.ports.classifier import ClassifierPort
from core.ports.llm import LLMConnector

from .hybrid_classifier import HybridClassifier
from .llm_classifier import LLMClassifier
from .rule_based_classifier import RuleBasedClassifier
from .transformer_classifier import TransformerClassifier


def build_llm_provider(
    provider: str, *, settings, llm_config: dict | None = None
) -> LLMConnector:
    """Map LLM_PROVIDER -> LLMConnector. mock is the default (deterministic).
    `llm_config` is classification.yaml's `llm` section (model, temperature...)."""
    provider = (provider or "mock").lower()
    cfg = llm_config or {}
    if provider == "mock":
        from harness.mock_llm import MockLLMConnector

        return MockLLMConnector()
    if provider == "openai":  # pragma: no cover - needs creds + extra
        from .openai_llm import OpenAILLMConnector

        return OpenAILLMConnector(
            api_key=settings.openai_api_key,
            model_name=cfg.get("model_name", "gpt-4o-mini"),
            temperature=float(cfg.get("temperature", 0.0)),
            max_output_tokens=int(cfg.get("max_output_tokens", 300)),
        )
    if provider == "gemini":  # pragma: no cover - needs creds + extra
        from .gemini_llm import GeminiLLMConnector

        return GeminiLLMConnector(api_key=settings.gemini_api_key)
    raise ValueError(f"Unknown LLM provider: {provider!r}")


def build_classifier(
    config: ClassificationConfig,
    *,
    llm: LLMConnector | None = None,
    strategy_override: str | None = None,
) -> ClassifierPort:
    """Map CLASSIFIER_STRATEGY/classification.yaml -> ClassifierPort."""
    strategy = (strategy_override or config.strategy or "hybrid").lower()
    rule = RuleBasedClassifier(config)

    if strategy == "rule":
        return rule
    if strategy == "llm":
        if llm is None:
            raise ValueError("strategy 'llm' requires an LLMConnector")
        return LLMClassifier(config, llm)
    if strategy == "hybrid":
        llm_clf = LLMClassifier(config, llm) if llm is not None else None
        return HybridClassifier(config, rule, llm_clf)
    if strategy == "transformer":
        return TransformerClassifier(config)
    if strategy == "mock":
        from harness.mock_llm import MockClassifier

        return MockClassifier()
    raise ValueError(f"Unknown classifier strategy: {strategy!r}")
