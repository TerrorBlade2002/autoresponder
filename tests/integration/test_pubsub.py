"""Pub/Sub PULL ingestion — decode, pull+ack, dispatch, and the /debug/gmail/pull
endpoint. Offline via FakePubSubClient (no google-cloud-pubsub, no creds).
"""
from __future__ import annotations

from connectors.gmail.pubsub import PubSubSubscriber, decode_notification, pull_and_dispatch
from harness.fake_pubsub import FakePubSubClient

import apps.api.composition as composition
import apps.api.routes.debug as debug_routes


def test_decode_notification_raw_and_base64():
    assert decode_notification(b'{"emailAddress":"a@b.com","historyId":7}') == {
        "emailAddress": "a@b.com", "historyId": 7,
    }
    import base64
    import json

    enc = base64.b64encode(json.dumps({"emailAddress": "c@d.com", "historyId": 9}).encode())
    assert decode_notification(enc) == {"emailAddress": "c@d.com", "historyId": 9}


def test_pull_once_decodes_and_acks():
    client = FakePubSubClient()
    client.publish_notification(email="a@b.com", history_id="11")
    client.publish_notification(email="a@b.com", history_id="12", base64_encode=True)
    sub = PubSubSubscriber(client, "projects/p/subscriptions/s")

    out = sub.pull_once()
    assert [str(n["historyId"]) for n in out] == ["11", "12"]
    assert len(client.acked) == 2  # both acknowledged
    assert sub.pull_once() == []   # drained


def test_pull_and_dispatch_calls_reconcile_per_notification():
    client = FakePubSubClient()
    client.publish_notification(email="creator@x.com", history_id="100")
    client.publish_notification(email="creator@x.com", history_id="101")
    calls = []
    n = pull_and_dispatch(
        PubSubSubscriber(client, "s"), lambda e, h: calls.append((e, h))
    )
    assert n == 2
    assert calls == [("creator@x.com", "100"), ("creator@x.com", "101")]


def _client():
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    return TestClient(create_app())


def test_debug_pull_endpoint_processes(monkeypatch):
    monkeypatch.setattr(
        debug_routes, "get_settings",
        lambda: type("S", (), {"mailbox_provider": "gmail", "gmail_pubsub_subscription": "s"})(),
    )
    client = FakePubSubClient()
    client.publish_notification(email="creator@x.com", history_id="55")
    monkeypatch.setattr(
        composition, "build_pubsub_subscriber", lambda: PubSubSubscriber(client, "s")
    )
    seen = []
    monkeypatch.setattr(composition, "dispatch_gmail_reconcile", lambda e, h: seen.append((e, h)))

    resp = _client().post("/debug/gmail/pull")
    assert resp.status_code == 200
    assert resp.json() == {"pulled": 1}
    assert seen == [("creator@x.com", "55")]


def test_debug_pull_guarded_without_subscription(monkeypatch):
    monkeypatch.setattr(
        debug_routes, "get_settings",
        lambda: type("S", (), {"mailbox_provider": "gmail", "gmail_pubsub_subscription": ""})(),
    )
    assert _client().post("/debug/gmail/pull").status_code == 400
