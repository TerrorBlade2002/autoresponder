"""Worker entrypoint notes.

There is no bespoke worker loop: background work is the plain functions in
apps/worker/jobs.py, driven by whichever executor you choose.

- Default (PROCESSING_MODE=sync): the API processes inbound inline and
  apps/scheduler/main.py runs the beat loop. No Celery, no worker process.
- Opt-in (PROCESSING_MODE=celery): run the Celery worker + beat:
      celery -A apps.worker.celery_app worker --loglevel=info
      celery -A apps.worker.celery_app beat   --loglevel=info

This file stays a thin pointer so the two modes are explicit.
"""
from __future__ import annotations


def main() -> None:  # pragma: no cover - informational entrypoint
    raise SystemExit(
        "Run the Celery worker/beat directly:\n"
        "  celery -A apps.worker.celery_app worker --loglevel=info\n"
        "  celery -A apps.worker.celery_app beat   --loglevel=info\n"
        "Or use the sync scheduler loop: python -m apps.scheduler.main"
    )


if __name__ == "__main__":
    main()
