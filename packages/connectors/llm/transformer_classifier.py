"""Future strategy seam: a fine-tuned transformer (e.g. DistilBERT) trained on
labelled reply data. The interface is defined NOW so it drops in via config
(CLASSIFIER_STRATEGY=transformer) with zero changes to core/orchestration.
Implementation lands once labelled data exists (extras: `transformer`).
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig
from core.domain.models import Classification
from core.ports.classifier import ClassifierPort


class TransformerClassifier(ClassifierPort):
    def __init__(self, config: ClassificationConfig) -> None:
        self._cfg = config.transformer  # model_path, device, label_map_path

    def classify(self, text: str) -> Classification:  # pragma: no cover - future work
        raise NotImplementedError(
            "TransformerClassifier is a defined seam for a future fine-tuned model. "
            "Provide transformer.model_path + label_map_path and install the "
            "`transformer` extra to enable it."
        )
