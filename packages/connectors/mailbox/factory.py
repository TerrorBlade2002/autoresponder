"""Mailbox provider factory: fake (in-memory harness) or gmail.

Gmail with a `sessionmaker` returns the multi-inbox ROUTER (per-mailbox
connectors resolved from the `mailboxes` table — all 3 inboxes in one process).
Without one it falls back to a single connector authed from GMAIL_TOKEN_PATH
(standalone scripts).
"""
from __future__ import annotations

from core.ports.mailbox import MailboxConnector


def build_mailbox(provider: str, *, settings=None, sessionmaker=None) -> MailboxConnector:
    provider = (provider or "fake").lower()
    if provider == "fake":
        from harness.fake_mailbox import FakeMailboxConnector

        return FakeMailboxConnector()
    if provider == "gmail":  # pragma: no cover - needs creds + `gmail` extra
        if sessionmaker is not None:
            from connectors.gmail.registry import GmailConnectorRegistry, GmailMailboxRouter

            return GmailMailboxRouter(
                GmailConnectorRegistry(sessionmaker=sessionmaker, settings=settings)
            )
        from connectors.gmail.auth import build_service
        from connectors.gmail.gmail_connector import GmailConnector

        service = build_service(token_path=settings.gmail_token_path)
        return GmailConnector(service, mailbox_email=settings.gmail_user_email or "me")
    raise ValueError(f"Unknown mailbox provider: {provider!r}")
