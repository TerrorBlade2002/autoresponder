"""ValidationConnector port — NoopValidator now (no post-validation per spec);
phone/address validators can be swapped in later without touching core.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationResult:
    status: str  # ValidationStatus value
    detail: str | None = None


class ValidationConnector(ABC):
    @abstractmethod
    def validate_phone(self, raw: str) -> ValidationResult: ...

    @abstractmethod
    def validate_address(self, raw: str) -> ValidationResult: ...
