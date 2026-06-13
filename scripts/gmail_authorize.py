"""One-time OAuth bootstrap for a Gmail mailbox.

Exchanges a Google OAuth client (credentials.json, "Desktop app" type) for an
authorized-user token that the app loads (settings.gmail_token_path). Opens a
browser — sign in as the mailbox you are authorizing and grant consent.

    pip install -e ".[gmail]"
    python scripts/gmail_authorize.py --credentials credentials.json \
        --out secrets/testusermosaic_token.json

Then point GMAIL_TOKEN_PATH (.env) at the written file. Run once per inbox.
"""
from __future__ import annotations

import argparse
import pathlib

from connectors.gmail.auth import GMAIL_SCOPES
from shared.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Authorize a Gmail mailbox via OAuth.")
    parser.add_argument("--credentials", required=True, help="OAuth client secrets JSON")
    parser.add_argument("--out", default=None, help="token output path (default: GMAIL_TOKEN_PATH)")
    args = parser.parse_args()

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:  # pragma: no cover - needs the gmail extra
        raise SystemExit("Install the gmail extra first: pip install -e '.[gmail]'") from exc

    out = args.out or get_settings().gmail_token_path
    flow = InstalledAppFlow.from_client_secrets_file(args.credentials, GMAIL_SCOPES)
    creds = flow.run_local_server(port=0)  # opens the browser for consent

    path = pathlib.Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json(), encoding="utf-8")
    print(f"Token written to {path}. Set GMAIL_TOKEN_PATH={path} in .env")


if __name__ == "__main__":
    main()
