"""Phases 0-5 together, driven entirely over HTTP (debug + admin API). One test
exercises config echo -> inject reply -> scheduler fast-forward -> follow-up ->
closure -> a qualified lead with CRM sync -> the read API + analytics funnel.
The whole system, end to end, through its own endpoints.
"""
from __future__ import annotations

import apps.api.composition as composition


def _client(scenario, monkeypatch):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    monkeypatch.setattr(composition, "get_orchestrator", lambda: scenario.o)
    return TestClient(create_app())


def test_full_stack_over_http(scenario, monkeypatch):
    client = _client(scenario, monkeypatch)

    # config echo proves the system is config-driven (no hardcode).
    cfg = client.get("/debug/config").json()
    assert cfg["cadence"]["max_followups"] == 1
    assert cfg["cadence"]["max_automated_messages"] == 2

    # 1) Interested reply -> Stage-1 sent, lead awaiting_details.
    injected = client.post(
        "/debug/inject-reply",
        json={"thread_id": "http-a", "body": "Interested, please share details"},
    ).json()
    assert injected["status"] == "awaiting_details"
    lead_id = injected["lead_id"]

    # Visible through the admin API + status filter.
    listed = client.get("/leads", params={"status": "awaiting_details"}).json()
    assert any(lead["id"] == lead_id for lead in listed["leads"])

    # 2) +1 day, sweeper -> Stage-2.
    client.post("/debug/advance-clock", json={"days": 1})
    due = client.post("/debug/run-due-jobs").json()
    assert due["ran"] == 1
    assert client.get(f"/leads/{lead_id}").json()["status"] == "followup_sent"

    # 3) +1 day, closure -> closed_no_response; timeline shows the full lifecycle.
    client.post("/debug/advance-clock", json={"days": 1})
    client.post("/debug/run-due-jobs")
    detail = client.get(f"/leads/{lead_id}").json()
    assert detail["status"] == "closed_no_response"
    types = [e["event_type"] for e in detail["timeline"]]
    assert {"INITIAL_REPLY_SENT", "FOLLOWUP_SENT", "AUTOMATION_STOPPED"} <= set(types)

    # 4) A qualified lead -> details_complete + CRM synced, surfaced via API + funnel.
    client.post(
        "/debug/inject-reply",
        json={
            "thread_id": "http-b",
            "body": "My WhatsApp is 9876543210 and address is 12 MG Road, Bengaluru 560001.",
        },
    )
    qualified = client.get("/leads", params={"status": "details_complete"}).json()["leads"]
    assert qualified
    qdetail = client.get(f"/leads/{qualified[0]['id']}").json()
    assert qdetail["crm_sync_status"] == "synced"
    assert qdetail["crm_lead_id"]

    funnel = client.get("/analytics/funnel").json()
    assert funnel["by_status"].get("closed_no_response", 0) >= 1
    assert funnel["by_status"].get("details_complete", 0) >= 1
