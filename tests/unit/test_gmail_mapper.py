"""Pure Gmail mapper tests — no google deps, no creds."""
from __future__ import annotations

import base64

from connectors.gmail.mapper import build_raw_reply, parse_message
from harness.fake_gmail import make_message


def test_parse_message_extracts_fields():
    msg = make_message(
        message_id="m1", thread_id="t1",
        sender="Jane Doe <jane@x.com>", subject="Re: Collab", body="Yes, interested!",
    )
    mm = parse_message(msg, mailbox_email="brand@gmail.com")
    assert mm.provider_message_id == "m1"
    assert mm.provider_thread_id == "t1"
    assert mm.sender_email == "jane@x.com"
    assert mm.sender_name == "Jane Doe"
    assert mm.subject == "Re: Collab"
    assert "interested" in mm.raw_body.lower()


def test_parse_multipart_prefers_text_plain():
    plain = base64.urlsafe_b64encode(b"the real reply").decode()
    html = base64.urlsafe_b64encode(b"<p>html version</p>").decode()
    msg = {
        "id": "m2", "threadId": "t2", "internalDate": "1700000000000",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "From", "value": "a@b.com"}],
            "parts": [
                {"mimeType": "text/html", "body": {"data": html}},
                {"mimeType": "text/plain", "body": {"data": plain}},
            ],
        },
    }
    mm = parse_message(msg, mailbox_email="brand@gmail.com")
    assert mm.raw_body == "the real reply"


def test_build_raw_reply_roundtrips():
    import email as _email

    raw = build_raw_reply(
        to="jane@x.com", subject="Collab", body="Hello there",
        in_reply_to="<abc123@mail.gmail.com>",
    )
    msg = _email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["To"] == "jane@x.com"
    assert msg["Subject"] == "Re: Collab"  # "Re:" prefix added once
    assert msg["In-Reply-To"] == "<abc123@mail.gmail.com>"
    assert msg["References"] == "<abc123@mail.gmail.com>"
    assert "Hello there" in msg.get_payload(decode=True).decode()


def test_parse_message_captures_rfc_message_id():
    msg = make_message(message_id="m9", rfc_message_id="<rfc-id-9@mail.gmail.com>")
    mm = parse_message(msg, mailbox_email="brand@gmail.com")
    assert mm.rfc_message_id == "<rfc-id-9@mail.gmail.com>"


def test_build_raw_reply_normalizes_bare_msg_id():
    import email as _email

    raw = build_raw_reply(to="j@x.com", subject="S", body="b", in_reply_to="bare-id")
    msg = _email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["In-Reply-To"] == "<bare-id>"
