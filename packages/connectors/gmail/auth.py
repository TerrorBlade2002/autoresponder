"""Gmail auth — builds an authenticated googleapiclient service. Lazy imports so
the package loads without the `gmail` extra; only invoked when a real Gmail
connector is actually constructed (provide creds + install the extra).
"""
from __future__ import annotations

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",  # read + modify labels (read/unread)
    "https://www.googleapis.com/auth/pubsub",         # pull Gmail push notifications
]


def build_user_credentials(token_path: str):  # pragma: no cover - needs creds
    """Load the authorized-user OAuth credentials (refreshing if needed). Shared
    by the Gmail service and the Pub/Sub subscriber so one token serves both —
    no service-account keys required (the user owns the project)."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError as exc:
        raise RuntimeError(
            "Gmail support needs the `gmail` extra: pip install -e '.[gmail]'"
        ) from exc

    creds = Credentials.from_authorized_user_file(token_path, GMAIL_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return creds


def build_service(*, token_path: str, credentials_path: str | None = None):  # pragma: no cover
    """Build a Gmail API service from a stored OAuth user token."""
    from googleapiclient.discovery import build

    creds = build_user_credentials(token_path)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)
