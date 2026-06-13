"""GmailConnector against FakeGmailService — exercises every port method incl.
the explicit UNREAD add/remove (decision 8) and label create/apply.
"""
from __future__ import annotations

import base64

from connectors.gmail.gmail_connector import GmailConnector
from harness.fake_gmail import FakeGmailService, make_message


def _svc():
    svc = FakeGmailService()
    svc.seed_message(make_message(message_id="m1", thread_id="t1", body="Interested!"))
    return svc


def test_send_reply_posts_into_thread():
    import email as _email

    svc = _svc()
    conn = GmailConnector(svc, mailbox_email="brand@gmail.com")
    res = conn.send_reply("mb", "t1", "Could you share your WhatsApp and address?")
    assert res.provider_thread_id == "t1"
    assert len(svc.sent) == 1
    mime = _email.message_from_bytes(base64.urlsafe_b64decode(svc.sent[0]["raw"]))
    assert mime["To"] == "creator@example.com"  # replied to the thread's sender
    assert "WhatsApp" in mime.get_payload(decode=True).decode()


def test_followup_replies_to_creator_not_to_self():
    """Regression: once we've replied, the thread's last message is OUR outbound;
    the follow-up must still go to the creator, never back to the mailbox itself."""
    import email as _email

    svc = FakeGmailService()
    # thread = creator's inbound, then our own Stage-1 outbound (as Gmail threads it)
    svc.seed_message(make_message(
        message_id="in1", thread_id="t1", sender="Creator <creator@example.com>", body="Interested!"
    ))
    svc.seed_message(make_message(
        message_id="out1", thread_id="t1", sender="Brand <brand@gmail.com>",
        body="Stage 1", label_ids=["SENT"],
    ))
    conn = GmailConnector(svc, mailbox_email="brand@gmail.com")  # we ARE brand@
    conn.send_reply("mb", "t1", "Just checking in — share your WhatsApp + address?")

    mime = _email.message_from_bytes(base64.urlsafe_b64decode(svc.sent[-1]["raw"]))
    assert mime["To"] == "creator@example.com"  # not brand@gmail.com (ourselves)


def test_mark_read_removes_unread_label():
    svc = _svc()
    GmailConnector(svc).mark_read("mb", "t1")
    assert svc.modifications[-1]["removeLabelIds"] == ["UNREAD"]
    assert "UNREAD" not in svc.store_threads["t1"][0]["labelIds"]


def test_mark_unread_adds_unread_label():
    svc = _svc()
    conn = GmailConnector(svc)
    conn.mark_read("mb", "t1")
    conn.mark_unread("mb", "t1")
    assert "UNREAD" in svc.store_threads["t1"][0]["labelIds"]


def test_apply_label_creates_then_adds():
    svc = _svc()
    conn = GmailConnector(svc)
    conn.apply_label("mb", "t1", "AutoResponder/Needs Human")
    assert any(label["name"] == "AutoResponder/Needs Human" for label in svc.store_labels)
    assert svc.modifications[-1]["addLabelIds"][0].startswith("Label_")
    # second apply reuses the cached id (no duplicate label created)
    conn.apply_label("mb", "t1", "AutoResponder/Needs Human")
    assert sum(label["name"] == "AutoResponder/Needs Human" for label in svc.store_labels) == 1


def test_list_history_keeps_inbound_drops_sent():
    svc = FakeGmailService()
    svc.seed_history(
        message=make_message(message_id="i1", thread_id="t1", label_ids=["INBOX", "UNREAD"])
    )
    svc.seed_history(message=make_message(message_id="s1", thread_id="t2", label_ids=["SENT"]))
    refs = GmailConnector(svc).list_history("100")
    ids = {r["id"] for r in refs}
    assert "i1" in ids and "s1" not in ids
