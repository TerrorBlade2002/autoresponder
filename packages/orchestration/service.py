"""Orchestrator — the application service that wires the reliability spine.

Per inbound reply (one transaction, under a per-lead advisory lock):
  inbox-dedup -> get/create lead -> store msg -> perceive -> classify (persisted)
  -> decide() -> apply state transition + OUTBOX row + scheduled job + events.
A separate side-effects step performs the real mailbox send (outbox relay) and
applies read/unread + labels. Timer jobs (followup_check/closure_check) are
driven by the DB-backed scheduler sweeper with retry/backoff + dead-letter.

Correctness never depends on the broker: Postgres holds the outbox, the
scheduler, and the locks.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from core.config_objects import PolicyConfig
from core.domain.enums import (
    TERMINAL_STATUSES,
    EventType,
    JobType,
    LeadStatus,
    MailAction,
    OutboundStatus,
    PolicyDecision,
    Stage,
)
from core.domain.models import InboundEvent, Perceived, TimerEvent
from core.ports.mailbox import MailboxConnector
from core.services.perception_service import PerceptionService
from core.services.policy_engine import decide, mail_action_for_status
from core.services.template_service import TemplateService
from db.models import Classification as ClassificationRow
from db.models import OutboundMessage, ScheduledJob
from db.repositories import events, jobs, leads, messages, outbox
from db.repositories.locks import advisory_xact_lock
from shared.logging import get_logger
from shared.time import Clock, SystemClock
from sqlalchemy.exc import IntegrityError

log = get_logger("orchestrator")

_SEND_DECISIONS = {PolicyDecision.SEND_INITIAL_REPLY.value, PolicyDecision.SEND_FOLLOWUP.value}

# status -> which configured label to apply
_LABEL_KEY: dict[LeadStatus, str] = {
    LeadStatus.AWAITING_DETAILS: "initial_sent",
    LeadStatus.FOLLOWUP_SENT: "followup_sent",
    LeadStatus.DETAILS_COMPLETE: "qualified",
    LeadStatus.PARTIAL_DETAILS: "needs_human",
    LeadStatus.NEEDS_HUMAN: "needs_human",
    LeadStatus.CLOSED_NO_RESPONSE: "no_response",
    LeadStatus.NOT_INTERESTED: "not_interested",
    LeadStatus.FAILED: "error",
}
# job_type -> the lead status it is only valid to act on (guards against races)
_JOB_EXPECTED_STATUS = {
    JobType.FOLLOWUP_CHECK.value: LeadStatus.AWAITING_DETAILS,
    JobType.CLOSURE_CHECK.value: LeadStatus.FOLLOWUP_SENT,
}


@dataclass
class ProcessResult:
    lead_id: uuid.UUID | None
    status: str | None
    decision: str | None
    duplicate: bool = False


@dataclass
class JobResult:
    job_id: uuid.UUID
    lead_id: uuid.UUID
    outcome: str
    error: str | None = None


class Orchestrator:
    def __init__(
        self,
        *,
        sessionmaker,
        mailbox: MailboxConnector,
        perception: PerceptionService,
        templates: TemplateService,
        policy_config: PolicyConfig,
        clock: Clock | None = None,
        crm=None,
        validator=None,
    ) -> None:
        self.sm = sessionmaker
        self.mailbox = mailbox
        self.perception = perception
        self.templates = templates
        self.policy_config = policy_config
        self.clock = clock or SystemClock()
        self.crm = crm
        self.validator = validator

    # ------------------------------------------------------------------ ingest
    def ingest_and_process(
        self,
        *,
        mailbox_id: uuid.UUID,
        provider_message_id: str,
        provider_thread_id: str,
        raw_body: str,
        sender_email: str | None = None,
        sender_name: str | None = None,
        subject: str | None = None,
        received_at: datetime | None = None,
    ) -> ProcessResult:
        now = self.clock.now()
        received_at = received_at or now
        with self.sm() as s:
            if messages.exists(s, mailbox_id, provider_message_id):
                return ProcessResult(lead_id=None, status=None, decision=None, duplicate=True)

            lead = leads.get_or_create(
                s,
                mailbox_id=mailbox_id,
                provider_thread_id=provider_thread_id,
                creator_email=sender_email,
                creator_name=sender_name,
            )
            advisory_xact_lock(s, lead.id)  # serialize against the sweeper

            try:
                # Savepoint guard: a concurrent delivery of the SAME message can
                # slip past the exists() check; the unique index then fires here
                # and we treat it as the duplicate it is instead of erroring.
                with s.begin_nested():
                    msg = messages.insert_inbound(
                        s,
                        mailbox_id=mailbox_id,
                        provider_message_id=provider_message_id,
                        provider_thread_id=provider_thread_id,
                        sender_email=sender_email,
                        sender_name=sender_name,
                        subject=subject,
                        raw_body=raw_body,
                        cleaned_body=None,
                        received_at=received_at,
                    )
            except IntegrityError:
                return ProcessResult(lead_id=None, status=None, decision=None, duplicate=True)
            lead.last_inbound_message_at = received_at
            events.append(
                s, lead_id=lead.id, event_type=EventType.INBOUND_REPLY_RECEIVED.value,
                message_id=msg.id,
            )

            perceived = self.perception.perceive(raw_body)
            msg.cleaned_body = perceived.parsed_reply
            self._persist_classification(s, lead.id, msg.id, perceived)

            decision = decide(
                leads.to_state(lead),
                InboundEvent(
                    classification=perceived.classification,
                    contact=perceived.contact,
                    received_at=received_at,
                    is_reply_to_followup=lead.automated_message_count >= 1,
                ),
                self.policy_config,
            )
            self._apply_decision(s, lead, decision, perceived, now)
            lead_id, final_status = lead.id, lead.status
            s.commit()

        self._operate_side_effects(lead_id)
        self._sync_crm(lead_id)
        return ProcessResult(
            lead_id=lead_id, status=final_status, decision=decision.decision, duplicate=False
        )

    # ----------------------------------------------------------- scheduler/jobs
    def run_due_jobs(self, *, limit: int = 50) -> list[JobResult]:
        now = self.clock.now()
        # Reaper lease: a job claimed (RUNNING) by a process that died is
        # reclaimed once its lease expires, so no follow-up is silently lost.
        lease = int(self.policy_config.reliability.get("job_lease_seconds", 600))
        with self.sm() as s:
            due = jobs.claim_due(s, now=now, limit=limit, lease_seconds=lease)
            claimed = [(j.id, j.lead_id, j.job_type) for j in due]
            s.commit()
        return [self._run_one_job(jid, lid, jtype, now) for jid, lid, jtype in claimed]

    def _run_one_job(
        self, job_id: uuid.UUID, lead_id: uuid.UUID, job_type: str, now: datetime
    ) -> JobResult:
        try:
            with self.sm() as s:
                lead = leads.get_locked(s, lead_id)
                job = s.get(ScheduledJob, job_id)
                expected = _JOB_EXPECTED_STATUS.get(job_type)
                # Race guard: a creator reply may have already moved the lead on.
                if expected is not None and lead.status != expected.value:
                    jobs.complete(s, job)
                    s.commit()
                    return JobResult(job_id, lead_id, "stale_noop")

                creator_replied = bool(
                    lead.last_inbound_message_at
                    and lead.last_outbound_message_at
                    and lead.last_inbound_message_at > lead.last_outbound_message_at
                )
                decision = decide(
                    leads.to_state(lead),
                    TimerEvent(
                        job_type=job_type,
                        fired_at=now,
                        creator_replied_since_last_bot=creator_replied,
                    ),
                    self.policy_config,
                )
                self._apply_decision(s, lead, decision, None, now)
                jobs.complete(s, job)
                s.commit()
            self._operate_side_effects(lead_id)
            self._sync_crm(lead_id)
            return JobResult(job_id, lead_id, decision.decision)
        except Exception as exc:  # noqa: BLE001
            log.error("job_failed", job_id=str(job_id), error=str(exc))
            self._handle_job_failure(job_id, str(exc), now)
            return JobResult(job_id, lead_id, "error", error=str(exc))

    def _handle_job_failure(self, job_id: uuid.UUID, error: str, now: datetime) -> None:
        rel = self.policy_config.reliability
        max_attempts = int(rel.get("max_job_attempts", 5))
        base = int(rel.get("retry_backoff_base_seconds", 5))
        cap = int(rel.get("retry_backoff_max_seconds", 300))
        with self.sm() as s:
            job = s.get(ScheduledJob, job_id)
            backoff = min(base * (2 ** max(0, job.attempts - 1)), cap)
            retry_at = now + timedelta(seconds=backoff) if job.attempts < max_attempts else None
            dead = jobs.reschedule_or_fail(
                s, job, error=error, retry_at=retry_at, max_attempts=max_attempts
            )
            if dead:
                self._dead_letter_lead(s, job.lead_id, reason="job_dead_letter", error=error)
            s.commit()

    # ---------------------------------------------------------- side effects
    def _operate_side_effects(self, lead_id: uuid.UUID) -> bool:
        """Relay pending outbox sends, then apply read/unread + labels. A send
        failure is caught (the outbox row stays PENDING, attempt counted) and does
        NOT raise — the relay sweep retries it later; UNIQUE(lead_id, stage) plus
        the pending-status guard mean a stage can never be sent twice. Returns True
        if all pending sends went out.

        Each send is recorded in its OWN transaction, committed immediately after
        the Gmail call succeeds: a later failure (e.g. a label API error) must
        never roll back a recorded send — that would leave the row PENDING after a
        REAL email went out, and the relay would send a duplicate. Read/unread +
        labels run in a separate best-effort transaction afterwards, and only once
        every send succeeded (a failed Stage-1 must not look 'read')."""
        with self.sm() as s:
            lead = leads.get_locked(s, lead_id)
            pending_ids = [ob.id for ob in outbox.pending_for_lead(s, lead_id)]
            s.commit()

        all_sent = all(self._relay_one_send(lead_id, ob_id) for ob_id in pending_ids)

        if all_sent:
            try:
                with self.sm() as s:
                    lead = leads.get_locked(s, lead_id)
                    self._apply_mailbox_state(
                        s, lead, str(lead.mailbox_id), lead.provider_thread_id
                    )
                    s.commit()
            except Exception as exc:  # noqa: BLE001 - best-effort decoration
                # Sends are already safely recorded; a read/unread/label failure
                # must not bubble up and trigger a redelivery-driven reprocess.
                log.error("mailbox_state_failed", lead_id=str(lead_id), error=str(exc))
        return all_sent

    def _relay_one_send(self, lead_id: uuid.UUID, ob_id: uuid.UUID) -> bool:
        """Send one outbox row and record the outcome in a single small
        transaction (under the per-lead advisory lock, so a concurrent relay
        re-reads the row as SENT and skips)."""
        now = self.clock.now()
        with self.sm() as s:
            lead = leads.get_locked(s, lead_id)
            ob = s.get(OutboundMessage, ob_id)
            if ob is None or ob.send_status != OutboundStatus.PENDING.value:
                return True  # another relay already handled it
            thread = lead.provider_thread_id
            try:
                res = self.mailbox.send_reply(str(lead.mailbox_id), thread, ob.body)
            except Exception as exc:  # noqa: BLE001 - transient mailbox error
                outbox.record_failed_attempt(s, ob, error=str(exc))
                log.error("send_failed", lead_id=str(lead_id), stage=ob.stage, error=str(exc))
                s.commit()
                return False
            outbox.mark_sent(s, ob, provider_message_id=res.provider_message_id, when=now)
            messages.insert_outbound(
                s, mailbox_id=lead.mailbox_id,
                provider_message_id=res.provider_message_id,
                provider_thread_id=thread, body=ob.body, sent_at=now,
            )
            lead.last_outbound_message_at = now
            sent_event = (
                EventType.INITIAL_REPLY_SENT.value
                if ob.stage == Stage.INITIAL.value
                else EventType.FOLLOWUP_SENT.value
            )
            events.append(
                s, lead_id=lead_id, event_type=sent_event, metadata={"stage": ob.stage}
            )
            s.commit()
        return True

    def relay_pending_outbox(self, *, limit: int = 50) -> list[tuple[uuid.UUID, bool]]:
        """Beat-driven relay: retry pending sends, dead-letter the exhausted ones.
        Idempotent and safe to call every tick (no pending rows -> a no-op)."""
        rel = self.policy_config.reliability
        max_attempts = int(rel.get("max_send_attempts", rel.get("max_job_attempts", 5)))
        with self.sm() as s:
            lead_ids = outbox.lead_ids_with_pending(s, max_attempts=max_attempts, limit=limit)
        results = [(lid, self._operate_side_effects(lid)) for lid in lead_ids]

        with self.sm() as s:
            dead: set[uuid.UUID] = set()
            for ob in outbox.exhausted(s, max_attempts=max_attempts):
                ob.send_status = OutboundStatus.FAILED.value
                dead.add(ob.lead_id)
            for lid in dead:
                self._dead_letter_lead(
                    s, lid, reason="outbox_send_exhausted", error="max send attempts reached"
                )
            s.commit()
        return results

    def _dead_letter_lead(self, s, lead_id: uuid.UUID, *, reason: str, error: str) -> None:
        """Move a lead to the FAILED (dead-letter) state for human attention.
        Shared by job-failure and outbox-exhaustion paths."""
        lead = leads.get_locked(s, lead_id)
        if lead.status == LeadStatus.FAILED.value:
            return
        old = lead.status
        lead.status = LeadStatus.FAILED.value
        lead.requires_human_review = True
        events.append(
            s, lead_id=lead.id, event_type=EventType.ERROR.value,
            old_status=old, new_status=LeadStatus.FAILED.value,
            reason=reason, metadata={"error": error},
        )

    def _apply_mailbox_state(self, s, lead, mkey: str, thread: str) -> None:
        status = LeadStatus(lead.status)
        action = mail_action_for_status(status)
        # Decision 8: the API read does NOT clear UNREAD, so MARK_READ and
        # LEAVE_READ both explicitly ensure the thread ends up read.
        if action in (MailAction.MARK_READ, MailAction.LEAVE_READ):
            self.mailbox.mark_read(mkey, thread)
            events.append(s, lead_id=lead.id, event_type=EventType.THREAD_MARKED_READ.value)
        elif action is MailAction.MARK_UNREAD:
            # Config knob: providers where reading via API leaves UNREAD intact
            # need the explicit re-mark (true for Gmail; see decision 8).
            if self.policy_config.rules.explicit_unread_on_handoff:
                self.mailbox.mark_unread(mkey, thread)
                events.append(
                    s, lead_id=lead.id, event_type=EventType.THREAD_MARKED_UNREAD.value
                )

        label = self.policy_config.labels.get(_LABEL_KEY.get(status, ""))
        if label:
            self.mailbox.apply_label(mkey, thread, label)
            events.append(
                s, lead_id=lead.id, event_type=EventType.LABEL_APPLIED.value,
                metadata={"label": label},
            )

    # --------------------------------------------------------------- internals
    def _apply_decision(self, s, lead, decision, perceived: Perceived | None, now) -> None:
        old = lead.status
        if perceived is not None:
            c = perceived.contact
            if c.whatsapp_present:
                lead.whatsapp_present = True
                lead.whatsapp_raw = c.phone_raw
                lead.whatsapp_normalized = c.phone_normalized
            if c.address_present:
                lead.address_present = True
                lead.address_raw = c.address_raw
            if c.whatsapp_present or c.address_present:
                self._record_contact_extracted(s, lead.id, c)

        if decision.decision == PolicyDecision.NO_OP.value:
            return  # nothing changed: no transition, no stop event, flags untouched

        lead.status = decision.new_status.value
        lead.stop_reason = decision.stop_reason
        # Sticky: once a human was flagged (e.g. to answer an offer question), a
        # later automated transition (the +1d follow-up) must not clear the flag.
        lead.requires_human_review = (
            bool(lead.requires_human_review) or decision.requires_human_review
        )
        self._apply_retention(lead, decision.new_status, now)
        meta = decision.metadata or {}

        if decision.decision in _SEND_DECISIONS:
            stage = meta["stage"]
            tmpl = self.templates.render(stage)
            row = outbox.enqueue(
                s, lead_id=lead.id, mailbox_id=lead.mailbox_id,
                provider_thread_id=lead.provider_thread_id, stage=stage,
                template_key=tmpl.key, template_version=tmpl.version, body=tmpl.body,
            )
            if row is not None:
                lead.automated_message_count += 1
                if stage == Stage.FOLLOWUP_1.value:
                    lead.followup_count += 1
            self._schedule_next(s, lead, meta.get("schedule"), now, old)
        else:
            events.append(
                s, lead_id=lead.id, event_type=EventType.AUTOMATION_STOPPED.value,
                old_status=old, new_status=lead.status, reason=decision.stop_reason,
            )

    def _schedule_next(self, s, lead, schedule: str | None, now, old_status: str) -> None:
        if not schedule:
            return
        cadence = self.policy_config.cadence
        delay = (
            cadence.followup_delay()
            if schedule == JobType.FOLLOWUP_CHECK.value
            else cadence.closure_delay()
        )
        run_at = now + delay
        jobs.schedule(s, lead_id=lead.id, job_type=schedule, run_at=run_at)
        if schedule == JobType.FOLLOWUP_CHECK.value:
            lead.next_followup_at = run_at
        events.append(
            s, lead_id=lead.id, event_type=EventType.FOLLOWUP_SCHEDULED.value,
            old_status=old_status, new_status=lead.status,
            metadata={"job": schedule, "run_at": run_at.isoformat()},
        )

    def _record_contact_extracted(self, s, lead_id, contact) -> None:
        """Run the (no-op) validator and log the extraction + validation_status."""
        validation_status = "not_validated"
        if self.validator is not None:
            if contact.whatsapp_present and contact.phone_raw:
                validation_status = self.validator.validate_phone(contact.phone_raw).status
            elif contact.address_present and contact.address_raw:
                validation_status = self.validator.validate_address(contact.address_raw).status
        events.append(
            s, lead_id=lead_id, event_type=EventType.CONTACT_EXTRACTED.value,
            metadata={
                "whatsapp_present": contact.whatsapp_present,
                "address_present": contact.address_present,
                "validation_status": validation_status,
            },
        )

    def _apply_retention(self, lead, status: LeadStatus, now) -> None:
        retention = self.policy_config.retention
        if (
            retention.get("enabled")
            and status in TERMINAL_STATUSES
            and lead.retention_delete_at is None
        ):
            days = int(retention.get("delete_after_days", 365))
            lead.retention_delete_at = now + timedelta(days=days)

    def _sync_crm(self, lead_id) -> None:
        """Push qualified/partial leads to the CRM (mock now). Idempotent: only
        syncs configured statuses once. Records CRM_SYNC_ATTEMPTED/FAILED."""
        crm_cfg = self.policy_config.crm
        if self.crm is None or not crm_cfg.get("sync_enabled"):
            return
        sync_statuses = set(crm_cfg.get("sync_statuses", []))
        now = self.clock.now()
        with self.sm() as s:
            lead = leads.get_locked(s, lead_id)
            if lead.status not in sync_statuses or lead.crm_sync_status == "synced":
                return
            events.append(
                s, lead_id=lead.id, event_type=EventType.CRM_SYNC_ATTEMPTED.value,
                metadata={"status": lead.status},
            )
            payload = {
                "creator_email": lead.creator_email,
                "creator_name": lead.creator_name,
                "whatsapp": lead.whatsapp_normalized or lead.whatsapp_raw,
                "address": lead.address_raw,
                "lead_status": lead.status,
                "stop_reason": lead.stop_reason,
                "source_thread_id": lead.provider_thread_id,
            }
            try:
                result = self.crm.upsert_lead(payload)
                if result.ok:
                    lead.crm_sync_status = "synced"
                    lead.crm_lead_id = result.crm_lead_id
                    lead.crm_synced_at = now
                else:
                    lead.crm_sync_status = "failed"
                    events.append(
                        s, lead_id=lead.id, event_type=EventType.CRM_SYNC_FAILED.value,
                        metadata={"error": result.error},
                    )
            except Exception as exc:  # noqa: BLE001
                lead.crm_sync_status = "failed"
                events.append(
                    s, lead_id=lead.id, event_type=EventType.CRM_SYNC_FAILED.value,
                    metadata={"error": str(exc)},
                )
            s.commit()

    @staticmethod
    def _persist_classification(s, lead_id, message_id, perceived: Perceived) -> None:
        clf, contact = perceived.classification, perceived.contact
        s.add(
            ClassificationRow(
                message_id=message_id,
                lead_id=lead_id,
                intent=clf.intent.value,
                confidence=clf.confidence,
                model_provider=clf.model_provider,
                model_name=clf.model_name,
                prompt_version=clf.prompt_version,
                whatsapp_present=contact.whatsapp_present,
                address_present=contact.address_present,
                extracted_json={
                    "raw": clf.raw_output,
                    "contact": {
                        "phone_raw": contact.phone_raw,
                        "address_raw": contact.address_raw,
                    },
                },
            )
        )
        events.append(
            s, lead_id=lead_id, event_type=EventType.INTENT_CLASSIFIED.value,
            message_id=message_id,
            metadata={"intent": clf.intent.value, "confidence": clf.confidence},
        )
