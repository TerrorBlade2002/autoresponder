"""Gmail Pub/Sub PULL ingestion — the local/testing-friendly transport.

Two transports deliver the same `{emailAddress, historyId}` notification and both
converge on GmailIngestionService.reconcile:
  - PUSH: Pub/Sub POSTs to /webhooks/gmail (needs a public URL/ngrok).
  - PULL: this consumer pulls from a subscription (works from localhost, no ngrok).

The subscriber client is dependency-injected so every path is testable offline
with a fake (mirrors the GmailConnector pattern). Enable with the `gmail` extra.
"""
from __future__ import annotations

import base64
import json
from collections.abc import Callable

from shared.logging import get_logger

log = get_logger("gmail_pubsub")


def decode_notification(data) -> dict:
    """Decode a Gmail Pub/Sub message payload into {emailAddress, historyId}.
    Robust to both raw-JSON (pull client) and base64-JSON (push envelope) forms."""
    raw = bytes(data) if isinstance(data, (bytes, bytearray)) else str(data).encode()
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return json.loads(base64.b64decode(raw))


class PubSubSubscriber:
    """Thin wrapper over a Pub/Sub SubscriberClient. `pull_once` is the unit of
    work (sync pull + ack); a long-running consumer just loops it."""

    def __init__(self, client, subscription_path: str) -> None:
        self._client = client
        self._sub = subscription_path

    def pull_once(self, max_messages: int = 10) -> list[dict]:
        resp = self._client.pull(
            request={"subscription": self._sub, "max_messages": max_messages}
        )
        notifications, ack_ids = [], []
        for received in resp.received_messages:
            notifications.append(decode_notification(received.message.data))
            ack_ids.append(received.ack_id)
        if ack_ids:
            self._client.acknowledge(request={"subscription": self._sub, "ack_ids": ack_ids})
        return notifications


def pull_and_dispatch(
    subscriber: PubSubSubscriber,
    dispatch: Callable[[str, str], object],
    *,
    max_messages: int = 10,
) -> int:
    """Pull notifications and hand each to `dispatch(email, history_id)`. Shared by
    the /debug one-shot pull and the long-running consumer."""
    notifications = subscriber.pull_once(max_messages=max_messages)
    for n in notifications:
        dispatch(n["emailAddress"], str(n["historyId"]))
    return len(notifications)


def build_subscriber(*, subscription: str, token_path: str) -> PubSubSubscriber:  # pragma: no cover
    """Build a real subscriber from the user OAuth token (needs the `gmail` extra)."""
    try:
        from google.cloud import pubsub_v1
    except ImportError as exc:
        raise RuntimeError("Pub/Sub pull needs the `gmail` extra (google-cloud-pubsub).") from exc

    from connectors.gmail.auth import build_user_credentials

    client = pubsub_v1.SubscriberClient(credentials=build_user_credentials(token_path))
    return PubSubSubscriber(client, subscription)
