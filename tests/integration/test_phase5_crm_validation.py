"""Phase 5: CRM sync (mock), validation event, and retention — all config-driven."""
from __future__ import annotations

import dataclasses

from db.repositories import events as events_repo


def test_crm_sync_on_details_complete(scenario):
    scenario.inject(
        thread_id="crm1",
        body="My WhatsApp is 9876543210 and my address is 12 MG Road, Bengaluru 560001.",
    )
    lead = scenario.lead("crm1")
    assert lead.status == "details_complete"
    assert lead.crm_sync_status == "synced"
    assert lead.crm_lead_id is not None
    assert len(scenario.o.crm.upserts) == 1
    assert "CRM_SYNC_ATTEMPTED" in scenario.timeline("crm1")


def test_no_crm_sync_for_non_qualifying_status(scenario):
    scenario.inject(thread_id="crm2", body="Not interested, please remove me.")
    lead = scenario.lead("crm2")
    assert lead.status == "not_interested"
    assert lead.crm_sync_status == "not_required"  # unchanged
    assert scenario.o.crm.upserts == []


def test_contact_extracted_event_records_validation_status(scenario):
    scenario.inject(thread_id="val", body="Sure, my whatsapp is +91 98765 43210")
    with scenario.sm() as s:
        evs = events_repo.timeline(s, scenario.lead("val").id)
    contact_events = [e for e in evs if e.event_type == "CONTACT_EXTRACTED"]
    assert len(contact_events) == 1
    assert contact_events[0].event_metadata["validation_status"] == "not_validated"


def test_retention_sets_delete_at_when_enabled(
    db_sessionmaker, policy_config, classification_config
):
    from harness.fake_mailbox import FakeMailboxConnector
    from harness.scenario_runner import ScenarioRunner
    from orchestration.build import build_orchestrator
    from shared.config import get_settings
    from shared.time import FrozenClock

    cfg = dataclasses.replace(
        policy_config, retention={"enabled": True, "delete_after_days": 30}
    )
    orch = build_orchestrator(
        sessionmaker=db_sessionmaker, settings=get_settings(),
        policy_config=cfg, classification_config=classification_config,
        mailbox=FakeMailboxConnector(), clock=FrozenClock(),
    )
    sc = ScenarioRunner(orch)
    sc.inject(thread_id="ret", body="Not interested, remove me.")
    assert sc.lead("ret").retention_delete_at is not None
