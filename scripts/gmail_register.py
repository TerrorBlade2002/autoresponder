"""Register a Gmail mailbox in the DB and start its push watch.

Prereqs: token created (gmail_authorize.py), GMAIL_PUBSUB_TOPIC set in .env, the
Pub/Sub topic created with gmail-api-push@system.gserviceaccount.com granted
Publisher, and `alembic upgrade head` run. Then:

    python scripts/gmail_register.py --email testuserMosaic@gmail.com

Re-running renews the watch (safe; Gmail watches expire in 7 days — the scheduler
also renews daily).
"""
from __future__ import annotations

import argparse

from db.base import get_sessionmaker
from db.models import Mailbox
from shared.config import get_settings
from sqlalchemy import select


def main() -> None:
    parser = argparse.ArgumentParser(description="Register a mailbox + start its Gmail watch.")
    parser.add_argument("--email", required=True, help="the mailbox address to register")
    parser.add_argument(
        "--token",
        default=None,
        help="this mailbox's OAuth token JSON (from gmail_authorize.py); stored on the "
        "mailbox row so one process serves all inboxes. Defaults to GMAIL_TOKEN_PATH.",
    )
    args = parser.parse_args()

    settings = get_settings()
    if not settings.gmail_pubsub_topic:
        raise SystemExit("Set GMAIL_PUBSUB_TOPIC=projects/<proj>/topics/<topic> in .env")

    from connectors.gmail.auth import build_service
    from connectors.gmail.watch import renew_watch

    token_path = args.token or settings.gmail_token_path
    sm = get_sessionmaker()
    with sm() as s:
        existing = s.execute(
            select(Mailbox).where(Mailbox.email_address == args.email)
        ).scalar_one_or_none()
        if existing is None:
            s.add(Mailbox(provider="gmail", email_address=args.email, token_path=token_path))
            s.commit()
            print(f"Registered mailbox row for {args.email} (token: {token_path})")
        elif args.token and existing.token_path != args.token:
            existing.token_path = args.token
            s.commit()
            print(f"Updated token_path for {args.email} -> {args.token}")

    service = build_service(token_path=token_path)
    result = renew_watch(
        service, sm, email_address=args.email, topic_name=settings.gmail_pubsub_topic
    )
    print(
        f"Watch started for {args.email}: historyId={result.history_id} "
        f"expiration_ms={result.expiration_ms}"
    )


if __name__ == "__main__":
    main()
