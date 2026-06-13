"""Reply parser: latest reply only, quoted history + signature stripped."""
from __future__ import annotations

from connectors.parsing.heuristic_parser import HeuristicReplyParser


def test_strips_quoted_history_and_signature(load_email):
    parsed = HeuristicReplyParser().parse(load_email("interested_no_contact.txt"))
    body = parsed.latest_reply
    assert "interested" in body.lower()
    # The signature + quoted contact details must be GONE.
    assert "Baker Street" not in body
    assert "+44 7700 900123" not in body
    assert "9876543210" not in body
    assert "MG Road" not in body
    assert parsed.quoted_history_removed is True
    assert parsed.signature_removed is True


def test_plain_reply_without_quotes_is_unchanged():
    parsed = HeuristicReplyParser().parse("Yes, count me in!")
    assert parsed.latest_reply == "Yes, count me in!"
    assert parsed.quoted_history_removed is False


def test_empty_body():
    assert HeuristicReplyParser().parse("").latest_reply == ""
