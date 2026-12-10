"""
scripts/seed_users.py
Idempotently seeds active, email-verified test/role accounts for all tiers
using the exact same Argon2id password hasher used by authentication.

Password resolution:
  - Reads `SEED_PASSWORD` from the environment / `.env`.
  - If `SEED_PASSWORD` is unset, generates a strong random password once for any
    newly created accounts and prints it to stdout.
  - Safe to run repeatedly: existing matching accounts remain intact with
    active status enabled and lockout flags cleared.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import get_env_str  # noqa: E402
from core.database import get_connection, init_db  # noqa: E402
from core.locations import ensure_jurisdiction_unit_in_conn, load_all_default_locations  # noqa: E402
from core.security import generate_temp_password, hash_password  # noqa: E402
from core.utils import utc_now_str, validate_password_strength  # noqa: E402

SEED_USER_SPECS: tuple[dict[str, str | None], ...] = (
    {
        "username": "superadmin",
        "full_name": "District Super Admin",
        "email": "superadmin@example.com",
        "role": "super_admin",
        "department": None,
    },
    {
        "username": "admin",
        "full_name": "Mandal Admin",
        "email": "admin@example.com",
        "role": "admin",
        "department": None,
    },
    {
        "username": "officer",
        "full_name": "Department Officer",
        "email": "officer@example.com",
        "role": "employee",
        "department": "Water",
    },
    {
        "username": "citizen",
        "full_name": "Citizen User",
        "email": "citizen@example.com",
        "role": "user",
        "department": None,
    },
)


def seed_users(password: str | None = None, *, reset_existing: bool = False) -> dict[str, str]:
    """
    Create missing accounts from SEED_USER_SPECS safely and idempotently.
    When reset_existing=True, updates password hashes for existing seeded accounts too.
    Returns {email: password} for accounts whose passwords were set.
    """
    init_db()
    load_all_default_locations()

    env_password = password if password is not None else get_env_str("SEED_PASSWORD", "")
    generated_random = False
    resolved_password = env_password.strip()
    if resolved_password:
        validate_password_strength(resolved_password, field_name="SEED_PASSWORD")
    else:
        resolved_password = generate_temp_password(14)
        generated_random = True

    created_creds: dict[str, str] = {}
    now_str = utc_now_str()

    with closing(get_connection()) as conn, conn:
        dept_rows = conn.execute("SELECT id, name FROM departments WHERE is_active = 1").fetchall()
        dept_map = {r["name"]: int(r["id"]) for r in dept_rows}
        default_dept_id = next(iter(dept_map.values()), None)

        dist_row = conn.execute("SELECT id, state_id, name FROM districts ORDER BY id LIMIT 1").fetchone()
        dist_id = int(dist_row["id"]) if dist_row else None
        state_id = int(dist_row["state_id"]) if dist_row and dist_row["state_id"] else None
        mnd_row = (
            conn.execute(
                "SELECT id, name FROM mandals WHERE district_id = ? ORDER BY id LIMIT 1",
                (dist_id,),
            ).fetchone()
            if dist_id is not None
            else None
        )
        mnd_id = int(mnd_row["id"]) if mnd_row else None

        for spec in SEED_USER_SPECS:
            uname = str(spec["username"])
            full_name = str(spec["full_name"])
            email = str(spec["email"]).lower()
            role = str(spec["role"])
            dept_name = spec["department"]
            dept_id = dept_map.get(dept_name, default_dept_id) if dept_name else None

            u_dist = dist_id if role in ("super_admin", "admin", "employee") else None
            u_mnd = mnd_id if role in ("admin", "employee") else None

            existing = conn.execute(
                "SELECT id, username FROM users WHERE lower(email) = lower(?) OR lower(username) = lower(?)",
                (email, uname),
            ).fetchone()

            if existing is not None:
                uid = int(existing["id"])
                if reset_existing:
                    pw_hash, pw_salt = hash_password(resolved_password)
                    conn.execute(
                        """
                        UPDATE users
                        SET password_hash = ?,
                            salt = ?,
                            is_active = 1,
                            email_verified = 1,
                            must_change_password = 0,
                            failed_login_attempts = 0,
                            locked_until = NULL,
                            department_id = COALESCE(department_id, ?),
                            district_id = COALESCE(district_id, ?),
                            mandal_id = COALESCE(mandal_id, ?)
                        WHERE id = ?
                        """,
                        (pw_hash, pw_salt, dept_id, u_dist, u_mnd, uid),
                    )
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                    created_creds[email] = resolved_password
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET is_active = 1,
                            email_verified = 1,
                            must_change_password = 0,
                            failed_login_attempts = 0,
                            locked_until = NULL,
                            department_id = COALESCE(department_id, ?),
                            district_id = COALESCE(district_id, ?),
                            mandal_id = COALESCE(mandal_id, ?)
                        WHERE id = ?
                        """,
                        (dept_id, u_dist, u_mnd, uid),
                    )
                conn.execute("DELETE FROM login_attempts WHERE lower(username) IN (?, ?)", (email, uname.lower()))
                continue

            pw_hash, pw_salt = hash_password(resolved_password)
            cur = conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role,
                     department_id, district_id, mandal_id,
                     is_active, must_change_password, preferred_language,
                     phone, email, email_verified, email_notifications, in_app_notifications,
                     failed_login_attempts, locked_until, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 'en', '', ?, 1, 1, 1, 0, NULL, ?)
                """,
                (uname, full_name, pw_hash, pw_salt, role, dept_id, u_dist, u_mnd, email, now_str),
            )
            uid = int(cur.lastrowid)
            if role in ("super_admin", "admin", "employee") and u_dist is not None:
                unit_type = "district" if role == "super_admin" else "mandal"
                if unit_type == "district" or u_mnd is not None:
                    unit_id = ensure_jurisdiction_unit_in_conn(
                        conn,
                        unit_type,
                        state_id=state_id,
                        district_id=u_dist,
                        mandal_id=u_mnd,
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO user_jurisdictions
                            (user_id, jurisdiction_unit_id, is_primary, created_at)
                        VALUES (?, ?, 1, ?)
                        """,
                        (uid, unit_id, now_str),
                    )
            created_creds[email] = resolved_password

    if created_creds and generated_random:
        print("[seed_users] SEED_PASSWORD not set; generated random one-time password:")
        for email, pw in created_creds.items():
            print(f"  {email}: {pw}")
    elif created_creds:
        action = "Set password on" if reset_existing else "Created"
        print(f"[seed_users] {action} {len(created_creds)} account(s) using SEED_PASSWORD.")
    else:
        print("[seed_users] All seeded accounts already exist; verified active & unlocked.")

    return created_creds


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed active role accounts from SEED_PASSWORD.")
    parser.add_argument(
        "--reset-passwords",
        action="store_true",
        help="Update passwords of existing seeded accounts to SEED_PASSWORD (or a generated password).",
    )
    args = parser.parse_args()
    seed_users(reset_existing=args.reset_passwords)
