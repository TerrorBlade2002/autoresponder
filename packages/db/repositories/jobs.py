"""Scheduled-jobs repository — the scheduler's source of truth.

claim_due() uses SELECT ... FOR UPDATE SKIP LOCKED so multiple sweepers can run
concurrently without double-dispatching. schedule() is idempotent per
(lead_id, job_type) while pending.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from core.domain.enums import JobStatus
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from db.models import ScheduledJob


def schedule(
    session: Session,
    *,
    lead_id: uuid.UUID,
    job_type: str,
    run_at: datetime,
) -> ScheduledJob | None:
    existing = session.execute(
        select(ScheduledJob).where(
            ScheduledJob.lead_id == lead_id,
            ScheduledJob.job_type == job_type,
            ScheduledJob.status == JobStatus.PENDING.value,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None
    job = ScheduledJob(
        lead_id=lead_id,
        job_type=job_type,
        run_at=run_at,
        status=JobStatus.PENDING.value,
    )
    session.add(job)
    session.flush()
    return job


def claim_due(
    session: Session,
    *,
    now: datetime,
    limit: int = 50,
    lease_seconds: int | None = None,
) -> list[ScheduledJob]:
    """Atomically claim due pending jobs (mark RUNNING) under SKIP LOCKED.

    Reaper: with `lease_seconds`, RUNNING jobs whose lease expired (claimed by a
    process that died between claim and completion) are reclaimed too — otherwise
    a crash would orphan the job and silently drop the follow-up.
    """
    due_pending = and_(
        ScheduledJob.status == JobStatus.PENDING.value, ScheduledJob.run_at <= now
    )
    criteria = due_pending
    if lease_seconds is not None:
        lease_cutoff = now - timedelta(seconds=lease_seconds)
        stale_running = and_(
            ScheduledJob.status == JobStatus.RUNNING.value,
            ScheduledJob.locked_at <= lease_cutoff,
        )
        criteria = or_(due_pending, stale_running)
    rows = list(
        session.execute(
            select(ScheduledJob)
            .where(criteria)
            .order_by(ScheduledJob.run_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    for job in rows:
        job.status = JobStatus.RUNNING.value
        job.locked_at = now
        job.attempts = (job.attempts or 0) + 1
    session.flush()
    return rows


def complete(session: Session, job: ScheduledJob) -> None:
    job.status = JobStatus.COMPLETED.value


def reschedule_or_fail(
    session: Session,
    job: ScheduledJob,
    *,
    error: str,
    retry_at: datetime | None,
    max_attempts: int,
) -> bool:
    """On failure: retry (back to pending with a future run_at) until max_attempts,
    then mark FAILED. Returns True if it was dead-lettered (failed)."""
    job.last_error = error
    if job.attempts >= max_attempts or retry_at is None:
        job.status = JobStatus.FAILED.value
        return True
    job.status = JobStatus.PENDING.value
    job.run_at = retry_at
    job.locked_at = None
    return False
