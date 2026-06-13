"""Rule-first contact/address extractor. Deterministic, cheap, config-driven.

CONTRACT: callers pass the PARSED latest reply only (never the raw body) — this
is what prevents false positives from signatures/quoted history flipping
whatsapp_present and stopping follow-ups early. Phone thresholds and address
signals come from classification.yaml (no hardcoded values/phrases).
"""
from __future__ import annotations

import re

from core.config_objects import ClassificationConfig
from core.domain.models import ContactExtraction
from core.ports.extractor import ContactExtractorPort

# Candidate phone-like sequences: optional +, then digits with common separators.
_PHONE_CANDIDATE = re.compile(r"(?<![\w])(\+?\d[\d\s().\-]{5,}\d)(?![\w])")
# A number immediately followed by a street-type word implies an address.
# (__TYPES__ is replaced with the configured street types; avoids str.format
# clashing with the regex's own {1,5} quantifier.)
_STREET_NUM = r"\b\d{1,5}\b[\s,]+[A-Za-z][\w\s.,'-]*?\b(__TYPES__)\b"


class RuleContactExtractor(ContactExtractorPort):
    def __init__(self, config: ClassificationConfig) -> None:
        ex = config.extraction
        self._min = int(ex.get("phone_min_digits", 8))
        self._max = int(ex.get("phone_max_digits", 15))
        self._address_keywords = [k.lower() for k in ex.get("address_keywords", [])]
        street_types = [re.escape(t) for t in ex.get("address_street_types", [])]
        self._street_re = (
            re.compile(
                _STREET_NUM.replace("__TYPES__", "|".join(street_types)), re.IGNORECASE
            )
            if street_types
            else None
        )

    def extract(self, parsed_reply_text: str) -> ContactExtraction:
        text = parsed_reply_text or ""
        phone_raw, phone_norm = self._find_phone(text)
        address_raw = self._find_address(text)
        whatsapp_present = phone_raw is not None
        address_present = address_raw is not None
        confidence = 0.9 if (whatsapp_present or address_present) else 0.0
        return ContactExtraction(
            whatsapp_present=whatsapp_present,
            address_present=address_present,
            phone_raw=phone_raw,
            phone_normalized=phone_norm,
            address_raw=address_raw,
            confidence=confidence,
        )

    def _find_phone(self, text: str) -> tuple[str | None, str | None]:
        for match in _PHONE_CANDIDATE.finditer(text):
            raw = match.group(1).strip()
            has_plus = raw.lstrip().startswith("+")
            digits = re.sub(r"\D", "", raw)
            if self._min <= len(digits) <= self._max:
                normalized = ("+" + digits) if has_plus else digits
                return raw, normalized
        return None, None

    def _find_address(self, text: str) -> str | None:
        # Capture only the LINE(S) carrying the address signal, never the whole
        # reply — address_raw must be the address, not the entire email text.
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        hits = [
            ln
            for ln in lines
            if any(k in ln.lower() for k in self._address_keywords)
            or (self._street_re and self._street_re.search(ln))
        ]
        return "\n".join(hits) if hits else None
