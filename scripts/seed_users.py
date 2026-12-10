"""
scripts/seed_users.py
Idempotently seeds active, email-verified test/role accounts for all tiers
using core.database.bootstrap_app().

Password resolution:
  - Reads `SEED_PASSWORD` from st.secrets or environment / `.env`.
  - If `SEED_PASSWORD` is unset, generates a strong random password once for any
    newly created accounts and logs it to stdout / app logs.
  - Safe to run repeatedly: existing matching accounts remain intact with
    active status and email verification enabled.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.database import BOOTSTRAP_USER_SPECS as SEED_USER_SPECS  # noqa: E402, F401
from core.database import bootstrap_app  # noqa: E402
from core.utils import validate_password_strength  # noqa: E402


def seed_users(password: str | None = None, *, reset_existing: bool = False) -> dict[str, str]:
    """
    Create missing accounts from BOOTSTRAP_USER_SPECS safely and idempotently.
    When reset_existing=True, updates password hashes for existing seeded accounts too.
    Returns {email: password} for newly created or explicitly reset accounts.
    """
    if password is not None and password.strip():
        validate_password_strength(password.strip(), field_name="SEED_PASSWORD")
    creds = bootstrap_app(password=password, reset_existing=reset_existing)
    if creds and reset_existing:
        print(f"[seed_users] Set password on {len(creds)} account(s) using SEED_PASSWORD.")
    elif creds:
        print(f"[seed_users] Created {len(creds)} account(s).")
    else:
        print("[seed_users] All seeded accounts already exist; verified active & verified.")
    return creds


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed active role accounts from SEED_PASSWORD.")
    parser.add_argument(
        "--reset-passwords",
        action="store_true",
        help="Update passwords of existing seeded accounts to SEED_PASSWORD (or a generated password).",
    )
    args = parser.parse_args()
    seed_users(reset_existing=args.reset_passwords)
