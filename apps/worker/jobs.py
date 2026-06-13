"""Plain job functions — the unit of background work, with NO Celery import so
they're testable without a broker and reusable by any executor (Celery now, Cloud
Tasks/Temporal later). They are thin wrappers over the already-tested Orchestrator;
the executor only decides *where* they run, never *what* they do.
"""
from __future__ import annotations


def run_sweep() -> dict:
    """One reliability-spine tick: fire due scheduled jobs + relay pending outbox.
    Identical work to apps/scheduler/main.tick — shared so sync-loop and Celery
    beat stay behaviourally identical."""
    from apps.api.composition import get_orchestrator

    orch = get_orchestrator()
    jobs_ran = orch.run_due_jobs()
    relayed = orch.relay_pending_outbox()
    return {"jobs": len(jobs_ran), "relayed": len(relayed)}


def run_reconcile(email_address: str, history_id: str) -> int:
    """Process a Gmail push out-of-band (history.list reconcile). Inbox dedup makes
    it safe to run more than once."""
    from apps.api.composition import build_gmail_ingestion

    return build_gmail_ingestion().reconcile(
        email_address=email_address, history_id=str(history_id)
    )
