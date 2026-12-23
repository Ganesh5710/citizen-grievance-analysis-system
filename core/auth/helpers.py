"""
Shared auth SQL queries, row hydration, input validators, login lockout, and audit helpers.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import math
import re
import sqlite3

from core.config import get_env_int
from core.database import get_connection
from core.logging_setup import get_logger
from core.permissions import ALLOWED_CHILD_ROLE
from core.security import sanitize_text, verify_password
from core.utils import (
    format_utc,
    normalize_person_name,
    parse_utc,
    utc_now,
    validate_password_strength,
    validate_username,
)

_logger = get_logger("auth")

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_PHONE_DIGITS_RE = re.compile(r"\d")
_VALID_LANGS = {"en", "te", "hi"}

_USER_SELECT = """
SELECT u.id,
       u.username,
       u.full_name,
       u.password_hash,
       u.salt,
       u.role,
       u.department_id,
       d.name AS department_name,
       u.district_id,
       dist.name AS district_name,
       u.mandal_id,
       mnd.name AS mandal_name,
       u.is_active,
       u.must_change_password,
       u.failed_login_attempts,
       u.locked_until,
       u.preferred_language,
       u.phone,
       u.email,
       u.email_verified,
       u.email_notifications,
       u.in_app_notifications,
       u.confirmed_spam_count,
       u.spam_blocked_until,
       u.employee_id,
       u.needs_jurisdiction,
       u.mobile_verified,
       u.last_otp_at,
       u.created_at
FROM users u
LEFT JOIN departments d ON d.id = u.department_id
LEFT JOIN districts dist ON dist.id = u.district_id
LEFT JOIN mandals mnd ON mnd.id = u.mandal_id
"""


def is_session_expired(
    last_activity: datetime | str | None,
    *,
    now: datetime | None = None,
    timeout_minutes: int | None = None,
) -> bool:
    """Return True when session idle time exceeds configured timeout (default 30 min)."""
    if last_activity is None:
        return True
    timeout = timeout_minutes if timeout_minutes is not None else get_env_int("CGS_SESSION_TIMEOUT_MINUTES", 30)
    if timeout <= 0:
        return False
    last_dt = parse_utc(last_activity) if isinstance(last_activity, str) else utc_now(last_activity)
    if last_dt is None:
        return True
    now_dt = utc_now(now)
    return (now_dt - last_dt).total_seconds() > timeout * 60


def _validate_registration_inputs(username: str, full_name: str, password: str) -> tuple[str, str]:
    raw_username = sanitize_text(username, max_length=50, field_name="Username")
    clean_username = validate_username(raw_username)

    raw_full_name = sanitize_text(full_name, max_length=100, field_name="Full name")
    clean_full_name = normalize_person_name(raw_full_name)
    if len(clean_full_name) < 2:
        raise ValueError("Full name must be at least 2 characters long.")

    validate_password_strength(password)
    return clean_username, clean_full_name


def normalize_indian_mobile(phone: str | None) -> str:
    """Validate and normalize an Indian mobile number (10 digits starting with 6-9) to +91XXXXXXXXXX."""
    raw = sanitize_text(phone or "", max_length=30, field_name="Phone").strip()
    if not raw:
        return ""
    digits = "".join(_PHONE_DIGITS_RE.findall(raw))
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return f"+91{digits[1:]}"
    raise ValueError("Mobile number must be a valid 10-digit Indian number (normalized to +91XXXXXXXXXX).")


def _validate_contact_fields(phone: str | None, email: str | None) -> tuple[str, str]:
    clean_phone = normalize_indian_mobile(phone)
    clean_email = sanitize_text(email or "", max_length=120, field_name="Email").strip().lower()
    if clean_email and not _EMAIL_RE.match(clean_email):
        raise ValueError("Email address format is invalid.")
    return clean_phone, clean_email


def _row_to_user(row: sqlite3.Row) -> dict:
    keys = row.keys()
    return {
        "id":                   row["id"],
        "username":             row["username"],
        "full_name":            row["full_name"],
        "role":                 row["role"],
        "department_id":        row["department_id"],
        "department":           row["department_name"] if "department_name" in keys else None,
        "district_id":          row["district_id"] if "district_id" in keys else None,
        "district":             row["district_name"] if "district_name" in keys else None,
        "mandal_id":            row["mandal_id"] if "mandal_id" in keys else None,
        "mandal":               row["mandal_name"] if "mandal_name" in keys else None,
        "is_active":            bool(row["is_active"]),
        "must_change_password": bool(row["must_change_password"]),
        "preferred_language":   row["preferred_language"] if "preferred_language" in keys else "en",
        "phone":                row["phone"] if "phone" in keys else "",
        "email":                row["email"] if "email" in keys else "",
        "email_verified":       bool(row["email_verified"]) if "email_verified" in keys else False,
        "email_notifications":  bool(row["email_notifications"]) if "email_notifications" in keys else True,
        "in_app_notifications": bool(row["in_app_notifications"]) if "in_app_notifications" in keys else True,
        "confirmed_spam_count": int(row["confirmed_spam_count"] or 0) if "confirmed_spam_count" in keys else 0,
        "spam_blocked_until":   row["spam_blocked_until"] if "spam_blocked_until" in keys else None,
        "employee_id":          row["employee_id"] if "employee_id" in keys else "",
        "needs_jurisdiction":   bool(row["needs_jurisdiction"]) if "needs_jurisdiction" in keys else False,
        "mobile_verified":      bool(row["mobile_verified"]) if "mobile_verified" in keys else False,
        "last_otp_at":          row["last_otp_at"] if "last_otp_at" in keys else None,
        "created_at":           row["created_at"] if "created_at" in keys else "",
        "jurisdiction_unit_ids": [],
        "jurisdiction_units":   [],
        "town_village_ids":     [],
    }


def _hydrate_user_in_conn(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    user = _row_to_user(row)
    try:
        j_rows = conn.execute(
            """
            SELECT ju.id, ju.unit_type, ju.name, ju.state_id, ju.district_id,
                   ju.mandal_id, ju.town_village_id, uj.is_primary
            FROM user_jurisdictions uj
            JOIN jurisdiction_units ju ON ju.id = uj.jurisdiction_unit_id
            WHERE uj.user_id = ? AND ju.is_active = 1
            ORDER BY uj.is_primary DESC, ju.name ASC
            """,
            (int(user["id"]),),
        ).fetchall()
    except Exception:
        j_rows = []
    units = [dict(r) for r in j_rows]
    user["jurisdiction_units"] = units
    user["jurisdiction_unit_ids"] = [int(u["id"]) for u in units]
    user["town_village_ids"] = [
        int(u["town_village_id"]) for u in units if u.get("town_village_id") is not None
    ]
    return user


def _write_audit_log(
    conn: sqlite3.Connection,
    actor: dict | None,
    action: str,
    target_type: str,
    target_id: str = "",
    old_value: str = "",
    new_value: str = "",
    reason: str = "",
) -> None:
    actor_id = actor.get("id") if isinstance(actor, dict) else None
    actor_name = str(actor.get("username", "system")) if isinstance(actor, dict) else "system"
    conn.execute(
        """
        INSERT INTO audit_logs
            (actor_id, actor, action, target_type, target_id, old_value, new_value, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (actor_id, actor_name, action, target_type, str(target_id), str(old_value), str(new_value), str(reason)),
    )


def _count_other_active_state_heads(conn: sqlite3.Connection, exclude_user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'state_head' AND is_active = 1 AND id != ?",
        (exclude_user_id,),
    ).fetchone()[0]


def _assert_actor_can_manage_target(
    conn: sqlite3.Connection,
    actor: dict,
    target_role: str,
    *,
    target_district_id: int | None = None,
    target_mandal_id: int | None = None,
) -> None:
    actor_role = actor.get("role", "")
    allowed_child = ALLOWED_CHILD_ROLE.get(actor_role)
    if allowed_child != target_role:
        raise PermissionError(
            f"Role '{actor_role}' can only manage '{allowed_child or 'none'}' accounts (got '{target_role}')."
        )
    if actor_role == "super_admin":
        a_dist = actor.get("district_id")
        if a_dist is not None and target_district_id is not None and int(target_district_id) != int(a_dist):
            raise PermissionError("District Super Admin can only manage Admins inside their own district.")
    elif actor_role == "admin":
        a_dist = actor.get("district_id")
        a_mandal = actor.get("mandal_id")
        if a_dist is not None and target_district_id is not None and int(target_district_id) != int(a_dist):
            raise PermissionError("Mandal Admin can only manage Employees inside their own district.")
        if a_mandal is not None and target_mandal_id is not None and int(target_mandal_id) != int(a_mandal):
            raise PermissionError("Mandal Admin can only manage Employees inside their own mandal.")


def _find_next_active_supervisor_ids(
    conn: sqlite3.Connection,
    *,
    district_id: int | None = None,
    mandal_id: int | None = None,
    min_role: str = "admin",
) -> list[dict]:
    """Walk admin -> super_admin -> state_head skipping vacant tiers."""
    chain = ["admin", "super_admin", "state_head"]
    start_idx = chain.index(min_role) if min_role in chain else 0
    for tier in chain[start_idx:]:
        if tier == "admin" and mandal_id is not None:
            rows = conn.execute(
                "SELECT id, username, role, email FROM users WHERE role = 'admin' AND is_active = 1 AND mandal_id = ?",
                (int(mandal_id),),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        elif tier == "super_admin" and district_id is not None:
            rows = conn.execute(
                "SELECT id, username, role, email FROM users WHERE role = 'super_admin' AND is_active = 1 AND district_id = ?",
                (int(district_id),),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        elif tier == "state_head":
            rows = conn.execute(
                "SELECT id, username, role, email FROM users WHERE role = 'state_head' AND is_active = 1 ORDER BY id ASC"
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
    return []


def _validate_department_for_role(
    conn: sqlite3.Connection,
    role: str,
    department_id: int | None,
) -> int | None:
    if role == "employee":
        if department_id is None:
            raise ValueError("An employee account must be assigned to a department.")
        dept = conn.execute("SELECT id FROM departments WHERE id = ?", (department_id,)).fetchone()
        if dept is None:
            raise ValueError("Selected department does not exist.")
        return dept["id"]
    if department_id is not None:
        dept = conn.execute("SELECT id FROM departments WHERE id = ?", (department_id,)).fetchone()
        if dept is None:
            raise ValueError("Selected department does not exist.")
    return None


_UNKNOWN_LOGIN_LIMIT_KEY = "__global_unknown_attempts__"


def _record_failed_attempt(
    conn: sqlite3.Connection,
    clean_username: str,
    now_dt: datetime,
    *,
    email: str = "",
) -> None:
    max_attempts = get_env_int("CGS_LOCKOUT_MAX_ATTEMPTS", 5)
    lock_minutes = get_env_int("CGS_LOCKOUT_MINUTES", 15)
    now_str = format_utc(now_dt)
    key = clean_username.strip().lower()
    email_key = (email or "").strip().lower()

    attempt_row = conn.execute(
        "SELECT failed_count, locked_until FROM login_attempts WHERE lower(username) = ?",
        (key,),
    ).fetchone()
    prev_locked = parse_utc(attempt_row["locked_until"]) if attempt_row else None
    if attempt_row and prev_locked is not None and now_dt >= prev_locked:
        new_count = 1
    else:
        new_count = (int(attempt_row["failed_count"]) if attempt_row else 0) + 1

    locked_until_str = None
    if new_count >= max_attempts:
        locked_until_str = format_utc(now_dt + timedelta(minutes=lock_minutes))
        _logger.warning("Login locked for identifier '%s' after %d failed attempts.", key, new_count)

    conn.execute(
        """
        INSERT INTO login_attempts (username, failed_count, locked_until, last_attempt_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            failed_count = excluded.failed_count,
            locked_until = excluded.locked_until,
            last_attempt_at = excluded.last_attempt_at
        """,
        (key, new_count, locked_until_str, now_str),
    )
    if email_key and email_key != key:
        conn.execute("DELETE FROM login_attempts WHERE lower(username) = ?", (email_key,))
    conn.execute(
        "UPDATE users SET failed_login_attempts = ?, locked_until = ? "
        "WHERE lower(username) = ? OR (email != '' AND lower(email) = ?)",
        (new_count, locked_until_str, key, email_key or key),
    )


def _record_unknown_attempt(conn: sqlite3.Connection, now_dt: datetime) -> str | None:
    """
    Track attempts against nonexistent identifiers ONLY in a separate global rate-limit bucket
    so bogus usernames never lock any real account.
    """
    max_unknown = get_env_int("CGS_UNKNOWN_LOGIN_MAX_ATTEMPTS", 25)
    lock_minutes = get_env_int("CGS_LOCKOUT_MINUTES", 15)
    now_str = format_utc(now_dt)

    row = conn.execute(
        "SELECT failed_count, locked_until, last_attempt_at FROM login_attempts WHERE lower(username) = ?",
        (_UNKNOWN_LOGIN_LIMIT_KEY,),
    ).fetchone()
    prev_locked = parse_utc(row["locked_until"]) if row else None
    if row and prev_locked is not None and now_dt < prev_locked:
        mins = max(1, math.ceil((prev_locked - now_dt).total_seconds() / 60))
        return f"Too many attempts, try again in {mins} minutes"

    if row and prev_locked is not None and now_dt >= prev_locked:
        new_count = 1
    else:
        last_dt = parse_utc(row["last_attempt_at"]) if row else None
        if last_dt is not None and (now_dt - last_dt) >= timedelta(minutes=lock_minutes):
            new_count = 1
        else:
            new_count = (int(row["failed_count"]) if row else 0) + 1

    locked_until_str = None
    if new_count >= max_unknown:
        locked_until_str = format_utc(now_dt + timedelta(minutes=lock_minutes))
        _logger.warning("Global unknown-identifier login rate limit reached (%d attempts).", new_count)

    conn.execute(
        """
        INSERT INTO login_attempts (username, failed_count, locked_until, last_attempt_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            failed_count = excluded.failed_count,
            locked_until = excluded.locked_until,
            last_attempt_at = excluded.last_attempt_at
        """,
        (_UNKNOWN_LOGIN_LIMIT_KEY, new_count, locked_until_str, now_str),
    )
    if locked_until_str is not None:
        return f"Too many attempts, try again in {lock_minutes} minutes"
    return None


def _clear_failed_attempts(conn: sqlite3.Connection, clean_username: str, email: str = "") -> None:
    keys = [k for k in {clean_username.strip().lower(), (email or "").strip().lower()} if k]
    for key in keys:
        conn.execute("DELETE FROM login_attempts WHERE lower(username) = ?", (key,))
        conn.execute(
            "UPDATE users SET failed_login_attempts = 0, locked_until = NULL "
            "WHERE lower(username) = ? OR (email != '' AND lower(email) = ?)",
            (key, key),
        )


def _get_active_lock_expiry(
    conn: sqlite3.Connection,
    clean_username: str,
    email: str,
    row_locked_until: str | None,
    now_dt: datetime,
) -> datetime | None:
    """Return latest unexpired lockout timestamp for an existing user, or None when unlocked."""
    candidates: list[datetime] = []
    parsed_user_lock = parse_utc(row_locked_until)
    if parsed_user_lock is not None and now_dt < parsed_user_lock:
        candidates.append(parsed_user_lock)

    keys = [k for k in {clean_username.strip().lower(), (email or "").strip().lower()} if k]
    for key in keys:
        attempt = conn.execute(
            "SELECT locked_until FROM login_attempts WHERE lower(username) = ?",
            (key,),
        ).fetchone()
        if attempt and attempt["locked_until"]:
            parsed = parse_utc(attempt["locked_until"])
            if parsed is not None and now_dt < parsed:
                candidates.append(parsed)
    return max(candidates) if candidates else None


def is_login_locked(username: str, now: datetime | None = None) -> bool:
    """Return True if an existing account (matched by username or email) is currently locked."""
    if not isinstance(username, str) or not username.strip():
        return False
    key = username.strip().lower()
    if key == _UNKNOWN_LOGIN_LIMIT_KEY:
        return False
    now_dt = utc_now(now)
    with closing(get_connection()) as conn:
        user_row = conn.execute(
            "SELECT username, email, locked_until FROM users WHERE lower(username) = ? OR (email != '' AND lower(email) = ?)",
            (key, key),
        ).fetchone()
        if user_row is None:
            return False
        return (
            _get_active_lock_expiry(
                conn,
                user_row["username"],
                user_row["email"] or "",
                user_row["locked_until"],
                now_dt,
            )
            is not None
        )


def dummy_password_check(password: str) -> None:
    """Burn constant verification time when username is missing or locked."""
    verify_password(password, "0" * 64, "00" * 32)
