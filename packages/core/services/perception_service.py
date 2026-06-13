"""PerceptionService — the Phase 2 pipeline: raw email body -> latest reply ->
contact extraction -> intent classification. Pure composition over PORTS (parser,
extractor, classifier); knows nothing about Gmail/OpenAI. Orchestration (Phase 3)
feeds the resulting Perceived into the policy engine.

The confidence gate itself lives in the policy engine (`decide`), which routes
low-confidence/parse-failure classifications to a human. PerceptionService simply
produces the Classification (with its confidence) faithfully.

Decision 5 (extraction is rule-first, LLM-second): when `llm_confirms_contact` is
on and an LLM actually judged this reply, an extractor hit the LLM explicitly
contradicts is VETOED — a stray 8-digit number ("I charge 10000000") must not
flip whatsapp_present and stop follow-ups early. Rule-classified replies (no LLM
consulted) keep the extractor's verdict, and the LLM can still ADD a contact the
regex missed (the engine ORs classification flags in).
"""
from __future__ import annotations

import dataclasses

from core.domain.models import Classification, ContactExtraction, Perceived
from core.ports.classifier import ClassifierPort
from core.ports.extractor import ContactExtractorPort
from core.ports.reply_parser import ReplyParserPort


class PerceptionService:
    def __init__(
        self,
        parser: ReplyParserPort,
        extractor: ContactExtractorPort,
        classifier: ClassifierPort,
        *,
        llm_confirms_contact: bool = False,
    ) -> None:
        self._parser = parser
        self._extractor = extractor
        self._classifier = classifier
        self._llm_confirms = llm_confirms_contact

    def perceive(self, raw_body: str) -> Perceived:
        parsed = self._parser.parse(raw_body)
        # Extraction + classification run on the PARSED latest reply ONLY.
        contact = self._extractor.extract(parsed.latest_reply)
        classification = self._classifier.classify(parsed.latest_reply)
        contact = self._confirm_contact(contact, classification)
        return Perceived(
            parsed_reply=parsed.latest_reply,
            contact=contact,
            classification=classification,
        )

    def _confirm_contact(
        self, contact: ContactExtraction, clf: Classification
    ) -> ContactExtraction:
        # Only an LLM that successfully judged this reply may veto the extractor
        # (raw_output is set only by LLM-backed classifiers; llm_error means it
        # never actually judged the text).
        llm_judged = clf.raw_output is not None and clf.reason_category != "llm_error"
        if not (self._llm_confirms and llm_judged):
            return contact
        veto_whatsapp = contact.whatsapp_present and not clf.whatsapp_present
        veto_address = contact.address_present and not clf.address_present
        if not (veto_whatsapp or veto_address):
            return contact
        return dataclasses.replace(
            contact,
            whatsapp_present=contact.whatsapp_present and not veto_whatsapp,
            address_present=contact.address_present and not veto_address,
            phone_raw=None if veto_whatsapp else contact.phone_raw,
            phone_normalized=None if veto_whatsapp else contact.phone_normalized,
            address_raw=None if veto_address else contact.address_raw,
        )
