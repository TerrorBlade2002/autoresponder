"""Contact extractor: rule-first, config-driven, on the PARSED reply only."""
from __future__ import annotations

from connectors.extraction.rule_contact_extractor import RuleContactExtractor
from connectors.parsing.heuristic_parser import HeuristicReplyParser


def test_extracts_international_whatsapp(classification_config):
    ex = RuleContactExtractor(classification_config)
    r = ex.extract("You can reach me on WhatsApp at +91 98765 43210.")
    assert r.whatsapp_present is True
    assert r.phone_normalized == "+919876543210"
    assert r.address_present is False


def test_extracts_address_by_keyword_and_street(classification_config):
    ex = RuleContactExtractor(classification_config)
    assert ex.extract("My address is somewhere downtown").address_present is True
    assert ex.extract("12 MG Road, Bengaluru 560001").address_present is True


def test_no_false_positive_on_short_number(classification_config):
    ex = RuleContactExtractor(classification_config)
    assert ex.extract("call me at 12345").whatsapp_present is False  # 5 digits < min


def test_plain_interest_has_no_contact(classification_config):
    ex = RuleContactExtractor(classification_config)
    r = ex.extract("Yes, I'm interested! Tell me more.")
    assert r.whatsapp_present is False
    assert r.address_present is False


def test_parsed_reply_guards_against_signature_quote_false_positive(
    classification_config, load_email
):
    """The core correctness fix: a number/address in the signature or quoted
    history must NOT be treated as contact shared in THIS reply."""
    ex = RuleContactExtractor(classification_config)
    raw = load_email("interested_no_contact.txt")

    # Running on the RAW body would wrongly find the signature/quoted phone...
    assert ex.extract(raw).whatsapp_present is True
    # ...but on the PARSED latest reply, there is no contact.
    parsed = HeuristicReplyParser().parse(raw).latest_reply
    on_parsed = ex.extract(parsed)
    assert on_parsed.whatsapp_present is False
    assert on_parsed.address_present is False
