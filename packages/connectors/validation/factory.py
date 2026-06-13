"""Validation connector factory. noop now (no post-validation per spec); real
phone/address validators register here later — swapped purely by config."""
from __future__ import annotations

from core.ports.validation import ValidationConnector


def build_validation(provider: str) -> ValidationConnector:
    provider = (provider or "noop").lower()
    if provider == "noop":
        from .noop_validator import NoopValidator

        return NoopValidator()
    if provider in ("phone", "address"):  # pragma: no cover - future
        raise NotImplementedError(f"{provider} validator is a future extension point.")
    raise ValueError(f"Unknown validation provider: {provider!r}")
