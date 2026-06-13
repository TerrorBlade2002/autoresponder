"""Gmail push-notification watch management. `users.watch` must be renewed at
least every 7 days (Google recommends daily); a beat job calls renew_watch for
each active mailbox, and the returned historyId seeds reconciliation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from db.models import Mailbox
from sqlalchemy import select


@dataclass(frozen=True)
class WatchResult:
    history_id: str
    expiration_ms: int


def start_watch(service, *, topic_name: str, user_id: str = "me", label_ids=None) -> WatchResult:
    """Register a watch so Gmail publishes change notifications to a Pub/Sub topic."""
    body = {"topicName": topic_name, "labelIds": label_ids or ["INBOX"]}
    resp = service.users().watch(userId=user_id, body=body).execute()
    return WatchResult(history_id=str(resp["historyId"]), expiration_ms=int(resp["expiration"]))


def stop_watch(service, *, user_id: str = "me") -> None:  # pragma: no cover - trivial
    service.users().stop(userId=user_id).execute()


def renew_watch(
    service, sessionmaker, *, email_address: str, topic_name: str, user_id: str = "me"
) -> WatchResult:
    """(Re)register the watch for one mailbox and persist the new expiry. Calling
    `users.watch` again extends the 7-day expiry; run this daily per mailbox. One
    `service` is authed for one mailbox, so the scheduler calls this per inbox."""
    result = start_watch(service, topic_name=topic_name, user_id=user_id)
    with sessionmaker() as s:
        mailbox = s.execute(
            select(Mailbox).where(Mailbox.email_address == email_address)
        ).scalar_one_or_none()
        if mailbox is not None:
            mailbox.watch_expiration_at = datetime.fromtimestamp(
                result.expiration_ms / 1000, tz=UTC
            )
            if not mailbox.last_history_id:
                mailbox.last_history_id = result.history_id
            s.commit()
    return result
