"""NoopValidator — per spec, no post-validation. Stores everything as-is with
status not_validated. Real phone/address validators swap in later via config.
"""
from __future__ import annotations

from core.domain.enums import ValidationStatus
from core.ports.validation import ValidationConnector, ValidationResult


class NoopValidator(ValidationConnector):
    def validate_phone(self, raw: str) -> ValidationResult:
        return ValidationResult(status=ValidationStatus.NOT_VALIDATED.value)

    def validate_address(self, raw: str) -> ValidationResult:
        return ValidationResult(status=ValidationStatus.NOT_VALIDATED.value)
