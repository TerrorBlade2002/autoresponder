"""The /debug/gmail/* live-testing helpers: guarded off unless MAILBOX_PROVIDER=
gmail, and delegating to the Gmail ingestion service when on.
"""
from __future__ import annotations

import apps.api.composition as composition
import apps.api.routes.debug as debug_routes


def _client():
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    return TestClient(create_app())


def _gmail_settings():
    return type("S", (), {"mailbox_provider": "gmail", "gmail_user_email": "x@y.com"})()


def test_gmail_poll_guarded_off_in_fake_mode(monkeypatch):
    # Force fake mode (don't depend on the ambient .env) -> the endpoint refuses.
    monkeypatch.setattr(
        debug_routes, "get_settings", lambda: type("S", (), {"mailbox_provider": "fake"})()
    )
    resp = _client().post("/debug/gmail/poll")
    assert resp.status_code == 400


def test_gmail_poll_processes_when_gmail(monkeypatch):
    monkeypatch.setattr(debug_routes, "get_settings", _gmail_settings)

    class FakeIngestion:
        def poll(self, *, email_address):
            assert email_address == "x@y.com"
            return 3

    monkeypatch.setattr(composition, "build_gmail_ingestion", lambda: FakeIngestion())
    resp = _client().post("/debug/gmail/poll")
    assert resp.status_code == 200
    assert resp.json() == {"processed": 3}


def test_gmail_reconcile_delegates(monkeypatch):
    monkeypatch.setattr(debug_routes, "get_settings", _gmail_settings)
    calls = []

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            calls.append((email_address, history_id))
            return 1

    monkeypatch.setattr(composition, "build_gmail_ingestion", lambda: FakeIngestion())
    resp = _client().post("/debug/gmail/reconcile", json={"history_id": "42"})
    assert resp.status_code == 200
    assert resp.json() == {"processed": 1}
    assert calls == [("x@y.com", "42")]
