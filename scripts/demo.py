"""Narrated end-to-end demo - runs the whole follow-up engine in-process on the
fakes (FakeMailbox + MockLLM + a frozen clock) against the real Postgres, with no
Gmail, no LLM creds, and no real 1-day wait.

Usage:
    docker compose up -d postgres redis
    alembic upgrade head
    python scripts/demo.py

It walks the four canonical flows and prints lead status, Gmail actions, the
event timeline, and the analytics funnel at each step.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig, PolicyConfig
from db.base import get_sessionmaker
from db.repositories import leads as leads_repo
from harness.fake_mailbox import FakeMailboxConnector
from harness.scenario_runner import ScenarioRunner
from orchestration.build import build_orchestrator
from shared.config import get_settings, load_yaml
from shared.time import FrozenClock


def _banner(title: str) -> None:
    print(f"\n{'=' * 70}\n  {title}\n{'=' * 70}")


def _show(sc: ScenarioRunner, thread_id: str) -> None:
    lead = sc.lead(thread_id)
    print(f"  status            : {lead.status}")
    print(f"  stop_reason       : {lead.stop_reason}")
    print(f"  whatsapp/address  : {lead.whatsapp_present} / {lead.address_present}")
    print(f"  automated msgs    : {lead.automated_message_count} (followups={lead.followup_count})")
    print(f"  requires_human    : {lead.requires_human_review}")
    print(f"  crm_sync_status   : {lead.crm_sync_status}")
    print(f"  gmail unread/labels: {sc.is_unread(thread_id)} / {sorted(sc.labels(thread_id))}")
    print(f"  timeline          : {' -> '.join(sc.timeline(thread_id))}")


def main() -> None:
    settings = get_settings()
    policy = PolicyConfig.from_dict(load_yaml(settings.policy_config_path))
    classification = ClassificationConfig.from_dict(load_yaml(settings.classification_config_path))
    orch = build_orchestrator(
        sessionmaker=get_sessionmaker(),
        settings=settings,
        policy_config=policy,
        classification_config=classification,
        mailbox=FakeMailboxConnector(),
        clock=FrozenClock(),
    )
    sc = ScenarioRunner(orch)

    _banner("FLOW A - interested, silent: Stage-1, +1d follow-up, then close")
    sc.inject(thread_id="A", body="Hi, I'm interested! Please share more details.")
    print("\n[after inbound reply -> Stage-1 sent, thread marked read]")
    _show(sc, "A")
    sc.advance(days=1)
    sc.run_due()
    print("\n[+1 day, still silent -> follow-up (Stage-2) sent]")
    _show(sc, "A")
    sc.advance(days=1)
    sc.run_due()
    print("\n[+1 day, still silent -> closed_no_response, thread marked unread]")
    _show(sc, "A")

    _banner("FLOW B - both details in the first reply: qualified, CRM synced")
    sc.inject(
        thread_id="B",
        body="Yes! WhatsApp 9876543210, address 12 MG Road, Bengaluru 560001.",
    )
    _show(sc, "B")

    _banner("FLOW C - reply after the bot follow-up: human takeover")
    sc.inject(thread_id="C", body="Interested, tell me more.")
    sc.advance(days=1)
    sc.run_due()  # Stage-2 goes out
    sc.inject(thread_id="C", body="Actually, is this paid or barter?")  # creator re-engages
    _show(sc, "C")

    _banner("FLOW D - partial details (WhatsApp only): stop + handoff")
    sc.inject(thread_id="D", body="Sure, my WhatsApp is +91 98765 43210")
    _show(sc, "D")

    _banner("ANALYTICS FUNNEL")
    with sc.sm() as s:
        funnel = leads_repo.funnel_counts(s)
    print(f"  total       : {funnel['total']}")
    print(f"  by_status   : {funnel['by_status']}")
    print(f"  by_stop     : {funnel['by_stop_reason']}")
    print("\nDemo complete. Same flows are assertable via tests/e2e and the /debug API.\n")


if __name__ == "__main__":
    main()
