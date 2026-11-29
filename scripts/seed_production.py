"""
scripts/seed_production.py
Production bootstrap script to create the initial State Head account with zero
default passwords. Generates a cryptographic 48-hour single-use setup link and
delivers it via SMTP (live mode) or prints to console in dev mode (`SMTP_MODE=console`).

Usage:
    python scripts/seed_production.py
    python scripts/seed_production.py --email head@ap.gov.in --name "AP State Head"
"""

from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.auth import create_setup_invite  # noqa: E402
from core.config import get_env_str  # noqa: E402
from core.database import get_connection, init_db  # noqa: E402


def seed_first_state_head(
    *,
    email: str | None = None,
    full_name: str | None = None,
    base_url: str | None = None,
    smtp_sender=None,
) -> dict:
    """
    Create the initial `state_head` account and one-time 48-hour setup link.
    Idempotent: if an active, verified `state_head` already exists, returns
    without creating a duplicate or resetting credentials.
    """
    init_db()

    with closing(get_connection()) as conn:
        active_head = conn.execute(
            """
            SELECT id, username, email
            FROM users
            WHERE role = 'state_head' AND is_active = 1 AND email_verified = 1
            ORDER BY id ASC LIMIT 1
            """
        ).fetchone()
    if active_head is not None:
        return {
            "status": "already_exists",
            "user_id": int(active_head["id"]),
            "username": active_head["username"],
            "email": active_head["email"],
            "delivery_mode": "none",
            "setup_url": "",
        }

    target_email = (email or get_env_str("SEED_ADMIN_EMAIL", "")).strip()
    if not target_email:
        raise ValueError(
            "SEED_ADMIN_EMAIL must be configured in environment/.env or passed via --email."
        )
    target_name = (full_name or get_env_str("SEED_ADMIN_NAME", "State Head Admin")).strip()

    invite = create_setup_invite(
        email=target_email,
        full_name=target_name,
        role="state_head",
        ttl_hours=48,
        purpose="state_head_bootstrap",
        base_url=base_url,
        smtp_sender=smtp_sender,
    )
    return {
        "status": "invited",
        **invite,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap first State Head account (passwordless invite).")
    parser.add_argument("--email", default="", help="Override SEED_ADMIN_EMAIL")
    parser.add_argument("--name", default="", help="Override SEED_ADMIN_NAME")
    parser.add_argument("--base-url", default="", help="Override APP_BASE_URL")
    args = parser.parse_args(argv)

    result = seed_first_state_head(
        email=args.email or None,
        full_name=args.name or None,
        base_url=args.base_url or None,
    )
    if result["status"] == "already_exists":
        print(f"Active state_head already exists (username={result['username']}). No changes made.")
        return 0

    if result["delivery_mode"] == "console":
        print(f"Created state_head invite for {result['email']} (expires {result['expires_at']} UTC).")
        print(f"One-time setup link (dev console mode): {result['setup_url']}")
    else:
        print(
            f"Created state_head invite for {result['email']} (expires {result['expires_at']} UTC). "
            "One-time setup link delivered via email."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
