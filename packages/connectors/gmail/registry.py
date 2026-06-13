"""Per-mailbox Gmail connector registry + router — one process, all 3 inboxes.

Mailbox identity is DATA (the `mailboxes` table), not process config: each row
carries its own OAuth `token_path` (falling back to GMAIL_TOKEN_PATH for the
single-inbox setup). The registry builds and caches one authed GmailConnector
per mailbox; the router implements the MailboxConnector PORT by resolving the
right connector from the `mailbox_id` every port method already receives — so
the Orchestrator keeps speaking to ONE MailboxConnector and never learns there
are several accounts behind it.

`service_factory` is dependency-injected (token_path -> Gmail service) so the
whole registry/router is testable offline with FakeGmailService.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable

from core.ports.mailbox import MailboxConnector, MailMessage, SendResult
from db.models import Mailbox
from shared.errors import MailboxError
from sqlalchemy import select

from .gmail_connector import GmailConnector


def _default_service_factory(token_path: str):  # pragma: no cover - needs creds
    from .auth import build_service

    return build_service(token_path=token_path)


class GmailConnectorRegistry:
    def __init__(
        self,
        *,
        sessionmaker,
        settings,
        service_factory: Callable[[str], object] | None = None,
    ) -> None:
        self.sm = sessionmaker
        self._settings = settings
        self._service_factory = service_factory or _default_service_factory
        self._by_email: dict[str, GmailConnector] = {}
        self._email_by_id: dict[str, str] = {}

    def _mailbox_row(self, *, email: str | None = None, mailbox_id: str | None = None):
        with self.sm() as s:
            if email is not None:
                return s.execute(
                    select(Mailbox).where(Mailbox.email_address == email)
                ).scalar_one_or_none()
            return s.get(Mailbox, uuid.UUID(str(mailbox_id)))

    def for_email(self, email: str) -> GmailConnector:
        if email in self._by_email:
            return self._by_email[email]
        row = self._mailbox_row(email=email)
        token_path = (row.token_path if row else None) or self._settings.gmail_token_path
        if not token_path:
            raise MailboxError(f"No OAuth token configured for mailbox {email!r}")
        connector = GmailConnector(
            self._service_factory(token_path), mailbox_email=email
        )
        self._by_email[email] = connector
        return connector

    def for_mailbox_id(self, mailbox_id: str) -> GmailConnector:
        key = str(mailbox_id)
        email = self._email_by_id.get(key)
        if email is None:
            row = self._mailbox_row(mailbox_id=key)
            if row is None:
                raise MailboxError(f"Unknown mailbox id {key!r}")
            email = row.email_address
            self._email_by_id[key] = email
        return self.for_email(email)

    def active_gmail_mailboxes(self) -> list[Mailbox]:
        """Active Gmail rows (for the daily watch renewal across ALL inboxes)."""
        with self.sm() as s:
            return list(
                s.execute(
                    select(Mailbox).where(
                        Mailbox.provider == "gmail", Mailbox.is_active.is_(True)
                    )
                ).scalars()
            )


class GmailMailboxRouter(MailboxConnector):
    """MailboxConnector that fans out to the per-mailbox GmailConnector. The
    `mailbox_id` argument every port method carries (the leads' mailbox UUID)
    selects the account."""

    def __init__(self, registry: GmailConnectorRegistry) -> None:
        self.registry = registry

    def fetch_message(self, mailbox_id: str, message_id: str) -> MailMessage:
        return self.registry.for_mailbox_id(mailbox_id).fetch_message(mailbox_id, message_id)

    def fetch_thread(self, mailbox_id: str, thread_id: str) -> list[MailMessage]:
        return self.registry.for_mailbox_id(mailbox_id).fetch_thread(mailbox_id, thread_id)

    def send_reply(self, mailbox_id: str, thread_id: str, body: str) -> SendResult:
        return self.registry.for_mailbox_id(mailbox_id).send_reply(mailbox_id, thread_id, body)

    def mark_read(self, mailbox_id: str, thread_id: str) -> None:
        self.registry.for_mailbox_id(mailbox_id).mark_read(mailbox_id, thread_id)

    def mark_unread(self, mailbox_id: str, thread_id: str) -> None:
        self.registry.for_mailbox_id(mailbox_id).mark_unread(mailbox_id, thread_id)

    def apply_label(self, mailbox_id: str, thread_id: str, label: str) -> None:
        self.registry.for_mailbox_id(mailbox_id).apply_label(mailbox_id, thread_id, label)
