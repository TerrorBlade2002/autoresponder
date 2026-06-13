"""Pub/Sub PULL consumer — the long-running local/testing transport (no ngrok).

Loops the tested `pull_once` and dispatches each notification to reconcile (sync)
or Celery (celery mode) via the shared dispatcher. The PUSH webhook stays the
"original endpoint" for production with a public URL; this is the swap-in pull
alternative. Run:  python -m apps.worker.pubsub_puller
"""
from __future__ import annotations

import time

from connectors.gmail.pubsub import pull_and_dispatch
from shared.config import get_settings
from shared.logging import configure_logging, get_logger

log = get_logger("pubsub_puller")


def main() -> None:  # pragma: no cover - process entrypoint / loop
    settings = get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)
    if settings.mailbox_provider != "gmail" or not settings.gmail_pubsub_subscription:
        raise SystemExit("Set MAILBOX_PROVIDER=gmail and GMAIL_PUBSUB_SUBSCRIPTION first.")

    from apps.api.composition import build_pubsub_subscriber, dispatch_gmail_reconcile

    subscriber = build_pubsub_subscriber()
    log.info("pubsub_puller_start", subscription=settings.gmail_pubsub_subscription)
    while True:
        try:
            n = pull_and_dispatch(subscriber, dispatch_gmail_reconcile, max_messages=10)
            if n:
                log.info("pubsub_pulled", count=n)
            else:
                time.sleep(2)  # idle backoff when the subscription is empty
        except Exception as exc:  # noqa: BLE001 - never let the loop die
            log.error("pubsub_pull_failed", error=str(exc))
            time.sleep(5)


if __name__ == "__main__":
    main()
