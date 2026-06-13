"""FakePubSubClient — in-memory stand-in for a Pub/Sub SubscriberClient, matching
the subset PubSubSubscriber uses (pull/acknowledge). Lets the pull path be tested
offline with no Google client and no credentials.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass


@dataclass
class _Message:
    data: bytes


@dataclass
class _Received:
    ack_id: str
    message: _Message


class _PullResponse:
    def __init__(self, received_messages):
        self.received_messages = received_messages


class FakePubSubClient:
    def __init__(self):
        self._queue: list[_Received] = []
        self.acked: list[str] = []

    def publish_notification(self, *, email: str, history_id: str, base64_encode: bool = False):
        """Seed a Gmail-style notification onto the subscription."""
        payload = json.dumps({"emailAddress": email, "historyId": history_id}).encode()
        if base64_encode:
            payload = base64.b64encode(payload)
        self._queue.append(_Received(ack_id=f"ack-{len(self._queue)}", message=_Message(payload)))

    # --- SubscriberClient surface used by PubSubSubscriber ---
    def pull(self, *, request):
        n = request.get("max_messages", 10)
        batch, self._queue = self._queue[:n], self._queue[n:]
        return _PullResponse(batch)

    def acknowledge(self, *, request):
        self.acked.extend(request.get("ack_ids", []))
