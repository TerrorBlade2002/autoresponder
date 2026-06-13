"""ScenarioRunner — drives whole conversations end-to-end on fakes: inject a
reply, fast-forward the clock, run due jobs, and inspect lead state / Gmail
actions / events. The backbone of the e2e tests and the /debug surface.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from db.models import Lead, Mailbox
from db.repositories import events as events_repo
from db.repositories import leads as leads_repo
from orchestration.service import Orchestrator
from shared.time import FrozenClock


class ScenarioRunner:
    def __init__(self, orchestrator: Orchestrator, *, mailbox_email: str = "brand@gmail.com"):
        self.o = orchestrator
        self.sm = orchestrator.sm
        with self.sm() as s:
            mb = Mailbox(provider="gmail", email_address=mailbox_email)
            s.add(mb)
            s.commit()
            self.mailbox_id: uuid.UUID = mb.id

    # --- drive ---
    def inject(
        self,
        *,
        thread_id: str,
        body: str,
        message_id: str | None = None,
        sender_email: str = "creator@example.com",
        received_at: datetime | None = None,
    ):
        return self.o.ingest_and_process(
            mailbox_id=self.mailbox_id,
            provider_message_id=message_id or f"msg_{uuid.uuid4().hex[:10]}",
            provider_thread_id=thread_id,
            raw_body=body,
            sender_email=sender_email,
            received_at=received_at,
        )

    def advance(self, *, hours: int = 0, days: int = 0) -> None:
        clock = self.o.clock
        assert isinstance(clock, FrozenClock), "advance() requires a FrozenClock"
        clock.advance(hours=hours, days=days)

    def run_due(self):
        return self.o.run_due_jobs()

    # --- inspect ---
    def lead(self, thread_id: str) -> Lead:
        with self.sm() as s:
            return (
                s.query(Lead)
                .filter(Lead.mailbox_id == self.mailbox_id, Lead.provider_thread_id == thread_id)
                .one()
            )

    def status(self, thread_id: str) -> str:
        return self.lead(thread_id).status

    def timeline(self, thread_id: str) -> list[str]:
        lead = self.lead(thread_id)
        with self.sm() as s:
            return [e.event_type for e in events_repo.timeline(s, lead.id)]

    def is_unread(self, thread_id: str) -> bool:
        return self.o.mailbox.unread[thread_id]

    def labels(self, thread_id: str) -> set[str]:
        return set(self.o.mailbox.labels[thread_id])

    @property
    def sent_count(self) -> int:
        return len(self.o.mailbox.sent)

    def to_state(self, thread_id: str):
        return leads_repo.to_state(self.lead(thread_id))
