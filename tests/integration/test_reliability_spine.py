"""Phases 0-3 together under the conditions the spine exists for: outbox
idempotency under reprocessing, inbox dedup, and the DB scheduler + per-lead lock
under REAL concurrency (two sweepers racing one due job). Exercises config ->
perception -> policy -> orchestration -> Postgres all at once.
"""
from __future__ import annotations

import threading

from core.domain.enums import LeadStatus


def test_outbox_idempotent_under_relay_retry_and_dedup(scenario):
    r = scenario.inject(thread_id="ID", body="Interested, share details", message_id="idm")
    assert r.status == LeadStatus.AWAITING_DETAILS.value
    assert scenario.sent_count == 1

    # Relay retried (e.g. worker crash/restart) -> stage already sent, no double.
    scenario.o._operate_side_effects(r.lead_id)
    assert scenario.sent_count == 1

    # Same provider message id reprocessed -> inbox dedup makes it a no-op.
    dup = scenario.inject(thread_id="ID", body="Interested, share details", message_id="idm")
    assert dup.duplicate is True
    assert scenario.sent_count == 1


def test_concurrent_sweepers_fire_followup_exactly_once(scenario):
    """Two sweepers race the same due followup job; FOR UPDATE SKIP LOCKED + the
    per-lead advisory lock must let it fire exactly once (no double follow-up)."""
    scenario.inject(thread_id="CC", body="Interested, share details")
    scenario.advance(days=1)

    results: dict[int, list] = {}
    barrier = threading.Barrier(2)

    def run(idx: int) -> None:
        barrier.wait()  # maximize overlap
        results[idx] = scenario.o.run_due_jobs()

    threads = [threading.Thread(target=run, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    outcomes = [j.outcome for r in results.values() for j in r]
    assert outcomes.count("SEND_FOLLOWUP") == 1
    assert scenario.status("CC") == LeadStatus.FOLLOWUP_SENT.value
    assert scenario.sent_count == 2  # stage-1 + exactly one stage-2


def test_full_conversation_audit_trail_is_complete(scenario):
    """A complete A-flow leaves a coherent, ordered audit trail in lead_events."""
    scenario.inject(thread_id="AUD", body="Interested, please share details")
    scenario.advance(days=1)
    scenario.run_due()
    scenario.advance(days=1)
    scenario.run_due()

    tl = scenario.timeline("AUD")
    # Stage-1 sent, then scheduled+sent follow-up, then closure.
    assert tl.count("INITIAL_REPLY_SENT") == 1
    assert tl.count("FOLLOWUP_SENT") == 1
    assert tl.count("AUTOMATION_STOPPED") == 1
    assert tl[0] == "INBOUND_REPLY_RECEIVED"
    assert scenario.status("AUD") == LeadStatus.CLOSED_NO_RESPONSE.value
