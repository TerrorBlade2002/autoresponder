"""Celery delivery layer — CODED BUT INACTIVE by default.

The system runs synchronously out of the box (PROCESSING_MODE=sync): the webhook
processes inline and apps/scheduler/main.py is the beat loop. To scale out, flip
PROCESSING_MODE=celery and run these processes instead:

    celery -A apps.worker.celery_app worker --loglevel=info
    celery -A apps.worker.celery_app beat   --loglevel=info

Nothing in the default (sync) path imports this module, so Celery stays dormant
until you opt in. The tasks are 1-line wrappers over apps/worker/jobs.py, which
are themselves thin wrappers over the Orchestrator — so the business logic is
identical whichever executor drives it.
"""
from __future__ import annotations

from celery import Celery
from core.config_objects import PolicyConfig
from shared.config import get_settings, load_yaml

from apps.worker import jobs

_settings = get_settings()
_policy = PolicyConfig.from_dict(load_yaml(_settings.policy_config_path))
_sweep_seconds = float(_policy.reliability.get("scheduler_sweep_seconds", 30))

celery_app = Celery("mosaic", broker=_settings.redis_url, backend=None)
celery_app.conf.update(
    timezone="UTC",
    task_acks_late=True,            # don't lose a task if a worker dies mid-run
    worker_prefetch_multiplier=1,   # fair dispatch across workers
    # The 10-concurrent SLA, from policy.yaml (reliability.worker_concurrency).
    worker_concurrency=int(_policy.reliability.get("worker_concurrency", 10)),
    beat_schedule={
        # Replaces the hand-rolled apps/scheduler loop when running under Celery.
        "spine-sweep": {"task": "spine.sweep", "schedule": _sweep_seconds},
    },
)

# Register the plain functions as tasks (logic lives in jobs.py).
sweep_task = celery_app.task(name="spine.sweep")(jobs.run_sweep)
reconcile_task = celery_app.task(name="gmail.reconcile")(jobs.run_reconcile)
