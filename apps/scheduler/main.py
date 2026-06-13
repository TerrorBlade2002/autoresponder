"""Scheduler/beat process — the periodic driver of the reliability spine.

Each tick it (1) fires due scheduled jobs (the +1-day follow-up / closure) and
(2) relays any pending/failed outbox sends. When the mailbox is Gmail it also
renews each mailbox's `users.watch` daily (Gmail watches expire in 7 days).

`tick()` is pure orchestration and unit-tested; `main()` is the thin while-loop.
Run with:  python -m apps.scheduler.main
"""
from __future__ import annotations

import time

from core.config_objects import PolicyConfig
from shared.config import get_settings, load_yaml
from shared.logging import configure_logging, get_logger

log = get_logger("scheduler")


def tick(orchestrator) -> dict:
    """One sweep: due jobs + outbox relay. Returns counts (handy for tests/metrics)."""
    jobs = orchestrator.run_due_jobs()
    relayed = orchestrator.relay_pending_outbox()
    return {"jobs": len(jobs), "relayed": len(relayed)}


def _maybe_renew_watches(settings, sessionmaker) -> int:  # pragma: no cover - needs creds
    """Daily Gmail watch renewal for EVERY active gmail mailbox (each row carries
    its own token_path; GMAIL_TOKEN_PATH is the single-inbox fallback). No-op
    unless MAILBOX_PROVIDER=gmail and a topic is configured; one bad mailbox must
    not block the others."""
    if settings.mailbox_provider != "gmail" or not settings.gmail_pubsub_topic:
        return 0
    from connectors.gmail.auth import build_service
    from connectors.gmail.registry import GmailConnectorRegistry
    from connectors.gmail.watch import renew_watch

    registry = GmailConnectorRegistry(sessionmaker=sessionmaker, settings=settings)
    renewed = 0
    for mailbox in registry.active_gmail_mailboxes():
        try:
            token_path = mailbox.token_path or settings.gmail_token_path
            service = build_service(token_path=token_path)
            renew_watch(
                service, sessionmaker,
                email_address=mailbox.email_address,
                topic_name=settings.gmail_pubsub_topic,
            )
            renewed += 1
        except Exception as exc:  # noqa: BLE001
            log.error("watch_renew_failed", email=mailbox.email_address, error=str(exc))
    return renewed


def main() -> None:  # pragma: no cover - infinite loop / process entrypoint
    settings = get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)
    from db.base import get_sessionmaker

    from apps.api.composition import get_orchestrator

    orchestrator = get_orchestrator()
    policy = PolicyConfig.from_dict(load_yaml(settings.policy_config_path))
    interval = int(policy.reliability.get("scheduler_sweep_seconds", 30))
    renew_every = int(policy.reliability.get("watch_renew_hours", 24)) * 3600

    log.info("scheduler_start", interval_seconds=interval)
    last_renew = 0.0
    while True:
        try:
            counts = tick(orchestrator)
            if counts["jobs"] or counts["relayed"]:
                log.info("scheduler_tick", **counts)
        except Exception as exc:  # noqa: BLE001 - never let the loop die
            log.error("scheduler_tick_failed", error=str(exc))

        now = time.monotonic()
        if now - last_renew >= renew_every:
            _maybe_renew_watches(settings, get_sessionmaker())
            last_renew = now

        time.sleep(interval)


if __name__ == "__main__":
    main()
