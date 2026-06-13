"""GmailIngestionService — turns Gmail change signals into processed leads.

- reconcile(): on a Pub/Sub notification, walk history.list from the mailbox's
  stored historyId, fetch each new inbound message, and hand it to the
  Orchestrator (which dedups + processes). Advances stored historyId.
- poll(): low-frequency safety net (notifications can be missed) — process
  currently-unread inbox messages; inbox dedup makes repeats no-ops.

Multi-inbox: `connector_for` resolves the per-mailbox GmailConnector from the
notification's email address (the registry in production); passing a single
`connector` still works for single-inbox setups and tests.
"""
from __future__ import annotations

from collections.abc import Callable

from db.models import Mailbox
from shared.errors import HistoryExpiredError
from shared.logging import get_logger
from sqlalchemy import select

log = get_logger("gmail_ingestion")


class GmailIngestionService:
    def __init__(
        self,
        *,
        sessionmaker,
        orchestrator,
        connector=None,
        connector_for: Callable[[str], object] | None = None,
    ) -> None:
        if connector is None and connector_for is None:
            raise ValueError("Provide `connector` (single inbox) or `connector_for`.")
        self.sm = sessionmaker
        self.orchestrator = orchestrator
        self.connector = connector  # single-inbox convenience (tests, scripts)
        self._connector_for = connector_for or (lambda _email: connector)

    def _mailbox(self, session, email_address: str) -> Mailbox | None:
        return session.execute(
            select(Mailbox).where(Mailbox.email_address == email_address)
        ).scalar_one_or_none()

    def reconcile(self, *, email_address: str, history_id: str) -> int:
        with self.sm() as s:
            mailbox = self._mailbox(s, email_address)
            if mailbox is None:
                log.warning("reconcile_unknown_mailbox", email=email_address)
                return 0
            mailbox_id = mailbox.id
            start = mailbox.last_history_id or history_id

        connector = self._connector_for(email_address)
        try:
            refs = connector.list_history(start)
            count = self._ingest_ids(connector, mailbox_id, [r["id"] for r in refs])
        except HistoryExpiredError:
            # Stored historyId aged out (Gmail 404). Recover with a full poll of
            # the current unread inbox; inbox dedup keeps it idempotent.
            log.warning("history_expired_full_resync", email=email_address)
            count = self.poll(email_address=email_address)

        with self.sm() as s:
            mailbox = self._mailbox(s, email_address)
            if mailbox is not None:
                mailbox.last_history_id = str(history_id)
                s.commit()
        return count

    def poll(self, *, email_address: str, max_results: int = 50) -> int:
        with self.sm() as s:
            mailbox = self._mailbox(s, email_address)
            if mailbox is None:
                return 0
            mailbox_id = mailbox.id
        connector = self._connector_for(email_address)
        ids = connector.list_unread_inbox(max_results=max_results)
        return self._ingest_ids(connector, mailbox_id, ids)

    def _ingest_ids(self, connector, mailbox_id, message_ids: list[str]) -> int:
        count = 0
        for message_id in message_ids:
            msg = connector.fetch_message(str(mailbox_id), message_id)
            self.orchestrator.ingest_and_process(
                mailbox_id=mailbox_id,
                provider_message_id=msg.provider_message_id,
                provider_thread_id=msg.provider_thread_id,
                raw_body=msg.raw_body,
                sender_email=msg.sender_email,
                sender_name=msg.sender_name,
                subject=msg.subject,
                received_at=msg.received_at,
            )
            count += 1
        return count
