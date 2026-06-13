"""FakeGmailService — an in-memory stand-in for the googleapiclient Gmail
`service` resource. Mimics the chainable `.users().messages().get(...).execute()`
shape so GmailConnector + ingestion are fully testable without Google or creds.
"""
from __future__ import annotations

import itertools
import uuid


class _Req:
    """A pending request; .execute() returns the precomputed result."""

    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class FakeHttpError(Exception):
    """Mimics googleapiclient.errors.HttpError enough for status detection."""

    def __init__(self, status: int):
        self.resp = type("_Resp", (), {"status": status})()
        super().__init__(f"HTTP {status}")


def make_message(
    *,
    message_id: str | None = None,
    thread_id: str = "thread-1",
    sender: str = "Creator <creator@example.com>",
    subject: str = "Re: Collaboration",
    body: str = "Interested, please share details",
    label_ids: list[str] | None = None,
    internal_date_ms: int = 1_700_000_000_000,
    rfc_message_id: str | None = None,
) -> dict:
    import base64

    mid = message_id or f"m_{uuid.uuid4().hex[:8]}"
    raw = base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii")
    return {
        "id": mid,
        "threadId": thread_id,
        "labelIds": label_ids or ["INBOX", "UNREAD"],
        "internalDate": str(internal_date_ms),
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                # Real Gmail messages always carry an RFC Message-ID header.
                {"name": "Message-ID", "value": rfc_message_id or f"<{mid}@mail.gmail.com>"},
            ],
            "body": {"data": raw},
        },
    }


class FakeGmailService:
    # Data stores use `store_*` names so they don't shadow the googleapiclient
    # method surface (users()/messages()/threads()/labels()/history()).
    def __init__(self, *, mailbox_email: str = "brand@gmail.com"):
        self.mailbox_email = mailbox_email
        self.store_messages: dict[str, dict] = {}
        self.store_threads: dict[str, list[dict]] = {}
        self.store_labels: list[dict] = []
        self.sent: list[dict] = []
        self.modifications: list[dict] = []
        self.store_history: list[dict] = []
        self.watches: list[dict] = []
        self.history_expired = False  # set True to simulate a Gmail 404 on history
        self._label_seq = itertools.count(1)

    # --- seeding helpers ---
    def seed_message(self, msg: dict) -> None:
        self.store_messages[msg["id"]] = msg
        self.store_threads.setdefault(msg["threadId"], []).append(msg)

    def seed_history(self, *, message: dict) -> None:
        self.seed_message(message)
        self.store_history.append(
            {"messagesAdded": [{"message": {
                "id": message["id"],
                "threadId": message["threadId"],
                "labelIds": message.get("labelIds", []),
            }}]}
        )

    # --- googleapiclient-shaped surface ---
    def users(self):
        return self

    def messages(self):
        return _Messages(self)

    def threads(self):
        return _Threads(self)

    def labels(self):
        return _Labels(self)

    def history(self):
        return _History(self)

    def watch(self, *, userId, body):
        self.watches.append(body)
        return _Req({"historyId": "10001", "expiration": "1893456000000"})

    def stop(self, *, userId):
        return _Req({})


class _Messages:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def get(self, *, userId, id, format=None):
        return _Req(self.svc.store_messages[id])

    def list(self, *, userId, q=None, maxResults=None):
        unread = [
            {"id": m["id"]}
            for m in self.svc.store_messages.values()
            if "UNREAD" in m.get("labelIds", []) and "INBOX" in m.get("labelIds", [])
        ]
        return _Req({"messages": unread})

    def send(self, *, userId, body):
        msg_id = f"out_{uuid.uuid4().hex[:8]}"
        record = {"id": msg_id, "threadId": body.get("threadId"), "raw": body.get("raw")}
        self.svc.sent.append(record)
        # Fidelity: real Gmail adds the sent message INTO the thread (this gap
        # once hid a follow-up-replied-to-our-own-message bug). Decode the MIME
        # so the threaded copy carries real headers/body.
        import base64
        import email as _email

        mime = _email.message_from_bytes(base64.urlsafe_b64decode(record["raw"] or ""))
        self.svc.seed_message(
            make_message(
                message_id=msg_id,
                thread_id=body.get("threadId") or "thread-1",
                sender=f"Brand <{self.svc.mailbox_email}>",
                subject=mime["Subject"] or "Re:",
                body=(mime.get_payload(decode=True) or b"").decode("utf-8", "replace"),
                label_ids=["SENT"],
            )
        )
        return _Req({"id": msg_id, "threadId": body.get("threadId")})


class _Threads:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def get(self, *, userId, id, format=None):
        return _Req({"messages": self.svc.store_threads.get(id, [])})

    def modify(self, *, userId, id, body):
        self.svc.modifications.append({"thread_id": id, **body})
        # reflect UNREAD changes on stored messages for round-trip assertions
        for msg in self.svc.store_threads.get(id, []):
            labels = set(msg.get("labelIds", []))
            labels |= set(body.get("addLabelIds", []))
            labels -= set(body.get("removeLabelIds", []))
            msg["labelIds"] = list(labels)
        return _Req({"id": id})


class _Labels:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def list(self, *, userId):
        return _Req({"labels": list(self.svc.store_labels)})

    def create(self, *, userId, body):
        label = {"id": f"Label_{next(self.svc._label_seq)}", "name": body["name"]}
        self.svc.store_labels.append(label)
        return _Req(label)


class _History:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def list(self, *, userId, startHistoryId, historyTypes=None, pageToken=None):
        if self.svc.history_expired:
            raise FakeHttpError(404)
        return _Req({"history": list(self.svc.store_history)})
