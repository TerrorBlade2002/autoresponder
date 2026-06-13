"""The Celery delivery layer: the plain job functions (broker-free), the Celery
app build, and the webhook's opt-in celery dispatch. Confirms Celery is wired and
swappable WITHOUT changing the default sync behavior.
"""
from __future__ import annotations

import base64
import json

import pytest

import apps.api.composition as composition
import apps.api.routes.webhooks as webhooks


def test_run_sweep_drives_the_orchestrator(scenario, monkeypatch):
    from apps.worker import jobs

    monkeypatch.setattr(composition, "get_orchestrator", lambda: scenario.o)
    scenario.inject(thread_id="w1", body="Interested, please share details")
    scenario.advance(days=1)

    out = jobs.run_sweep()
    assert out["jobs"] == 1
    assert scenario.status("w1") == "followup_sent"


def test_run_reconcile_delegates_to_ingestion(monkeypatch):
    from apps.worker import jobs

    calls = []

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            calls.append((email_address, history_id))
            return 1

    monkeypatch.setattr(composition, "build_gmail_ingestion", lambda: FakeIngestion())
    assert jobs.run_reconcile("creator@x.com", "5") == 1
    assert calls == [("creator@x.com", "5")]


def test_celery_app_builds_with_beat_schedule():
    pytest.importorskip("celery")
    from apps.worker.celery_app import celery_app, reconcile_task, sweep_task

    assert sweep_task.name == "spine.sweep"
    assert reconcile_task.name == "gmail.reconcile"
    schedule = celery_app.conf.beat_schedule
    assert "spine-sweep" in schedule
    assert schedule["spine-sweep"]["task"] == "spine.sweep"


def test_webhook_sync_mode_processes_inline(monkeypatch):
    """Default mode unchanged: the webhook calls reconcile inline (no enqueue)."""
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    inline, enqueued = [], []
    monkeypatch.setattr(
        webhooks, "_enqueue_reconcile", lambda e, h: enqueued.append((e, h))
    )

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            inline.append((email_address, history_id))

    app = create_app()
    app.dependency_overrides[webhooks.gmail_ingestion_provider] = lambda: FakeIngestion()
    client = TestClient(app)

    data = base64.b64encode(
        json.dumps({"emailAddress": "x@y.com", "historyId": 7}).encode()
    ).decode()
    resp = client.post("/webhooks/gmail", json={"message": {"data": data}})

    assert resp.status_code == 204
    assert inline == [("x@y.com", "7")]
    assert enqueued == []


def test_webhook_celery_mode_enqueues_instead_of_inline(monkeypatch):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    inline, enqueued = [], []
    monkeypatch.setattr(webhooks, "_enqueue_reconcile", lambda e, h: enqueued.append((e, h)))
    monkeypatch.setattr(
        webhooks, "get_settings", lambda: type("S", (), {"processing_mode": "celery"})()
    )

    class FakeIngestion:
        def reconcile(self, *, email_address, history_id):
            inline.append((email_address, history_id))

    app = create_app()
    app.dependency_overrides[webhooks.gmail_ingestion_provider] = lambda: FakeIngestion()
    client = TestClient(app)

    data = base64.b64encode(
        json.dumps({"emailAddress": "x@y.com", "historyId": 7}).encode()
    ).decode()
    resp = client.post("/webhooks/gmail", json={"message": {"data": data}})

    assert resp.status_code == 204
    assert enqueued == [("x@y.com", "7")]
    assert inline == []  # inline reconcile skipped in celery mode
