"""GmailConnector — the real MailboxConnector adapter. The googleapiclient
`service` is dependency-injected so every path is testable offline with a fake.

Key correctness points (CLAUDE.md decision 8): reading a message does NOT clear
UNREAD; mark_read explicitly removes the UNREAD label and mark_unread adds it.
Labels are applied by name (resolved to ids, created on first use).
"""
from __future__ import annotations

from core.ports.mailbox import MailboxConnector, MailMessage, SendResult
from shared.errors import HistoryExpiredError

from .mapper import build_raw_reply, parse_message


def _http_status(exc: Exception) -> int | None:
    """Best-effort HTTP status from a googleapiclient HttpError (without importing
    it, so the connector stays import-light)."""
    resp = getattr(exc, "resp", None)
    return getattr(resp, "status", None) or getattr(exc, "status_code", None)


class GmailConnector(MailboxConnector):
    def __init__(self, service, *, user_id: str = "me", mailbox_email: str = "me") -> None:
        self._svc = service
        self._user = user_id
        self._email = mailbox_email
        self._label_ids: dict[str, str] = {}

    # --- MailboxConnector port ---
    def fetch_message(self, mailbox_id: str, message_id: str) -> MailMessage:
        msg = (
            self._svc.users()
            .messages()
            .get(userId=self._user, id=message_id, format="full")
            .execute()
        )
        return parse_message(msg, mailbox_email=self._email)

    def fetch_thread(self, mailbox_id: str, thread_id: str) -> list[MailMessage]:
        thread = (
            self._svc.users()
            .threads()
            .get(userId=self._user, id=thread_id, format="full")
            .execute()
        )
        return [parse_message(m, mailbox_email=self._email) for m in thread.get("messages", [])]

    def send_reply(self, mailbox_id: str, thread_id: str, body: str) -> SendResult:
        thread = self.fetch_thread(mailbox_id, thread_id)
        # Reply to the most recent message NOT from this mailbox (the creator) —
        # never to our own previous outbound (which is what `thread[-1]` becomes
        # after we've already replied once, e.g. the Stage-2 follow-up).
        own = (self._email or "").lower()
        external = [m for m in thread if (m.sender_email or "").lower() != own]
        target = external[-1] if external else (thread[-1] if thread else None)
        raw = build_raw_reply(
            to=target.sender_email if target else None,
            subject=target.subject if target else None,
            body=body,
            # The RFC Message-ID header, never the Gmail API id — In-Reply-To
            # with an API id breaks threading in the creator's mail client.
            in_reply_to=target.rfc_message_id if target else None,
        )
        sent = (
            self._svc.users()
            .messages()
            .send(userId=self._user, body={"raw": raw, "threadId": thread_id})
            .execute()
        )
        return SendResult(
            provider_message_id=sent["id"],
            provider_thread_id=sent.get("threadId", thread_id),
        )

    def mark_read(self, mailbox_id: str, thread_id: str) -> None:
        self._modify(thread_id, remove=["UNREAD"])

    def mark_unread(self, mailbox_id: str, thread_id: str) -> None:
        self._modify(thread_id, add=["UNREAD"])

    def apply_label(self, mailbox_id: str, thread_id: str, label: str) -> None:
        self._modify(thread_id, add=[self._label_id(label)])

    # --- Gmail-specific helpers used by ingestion (not part of the port) ---
    def list_history(self, start_history_id: str) -> list[dict]:
        """Inbound messages added since start_history_id (INBOX, not SENT)."""
        added: list[dict] = []
        page_token = None
        while True:
            try:
                resp = (
                    self._svc.users()
                    .history()
                    .list(
                        userId=self._user,
                        startHistoryId=start_history_id,
                        historyTypes=["messageAdded"],
                        pageToken=page_token,
                    )
                    .execute()
                )
            except Exception as exc:  # noqa: BLE001
                if _http_status(exc) == 404:
                    raise HistoryExpiredError(
                        f"historyId {start_history_id} too old"
                    ) from exc
                raise
            for record in resp.get("history", []):
                for entry in record.get("messagesAdded", []):
                    m = entry["message"]
                    labels = m.get("labelIds", [])
                    if "INBOX" in labels and "SENT" not in labels:
                        added.append({"id": m["id"], "threadId": m.get("threadId")})
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return added

    def list_unread_inbox(self, max_results: int = 50) -> list[str]:
        resp = (
            self._svc.users()
            .messages()
            .list(userId=self._user, q="is:unread in:inbox", maxResults=max_results)
            .execute()
        )
        return [m["id"] for m in resp.get("messages", [])]

    # --- internals ---
    def _modify(
        self, thread_id: str, *, add: list[str] | None = None, remove: list[str] | None = None
    ) -> None:
        self._svc.users().threads().modify(
            userId=self._user,
            id=thread_id,
            body={"addLabelIds": add or [], "removeLabelIds": remove or []},
        ).execute()

    def _label_id(self, name: str) -> str:
        if name in self._label_ids:
            return self._label_ids[name]
        resp = self._svc.users().labels().list(userId=self._user).execute()
        for label in resp.get("labels", []):
            self._label_ids[label["name"]] = label["id"]
        if name in self._label_ids:
            return self._label_ids[name]
        created = (
            self._svc.users()
            .labels()
            .create(
                userId=self._user,
                body={
                    "name": name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                },
            )
            .execute()
        )
        self._label_ids[name] = created["id"]
        return created["id"]
