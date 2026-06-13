"""FakeMailboxConnector — in-memory inbox implementing MailboxConnector. Lets
tests/the debug surface inject inbound replies and inspect sent messages,
labels, and read/unread state WITHOUT real Gmail. First-class test deliverable.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, datetime

from core.ports.mailbox import MailboxConnector, MailMessage, SendResult
from shared.errors import MailboxError


class FakeMailboxConnector(MailboxConnector):
    def __init__(self, *, fail_sends: int = 0) -> None:
        # thread_id -> list[MailMessage] (inbound + outbound, chronological)
        self.threads: dict[str, list[MailMessage]] = defaultdict(list)
        self.sent: list[MailMessage] = []
        self.labels: dict[str, set[str]] = defaultdict(set)
        self.unread: dict[str, bool] = defaultdict(lambda: True)
        # Test knob: fail the next N send_reply calls (simulate transient errors).
        self._fail_sends = fail_sends

    # --- test/debug injection helpers (not part of the port) ---
    def inject_inbound(
        self,
        *,
        mailbox_id: str,
        thread_id: str,
        body: str,
        sender_email: str = "creator@example.com",
        sender_name: str | None = "Creator",
        subject: str | None = "Re: Collaboration",
        received_at: datetime | None = None,
    ) -> MailMessage:
        msg = MailMessage(
            mailbox_id=mailbox_id,
            provider_message_id=f"in_{uuid.uuid4().hex[:12]}",
            provider_thread_id=thread_id,
            sender_email=sender_email,
            sender_name=sender_name,
            subject=subject,
            raw_body=body,
            received_at=received_at or datetime.now(UTC),
        )
        self.threads[thread_id].append(msg)
        self.unread[thread_id] = True
        return msg

    # --- MailboxConnector port ---
    def fetch_message(self, mailbox_id: str, message_id: str) -> MailMessage:
        for msgs in self.threads.values():
            for m in msgs:
                if m.provider_message_id == message_id:
                    return m
        raise KeyError(f"message {message_id} not found")

    def fetch_thread(self, mailbox_id: str, thread_id: str) -> list[MailMessage]:
        return list(self.threads.get(thread_id, []))

    def send_reply(self, mailbox_id: str, thread_id: str, body: str) -> SendResult:
        if self._fail_sends > 0:
            self._fail_sends -= 1
            raise MailboxError("simulated transient send failure")
        msg = MailMessage(
            mailbox_id=mailbox_id,
            provider_message_id=f"out_{uuid.uuid4().hex[:12]}",
            provider_thread_id=thread_id,
            sender_email="system@brand.example",
            sender_name="Brand Team",
            subject="Re: Collaboration",
            raw_body=body,
            received_at=datetime.now(UTC),
        )
        self.threads[thread_id].append(msg)
        self.sent.append(msg)
        return SendResult(provider_message_id=msg.provider_message_id, provider_thread_id=thread_id)

    def mark_read(self, mailbox_id: str, thread_id: str) -> None:
        self.unread[thread_id] = False

    def mark_unread(self, mailbox_id: str, thread_id: str) -> None:
        self.unread[thread_id] = True

    def apply_label(self, mailbox_id: str, thread_id: str, label: str) -> None:
        self.labels[thread_id].add(label)
