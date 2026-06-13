"""MailboxConnector port. Core logic NEVER calls Gmail directly — only this.
Swap Gmail <-> Fake <-> Outlook by implementing this interface.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class MailMessage:
    mailbox_id: str
    provider_message_id: str
    provider_thread_id: str
    sender_email: str
    sender_name: str | None
    subject: str | None
    raw_body: str
    received_at: datetime
    # RFC-2822 Message-ID header (NOT the provider's API id) — what In-Reply-To/
    # References must reference for the recipient's client to thread correctly.
    rfc_message_id: str | None = None


@dataclass(frozen=True)
class SendResult:
    provider_message_id: str
    provider_thread_id: str


class MailboxConnector(ABC):
    @abstractmethod
    def fetch_message(self, mailbox_id: str, message_id: str) -> MailMessage: ...

    @abstractmethod
    def fetch_thread(self, mailbox_id: str, thread_id: str) -> list[MailMessage]: ...

    @abstractmethod
    def send_reply(self, mailbox_id: str, thread_id: str, body: str) -> SendResult: ...

    @abstractmethod
    def mark_read(self, mailbox_id: str, thread_id: str) -> None: ...

    @abstractmethod
    def mark_unread(self, mailbox_id: str, thread_id: str) -> None: ...

    @abstractmethod
    def apply_label(self, mailbox_id: str, thread_id: str, label: str) -> None: ...
