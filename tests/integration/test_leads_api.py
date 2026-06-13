"""Phase 5 read API: GET /leads, /leads/{id}, ?status=, /analytics/funnel.
Routes the API at the scenario's orchestrator (same Postgres, clean tables).
"""
from __future__ import annotations

import apps.api.composition as composition


def _client(scenario, monkeypatch):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app

    monkeypatch.setattr(composition, "get_orchestrator", lambda: scenario.o)
    return TestClient(create_app())


def test_list_filter_detail_and_funnel(scenario, monkeypatch):
    scenario.inject(thread_id="api-a", body="Interested, please share details")
    scenario.inject(
        thread_id="api-b",
        body="My WhatsApp is 9876543210 and address is 12 MG Road, Bengaluru 560001.",
    )
    client = _client(scenario, monkeypatch)

    # list
    listed = client.get("/leads").json()
    assert listed["count"] >= 2

    # filter by status
    completed = client.get("/leads", params={"status": "details_complete"}).json()
    assert completed["count"] >= 1
    assert all(lead["status"] == "details_complete" for lead in completed["leads"])

    # detail with timeline + classifications
    lead_id = completed["leads"][0]["id"]
    detail = client.get(f"/leads/{lead_id}").json()
    assert detail["id"] == lead_id
    assert detail["whatsapp_present"] is True
    assert len(detail["timeline"]) > 0
    assert len(detail["classifications"]) >= 1

    # funnel
    funnel = client.get("/analytics/funnel").json()
    assert funnel["total"] >= 2
    assert "details_complete" in funnel["by_status"]


def test_lead_not_found_returns_404(scenario, monkeypatch):
    client = _client(scenario, monkeypatch)
    resp = client.get("/leads/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404
