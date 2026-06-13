"""Pure mapping between Gmail API JSON and our domain MailMessage, plus building
the raw RFC-2822 payload for sends. No google deps here — fully unit-testable.
"""
from __future__ import annotations

import base64
from datetime import UTC, datetime
from email.mime.text import MIMEText
from email.utils import parseaddr

from core.ports.mailbox import MailMessage


def _b64url_decode(data: str) -> bytes:
    if not data:
        return b""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _headers(payload: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def _find_part(payload: dict, mime: str) -> str | None:
    """Recursively find the first part of the given mimeType that has body data."""
    if payload.get("mimeType") == mime and payload.get("body", {}).get("data"):
        return _b64url_decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    for part in payload.get("parts", []) or []:
        found = _find_part(part, mime)
        if found is not None:
            return found
    return None


def _extract_plain_text(payload: dict) -> str:
    """Prefer text/plain anywhere in the tree; fall back to html, then any body."""
    text = _find_part(payload, "text/plain")
    if text is not None:
        return text
    html = _find_part(payload, "text/html")
    if html is not None:
        return html
    data = payload.get("body", {}).get("data")
    return _b64url_decode(data).decode("utf-8", errors="replace") if data else ""


def _received_at(message: dict) -> datetime:
    internal = message.get("internalDate")
    if internal:
        return datetime.fromtimestamp(int(internal) / 1000, tz=UTC)
    return datetime.now(UTC)


def parse_message(message: dict, *, mailbox_email: str) -> MailMessage:
    payload = message.get("payload", {})
    headers = _headers(payload)
    sender_name, sender_email = parseaddr(headers.get("from", ""))
    return MailMessage(
        mailbox_id=mailbox_email,
        provider_message_id=message["id"],
        provider_thread_id=message["threadId"],
        sender_email=sender_email or None,
        sender_name=sender_name or None,
        subject=headers.get("subject"),
        raw_body=_extract_plain_text(payload),
        received_at=_received_at(message),
        rfc_message_id=headers.get("message-id"),
    )


def _angle(msg_id: str) -> str:
    """RFC-2822 msg-ids are <...>-delimited; normalize if the source wasn't."""
    msg_id = msg_id.strip()
    return msg_id if msg_id.startswith("<") else f"<{msg_id}>"


def build_raw_reply(
    *, to: str | None, subject: str | None, body: str, in_reply_to: str | None = None
) -> str:
    msg = MIMEText(body, _charset="utf-8")
    if to:
        msg["To"] = to
    subject = subject or "Re:"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    msg["Subject"] = subject
    if in_reply_to:
        # Must be the RFC Message-ID of the message being answered — Gmail
        # threads our copy via threadId, but the CREATOR's client threads on
        # In-Reply-To/References.
        msg["In-Reply-To"] = _angle(in_reply_to)
        msg["References"] = _angle(in_reply_to)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
