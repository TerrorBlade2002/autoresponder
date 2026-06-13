"""ClassifierPort — the swappable intent-classification STRATEGY.

This is the seam the user asked for: today rule-based + LLM (hybrid); later a
fine-tuned DistilBERT/transformer trained on labelled data — all behind this
one interface, selected by config (CLASSIFIER_STRATEGY / classification.yaml).
Core orchestration depends on this ABC, never on a concrete classifier.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from core.domain.models import Classification


class ClassifierPort(ABC):
    @abstractmethod
    def classify(self, text: str) -> Classification:
        """Classify the parsed latest reply into a canonical Intent + confidence."""

    @property
    def name(self) -> str:
        return self.__class__.__name__
