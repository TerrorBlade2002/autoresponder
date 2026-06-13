"""SchedulerConnector port. The DB-backed scheduler (scheduled_jobs table) is
the source of truth; this interface abstracts "schedule a job at run_at" so the
mechanism (DB sweeper now; Cloud Tasks/Temporal later) is swappable.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime


class SchedulerConnector(ABC):
    @abstractmethod
    def schedule(self, *, lead_id: str, job_type: str, run_at: datetime) -> str:
        """Idempotently schedule a job; returns the job id."""

    @abstractmethod
    def cancel(self, *, lead_id: str, job_type: str) -> None: ...
