"""
Authentication & user management: register, login with rate-limit lockout,
30-minute session timeout helper, forced password change, preferences,
and super_admin user lifecycle operations.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import re
import sqlite3

from core.config import get_env_int, get_env_str
from core.database import get_connection
from core.logging_setup import get_logger
from core.permissions import ALLOWED_CHILD_ROLE, ROLE_RANK, VALID_ROLES, require
from core.security import (
    generate_temp_password,
    hash_password,
    sanitize_text,
    verify_password,
)

_logger = get_logger("auth")

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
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
       m.name AS mandal_name,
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
LEFT JOIN mandals m ON m.id = u.mandal_id
"""


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def is_session_expired(
    last_activity: datetime | str | None,
    now: datetime | None = None,
    timeout_minutes: int | None = None,
) -> bool:
    """Return True if last_activity is older than the configured session timeout (default 30 min)."""
    if last_activity is None:
        return False
    timeout = timeout_minutes if timeout_minutes is not None else get_env_int("CGS_SESSION_TIMEOUT_MINUTES", 30)
    if timeout <= 0:
        return False
    last_dt = _parse_dt(last_activity) if isinstance(last_activity, str) else _utc_now(last_activity)
    if last_dt is None:
        return True
    now_dt = _utc_now(now)
    return (now_dt - last_dt).total_seconds() > timeout * 60


def _validate_registration_inputs(username: str, full_name: str, password: str) -> tuple[str, str]:
    clean_username = sanitize_text(username, max_length=50, field_name="Username")
    clean_full_name = sanitize_text(full_name, max_length=100, field_name="Full name")

    if len(clean_username) < 3:
        raise ValueError("Username must be at least 3 characters long.")
    if not _USERNAME_RE.match(clean_username):
        raise ValueError("Username may only contain letters, digits, and underscores.")
    if len(clean_full_name) < 2:
        raise ValueError("Full name must be at least 2 characters long.")
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters.")

    return clean_username, clean_full_name


def normalize_indian_mobile(phone: str | None) -> str:
    """
    Validate and normalize an Indian mobile number to E.164 format (+91XXXXXXXXXX).
    Returns '' for empty input. Rejects malformed/non-Indian lengths.
    """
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
        "SELECT COUNT(*) FROM users "
        "WHERE role = 'state_head' AND is_active = 1 AND id != ?",
        (exclude_user_id,),
    ).fetchone()[0]


def _count_other_active_super_admins(conn: sqlite3.Connection, exclude_user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM users "
        "WHERE role = 'super_admin' AND is_active = 1 AND id != ?",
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
    """
    Walk the upward fallback chain: admin (mandal) -> super_admin (district) -> state_head.
    Skips vacant tiers cleanly and returns the first non-empty active tier.
    """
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
        dept = conn.execute(
            "SELECT id FROM departments WHERE id = ?",
            (department_id,),
        ).fetchone()
        if dept is None:
            raise ValueError("Selected department does not exist.")
        return dept["id"]
    if department_id is not None:
        dept = conn.execute(
            "SELECT id FROM departments WHERE id = ?",
            (department_id,),
        ).fetchone()
        if dept is None:
            raise ValueError("Selected department does not exist.")
    return None


def _record_failed_attempt(conn: sqlite3.Connection, clean_username: str, now_dt: datetime) -> None:
    max_attempts = get_env_int("CGS_LOCKOUT_MAX_ATTEMPTS", 5)
    lock_minutes = get_env_int("CGS_LOCKOUT_MINUTES", 5)
    now_str = _fmt_dt(now_dt)
    key = clean_username.lower()

    attempt_row = conn.execute(
        "SELECT failed_count, locked_until FROM login_attempts WHERE lower(username) = ?",
        (key,),
    ).fetchone()
    prev_locked = _parse_dt(attempt_row["locked_until"]) if attempt_row else None
    if attempt_row and prev_locked is not None and now_dt >= prev_locked:
        new_count = 1
    else:
        new_count = (int(attempt_row["failed_count"]) if attempt_row else 0) + 1

    locked_until_str = None
    if new_count >= max_attempts:
        locked_until_str = _fmt_dt(now_dt + timedelta(minutes=lock_minutes))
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
    conn.execute(
        "UPDATE users SET failed_login_attempts = ?, locked_until = ? "
        "WHERE lower(username) = ? OR (email != '' AND lower(email) = ?)",
        (new_count, locked_until_str, key, key),
    )


def _clear_failed_attempts(conn: sqlite3.Connection, clean_username: str) -> None:
    key = clean_username.lower()
    conn.execute("DELETE FROM login_attempts WHERE lower(username) = ?", (key,))
    conn.execute(
        "UPDATE users SET failed_login_attempts = 0, locked_until = NULL "
        "WHERE lower(username) = ? OR (email != '' AND lower(email) = ?)",
        (key, key),
    )


def is_login_locked(username: str, now: datetime | None = None) -> bool:
    """Return True if username or email is currently inside a login lockout window."""
    if not isinstance(username, str) or not username.strip():
        return False
    key = username.strip().lower()
    now_dt = _utc_now(now)
    with closing(get_connection()) as conn:
        row = conn.execute(
            "SELECT locked_until FROM login_attempts WHERE lower(username) = ?",
            (key,),
        ).fetchone()
    if row is None or not row["locked_until"]:
        return False
    locked_dt = _parse_dt(row["locked_until"])
    return locked_dt is not None and now_dt < locked_dt


# ---------------------------------------------------------------------------
# Public Auth API
# ---------------------------------------------------------------------------


def register(
    username: str,
    full_name: str,
    password: str,
    phone: str = "",
    email: str = "",
    preferred_language: str = "en",
    *,
    require_email: bool = False,
) -> dict:
    """
    Public sign-up — always creates role='user'.
    Enforces unique non-empty email, E.164 Indian mobile normalization (mobile_verified=0),
    and surfaces non-blocking duplicate mobile warnings for citizens.
    """
    clean_username, clean_full_name = _validate_registration_inputs(username, full_name, password)
    clean_phone, clean_email = _validate_contact_fields(phone, email)
    if require_email and not clean_email:
        raise ValueError("A valid email address is required for registration.")
    lang = preferred_language if preferred_language in _VALID_LANGS else "en"
    pw_hash, salt = hash_password(password)
    dup_phone_warning = False

    try:
        with closing(get_connection()) as conn, conn:
            if clean_email:
                dup_email = conn.execute(
                    "SELECT 1 FROM users WHERE lower(email) = lower(?) AND anonymized_at IS NULL",
                    (clean_email,),
                ).fetchone()
                if dup_email is not None:
                    raise ValueError("An account with this email address already exists.")
            if clean_phone:
                dup_mob = conn.execute(
                    "SELECT 1 FROM users WHERE phone = ? AND anonymized_at IS NULL LIMIT 1",
                    (clean_phone,),
                ).fetchone()
                dup_phone_warning = dup_mob is not None

            cursor = conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role, department_id,
                     is_active, must_change_password, preferred_language, phone, mobile_verified,
                     email, email_notifications)
                VALUES (?, ?, ?, ?, 'user', NULL, 1, 0, ?, ?, 0, ?, 1)
                """,
                (clean_username, clean_full_name, pw_hash, salt, lang, clean_phone, clean_email),
            )
            user_id = cursor.lastrowid
            row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_id,)).fetchone()
    except sqlite3.IntegrityError:
        raise ValueError(f"Username '{clean_username}' is already taken.")

    user_dict = _row_to_user(row)
    if dup_phone_warning:
        user_dict["warning_duplicate_mobile"] = True
    return user_dict


def login(username: str, password: str, now: datetime | None = None) -> dict | None:
    """
    Authenticate user by username OR email with constant-time check and 5-failure/5-minute
    rate limiting. Never reveals whether identifier or password was wrong.
    """
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    clean_identifier = username.strip()
    if not clean_identifier or not password:
        return None

    now_dt = _utc_now(now)

    with closing(get_connection()) as conn, conn:
        attempt = conn.execute(
            "SELECT locked_until FROM login_attempts WHERE lower(username) = lower(?)",
            (clean_identifier,),
        ).fetchone()
        if attempt and attempt["locked_until"]:
            locked_dt = _parse_dt(attempt["locked_until"])
            if locked_dt is not None and now_dt < locked_dt:
                verify_password(password, "0" * 64, "00" * 32)
                return None

        row = conn.execute(
            _USER_SELECT
            + " WHERE lower(u.username) = lower(?) OR (u.email != '' AND lower(u.email) = lower(?))",
            (clean_identifier, clean_identifier),
        ).fetchone()

        if row is None:
            verify_password(password, "0" * 64, "00" * 32)
            _record_failed_attempt(conn, clean_identifier, now_dt)
            return None

        if not verify_password(password, row["password_hash"], row["salt"]):
            _record_failed_attempt(conn, clean_identifier, now_dt)
            return None

        if not row["is_active"]:
            return None

        _clear_failed_attempts(conn, clean_identifier)
        _clear_failed_attempts(conn, row["username"])
        return _hydrate_user_in_conn(conn, row)


def change_own_password(user: dict | None, current_password: str, new_password: str) -> dict:
    """Allow an authenticated user to set a new password and revoke all prior sessions."""
    if not isinstance(user, dict) or "id" not in user:
        raise PermissionError("Authentication required to change password.")
    if not isinstance(new_password, str) or len(new_password) < 8:
        raise ValueError("New password must be at least 8 characters long.")
    if len(new_password) > 128:
        raise ValueError("New password must not exceed 128 characters.")
    if new_password == current_password:
        raise ValueError("New password must be different from your temporary/current password.")

    with closing(get_connection()) as conn, conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        if row is None or not row["is_active"]:
            raise PermissionError("Account is unavailable.")
        if not verify_password(current_password, row["password_hash"], row["salt"]):
            raise ValueError("Current password is incorrect.")

        pw_hash, salt = hash_password(new_password)
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 0 WHERE id = ?",
            (pw_hash, salt, user["id"]),
        )
        revoke_all_user_sessions_in_conn(conn, user["id"])
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def update_own_preferences(
    user: dict | None,
    preferred_language: str | None = None,
    phone: str | None = None,
    email: str | None = None,
    email_notifications: bool | None = None,
    in_app_notifications: bool | None = None,
) -> dict:
    """Allow an authenticated user to update language, phone, email, and notification preferences."""
    if not isinstance(user, dict) or "id" not in user:
        raise PermissionError("Authentication required.")

    with closing(get_connection()) as conn, conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        if row is None or not row["is_active"]:
            raise PermissionError("Account is unavailable.")

        lang = preferred_language if preferred_language in _VALID_LANGS else row["preferred_language"]
        clean_phone, clean_email = _validate_contact_fields(
            row["phone"] if phone is None else phone,
            row["email"] if email is None else email,
        )
        email_changed = (email is not None) and (clean_email.lower() != (row["email"] or "").lower())
        if email_changed and clean_email:
            dup = conn.execute(
                "SELECT 1 FROM users WHERE lower(email) = lower(?) AND id != ? AND anonymized_at IS NULL",
                (clean_email, user["id"]),
            ).fetchone()
            if dup is not None:
                raise ValueError("An account with this email address already exists.")
        verified_val = 0 if email_changed else int(row["email_verified"] or 0)
        email_notif = (
            (1 if email_notifications else 0)
            if email_notifications is not None
            else row["email_notifications"]
        )
        in_app_notif = (
            (1 if in_app_notifications else 0)
            if in_app_notifications is not None
            else row["in_app_notifications"]
        )
        conn.execute(
            """
            UPDATE users
            SET preferred_language = ?, phone = ?, email = ?, email_verified = ?,
                email_notifications = ?, in_app_notifications = ?
            WHERE id = ?
            """,
            (lang, clean_phone, clean_email, verified_val, email_notif, in_app_notif, user["id"]),
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()

    return _row_to_user(updated)


def verify_user_email(
    actor: dict | None,
    *,
    verified: bool = True,
    target_user_id: int | None = None,
) -> dict:
    """Verify (or unverify) the user's validated email address."""
    if not isinstance(actor, dict) or "id" not in actor:
        raise PermissionError("Authentication required.")
    uid = int(target_user_id) if target_user_id is not None else int(actor["id"])
    if uid != int(actor["id"]):
        require(actor, "manage_users")
    with closing(get_connection()) as conn, conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (uid,)).fetchone()
        if row is None or not row["is_active"]:
            raise ValueError("Target user not found or inactive.")
        if verified and not (row["email"] and _EMAIL_RE.match(row["email"])):
            raise ValueError("A valid email address must be saved before verification.")
        conn.execute("UPDATE users SET email_verified = ? WHERE id = ?", (1 if verified else 0, uid))
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (uid,)).fetchone()
    return _row_to_user(updated)


# ---------------------------------------------------------------------------
# Super Admin User Management API
# ---------------------------------------------------------------------------


def _bind_user_jurisdictions_in_conn(
    conn: sqlite3.Connection,
    user_id: int,
    role: str,
    *,
    district_id: int | None = None,
    mandal_id: int | None = None,
    urban_body_unit_id: int | None = None,
    town_village_ids: list[int] | None = None,
    assigned_by: int | None = None,
    now_str: str = "",
) -> None:
    """Sync `user_jurisdictions` cleanly according to the 5-tier unit model."""
    from core.locations import ensure_jurisdiction_unit_in_conn

    conn.execute("DELETE FROM user_jurisdictions WHERE user_id = ?", (int(user_id),))
    ts = now_str or _fmt_dt(_utc_now())

    if role == "super_admin" and district_id is not None:
        ju_id = ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(district_id))
        conn.execute(
            "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
            "VALUES (?, ?, 1, ?, ?)",
            (int(user_id), ju_id, assigned_by, ts),
        )
    elif role == "admin":
        if urban_body_unit_id is not None:
            ju = conn.execute(
                "SELECT id, unit_type, district_id FROM jurisdiction_units WHERE id = ? AND is_active = 1",
                (int(urban_body_unit_id),),
            ).fetchone()
            if ju is None or ju["unit_type"] not in ("urban_body", "mandal"):
                raise ValueError("Selected urban body / mandal jurisdiction unit does not exist.")
            if district_id is not None and ju["district_id"] != int(district_id):
                raise ValueError("Jurisdiction unit does not belong to the selected district.")
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), int(ju["id"]), assigned_by, ts),
            )
        elif mandal_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "mandal", mandal_id=int(mandal_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )
        elif district_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(district_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )
    elif role == "employee":
        clean_tvs = list(dict.fromkeys([int(tv) for tv in (town_village_ids or []) if tv is not None]))
        if clean_tvs:
            for idx, tv_id in enumerate(clean_tvs):
                ju_id = ensure_jurisdiction_unit_in_conn(conn, "town_village", town_village_id=tv_id)
                conn.execute(
                    "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (int(user_id), ju_id, 1 if idx == 0 else 0, assigned_by, ts),
                )
        elif mandal_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "mandal", mandal_id=int(mandal_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )


def create_user_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    role: str,
    department_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    district_ids: list[int] | None = None,
    department_ids: list[int] | None = None,
    phone: str = "",
    email: str = "",
    *,
    employee_id: str = "",
    urban_body_unit_id: int | None = None,
    town_village_ids: list[int] | None = None,
) -> dict:
    """
    Create a subordinate staff account strictly one tier below actor's role and within actor's jurisdiction:
      - state_head  -> super_admin (district)
      - super_admin -> admin (mandal or urban_body inside actor's district)
      - admin       -> employee (towns/villages + department inside actor's mandal)
    """
    require(actor, "manage_users")

    if role not in VALID_ROLES:
        raise ValueError(
            f"Invalid role '{role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}."
        )

    clean_username, clean_full_name = _validate_registration_inputs(username, full_name, password)
    clean_phone, clean_email = _validate_contact_fields(phone, email)
    clean_emp_id = sanitize_text(employee_id or "", max_length=40, field_name="Employee ID")
    pw_hash, salt = hash_password(password)

    all_dist_ids = list(dict.fromkeys([int(d) for d in (district_ids or []) if d is not None]))
    if district_id is not None and int(district_id) not in all_dist_ids:
        all_dist_ids.insert(0, int(district_id))
    primary_dist_id = all_dist_ids[0] if all_dist_ids else (
        int(actor["district_id"]) if actor and actor.get("district_id") is not None and actor.get("role") in ("super_admin", "admin") else None
    )
    eff_mandal_id = int(mandal_id) if mandal_id is not None else (
        int(actor["mandal_id"]) if actor and actor.get("mandal_id") is not None and actor.get("role") == "admin" else None
    )

    try:
        with closing(get_connection()) as conn, conn:
            resolved_dept_id = _validate_department_for_role(conn, role, department_id)
            for did in all_dist_ids:
                if conn.execute("SELECT 1 FROM districts WHERE id = ?", (did,)).fetchone() is None:
                    raise ValueError(f"District with id {did} does not exist.")
            if eff_mandal_id is not None:
                m_row = conn.execute("SELECT id, district_id FROM mandals WHERE id = ?", (eff_mandal_id,)).fetchone()
                if m_row is None:
                    raise ValueError("Selected mandal does not exist.")
                if primary_dist_id is None:
                    primary_dist_id = int(m_row["district_id"])
                elif int(m_row["district_id"]) != int(primary_dist_id):
                    raise ValueError("Selected mandal does not belong to the selected district.")
                if primary_dist_id not in all_dist_ids:
                    all_dist_ids.insert(0, int(primary_dist_id))

            _assert_actor_can_manage_target(
                conn,
                actor,
                role,
                target_district_id=primary_dist_id,
                target_mandal_id=eff_mandal_id,
            )

            cursor = conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role, department_id,
                     district_id, mandal_id, is_active, must_change_password, phone, email,
                     email_notifications, employee_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, 1, ?)
                """,
                (
                    clean_username,
                    clean_full_name,
                    pw_hash,
                    salt,
                    role,
                    resolved_dept_id,
                    primary_dist_id,
                    eff_mandal_id,
                    clean_phone,
                    clean_email,
                    clean_emp_id,
                ),
            )
            user_id = int(cursor.lastrowid)

            if role == "admin" and (all_dist_ids or primary_dist_id is not None):
                dists_for_aj = all_dist_ids or [int(primary_dist_id)]
                depts_scope = list(dict.fromkeys([int(x) for x in (department_ids or []) if x is not None]))
                if not depts_scope and department_id is not None:
                    depts_scope = [int(department_id)]
                for did in dists_for_aj:
                    if depts_scope:
                        for dep in depts_scope:
                            conn.execute(
                                "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                                "VALUES (?, ?, ?)",
                                (user_id, did, dep),
                            )
                    else:
                        conn.execute(
                            "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                            "VALUES (?, ?, NULL)",
                            (user_id, did),
                        )

            _bind_user_jurisdictions_in_conn(
                conn,
                user_id,
                role,
                district_id=primary_dist_id,
                mandal_id=eff_mandal_id,
                urban_body_unit_id=urban_body_unit_id,
                town_village_ids=town_village_ids,
                assigned_by=actor.get("id"),
            )
            _write_audit_log(
                conn,
                actor,
                "STAFF_CREATED",
                "user",
                target_id=str(user_id),
                old_value="",
                new_value=f"role={role},dist={primary_dist_id},mandal={eff_mandal_id}",
                reason=f"Created by {actor.get('username', '')}",
            )
            row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_id,)).fetchone()
            return _hydrate_user_in_conn(conn, row)
    except sqlite3.IntegrityError:
        raise ValueError(f"Username '{clean_username}' is already taken.")


def create_staff_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    role: str,
    department_id: int | None = None,
) -> dict:
    """Alias for create_user_account."""
    return create_user_account(actor, username, full_name, password, role, department_id=department_id)


def _insert_staff_notification_in_conn(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    target_role: str,
    title: str,
    message: str,
    event_type: str = "staff_vacancy",
    now_str: str = "",
) -> None:
    ts = now_str or _fmt_dt(_utc_now())
    conn.execute(
        """
        INSERT INTO notifications
            (user_id, target_role, type, channel, status, title, body, message, is_read, created_at)
        VALUES (?, ?, ?, 'in_app', 'sent', ?, ?, ?, 0, ?)
        """,
        (int(user_id), target_role, event_type, title, message, message, ts),
    )


def set_user_active(actor: dict | None, target_user_id: int, is_active: bool) -> dict:
    """
    Soft-deactivate or reactivate a subordinate account strictly one tier below actor.
    Nobody may deactivate themselves or the last active state_head.
    Deactivating an employee/admin returns open work to 'Awaiting Assignment', cascades
    vacancy alerts upward (employee -> admin -> super_admin -> state_head), and writes audit logs.
    """
    require(actor, "manage_users")
    now_str = _fmt_dt(_utc_now())

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")

        if target["id"] == actor.get("id"):
            raise ValueError("You cannot deactivate or modify your own active status.")

        if target["role"] == "state_head" and not is_active and target["is_active"]:
            if _count_other_active_state_heads(conn, target["id"]) == 0:
                raise ValueError("Cannot deactivate the last remaining active State Head.")

        # Enforce 1-tier downward rule & actor jurisdiction scope
        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn,
                actor,
                target["role"],
                target_district_id=target["district_id"],
                target_mandal_id=target["mandal_id"],
            )
        elif actor.get("role") != "state_head":
            raise PermissionError("Only State Head may suspend/reactivate citizen accounts directly.")

        old_state = "active" if target["is_active"] else "inactive"
        new_state = "active" if is_active else "inactive"
        conn.execute(
            "UPDATE users SET is_active = ? WHERE id = ?",
            (1 if is_active else 0, target_user_id),
        )
        if not is_active:
            revoke_all_user_sessions_in_conn(conn, target_user_id, now_str=now_str)
        _write_audit_log(
            conn,
            actor,
            "USER_ACTIVE_CHANGED",
            "user",
            target_id=str(target_user_id),
            old_value=old_state,
            new_value=new_state,
            reason=f"{target['role']} '{target['username']}' set {new_state} by {actor.get('username', '')}",
        )

        if not is_active and target["role"] == "employee":
            open_emp_rows = conn.execute(
                """
                SELECT id, status, district_id, mandal_id
                FROM complaints
                WHERE is_deleted = 0
                  AND assigned_to = ?
                  AND status NOT IN ('Resolved', 'Closed')
                """,
                (target_user_id,),
            ).fetchall()
            for cr in open_emp_rows:
                old_st = cr["status"]
                conn.execute(
                    """
                    UPDATE complaints
                    SET status = 'Awaiting Assignment',
                        assigned_to = NULL,
                        assigned_at = NULL,
                        accepted_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now_str, cr["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO complaint_updates
                        (complaint_id, employee_id, actor_label, field_name,
                         old_status, new_status, old_value, new_value, source, remark, created_at)
                    VALUES (?, ?, ?, 'status', ?, 'Awaiting Assignment', ?, 'Awaiting Assignment', 'staff_update', ?, ?)
                    """,
                    (
                        cr["id"],
                        actor["id"],
                        actor.get("username", ""),
                        old_st,
                        old_st,
                        f"Employee '{target['username']}' deactivated — returned to Awaiting Assignment",
                        now_str,
                    ),
                )
            supervisors = _find_next_active_supervisor_ids(
                conn,
                district_id=target["district_id"],
                mandal_id=target["mandal_id"],
                min_role="admin",
            )
            for sup in supervisors:
                _insert_staff_notification_in_conn(
                    conn,
                    user_id=sup["id"],
                    target_role=sup["role"],
                    title=f"Employee Deactivated & Vacancy Alert: {target['full_name']}",
                    message=(
                        f"Employee '{target['username']}' deactivated. "
                        f"{len(open_emp_rows)} open task(s) returned to Awaiting Assignment."
                    ),
                    now_str=now_str,
                )

        elif not is_active and target["role"] == "admin":
            j_rows = conn.execute(
                "SELECT district_id, department_id FROM admin_jurisdictions WHERE user_id = ?",
                (target_user_id,),
            ).fetchall()
            admin_dist_ids = list({jr["district_id"] for jr in j_rows})
            if target["district_id"] is not None and target["district_id"] not in admin_dist_ids:
                admin_dist_ids.append(target["district_id"])

            open_rows = []
            if target["mandal_id"] is not None:
                open_rows = conn.execute(
                    """
                    SELECT id, status, assigned_to, assigned_by, district_id
                    FROM complaints
                    WHERE is_deleted = 0
                      AND status NOT IN ('Resolved', 'Closed')
                      AND (
                            assigned_by = ?
                            OR (mandal_id = ? AND status IN ('Assigned', 'In Progress', 'Reopened'))
                      )
                    """,
                    (target_user_id, int(target["mandal_id"])),
                ).fetchall()
            elif admin_dist_ids:
                placeholders = ",".join("?" for _ in admin_dist_ids)
                open_rows = conn.execute(
                    f"""
                    SELECT id, status, assigned_to, assigned_by, district_id
                    FROM complaints
                    WHERE is_deleted = 0
                      AND status NOT IN ('Resolved', 'Closed')
                      AND (
                            assigned_by = ?
                            OR (district_id IN ({placeholders}) AND status IN ('Assigned', 'In Progress', 'Reopened'))
                      )
                    """,
                    (target_user_id, *admin_dist_ids),
                ).fetchall()
            else:
                open_rows = conn.execute(
                    """
                    SELECT id, status, assigned_to, assigned_by, district_id
                    FROM complaints
                    WHERE is_deleted = 0
                      AND status NOT IN ('Resolved', 'Closed')
                      AND assigned_by = ?
                    """,
                    (target_user_id,),
                ).fetchall()

            for cr in open_rows:
                old_st = cr["status"]
                conn.execute(
                    """
                    UPDATE complaints
                    SET status = 'Awaiting Assignment',
                        assigned_to = NULL,
                        assigned_by = NULL,
                        assigned_at = NULL,
                        accepted_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now_str, cr["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO complaint_updates
                        (complaint_id, employee_id, actor_label, field_name,
                         old_status, new_status, old_value, new_value, source, remark, created_at)
                    VALUES (?, ?, ?, 'status', ?, 'Awaiting Assignment', ?, 'Awaiting Assignment', 'staff_update', ?, ?)
                    """,
                    (
                        cr["id"],
                        actor["id"],
                        actor.get("username", ""),
                        old_st,
                        old_st,
                        f"Admin '{target['username']}' deactivated — returned to Awaiting Assignment",
                        now_str,
                    ),
                )
            supervisors = _find_next_active_supervisor_ids(
                conn,
                district_id=target["district_id"],
                min_role="super_admin",
            )
            for sup in supervisors:
                _insert_staff_notification_in_conn(
                    conn,
                    user_id=sup["id"],
                    target_role=sup["role"],
                    title=f"Mandal Admin Vacancy Alert: {target['full_name']}",
                    message=(
                        f"Mandal Admin '{target['username']}' deactivated. "
                        f"{len(open_rows)} complaint(s) returned to Awaiting Assignment."
                    ),
                    now_str=now_str,
                )

        elif not is_active and target["role"] == "super_admin":
            supervisors = _find_next_active_supervisor_ids(conn, min_role="state_head")
            for sup in supervisors:
                _insert_staff_notification_in_conn(
                    conn,
                    user_id=sup["id"],
                    target_role=sup["role"],
                    title=f"District Super Admin Vacancy Alert: {target['full_name']}",
                    message=(
                        f"District Super Admin '{target['username']}' (district_id={target['district_id']}) "
                        "has been deactivated. Invite a replacement District Super Admin."
                    ),
                    now_str=now_str,
                )

        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def change_user_role(
    actor: dict | None,
    target_user_id: int,
    new_role: str,
    department_id: int | None = None,
) -> dict:
    """
    Change a user's role strictly respecting 5-tier downward authority,
    protecting self and the last active State Head.
    """
    require(actor, "manage_users")

    if new_role not in VALID_ROLES:
        raise ValueError(
            f"Invalid role '{new_role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}."
        )

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")

        if target["id"] == actor.get("id"):
            raise ValueError("You cannot demote or change your own account role.")

        if (
            target["role"] == "state_head"
            and target["is_active"]
            and new_role != "state_head"
            and _count_other_active_state_heads(conn, target["id"]) == 0
        ):
            raise ValueError("Cannot demote the last remaining active State Head.")

        actor_rank = ROLE_RANK.get(actor.get("role", ""), 0)
        if ROLE_RANK.get(target["role"], 0) >= actor_rank or ROLE_RANK.get(new_role, 0) >= actor_rank:
            raise PermissionError("You can only manage accounts strictly below your own role tier.")

        _assert_actor_can_manage_target(
            conn,
            actor,
            new_role,
            target_district_id=target["district_id"],
            target_mandal_id=target["mandal_id"],
        )

        effective_dept_id = department_id if department_id is not None else target["department_id"]
        resolved_dept_id = _validate_department_for_role(conn, new_role, effective_dept_id)

        conn.execute(
            "UPDATE users SET role = ?, department_id = ? WHERE id = ?",
            (new_role, resolved_dept_id, target_user_id),
        )
        _write_audit_log(
            conn,
            actor,
            "ROLE_CHANGED",
            "user",
            target_id=str(target_user_id),
            old_value=target["role"],
            new_value=new_role,
            reason=f"Role updated by {actor.get('username', '')}",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def set_user_department(actor: dict | None, target_user_id: int, department_id: int | None) -> dict:
    """Assign or update a subordinate employee's department within actor's jurisdiction."""
    require(actor, "manage_users")

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        _assert_actor_can_manage_target(
            conn,
            actor,
            target["role"],
            target_district_id=target["district_id"],
            target_mandal_id=target["mandal_id"],
        )

        resolved_dept_id = _validate_department_for_role(conn, target["role"], department_id)
        conn.execute(
            "UPDATE users SET department_id = ? WHERE id = ?",
            (resolved_dept_id, target_user_id),
        )
        _write_audit_log(
            conn,
            actor,
            "USER_DEPT_UPDATED",
            "user",
            target_id=str(target_user_id),
            old_value=str(target["department_id"]),
            new_value=str(resolved_dept_id),
            reason="Department updated",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def reset_user_password(actor: dict | None, target_user_id: int) -> str:
    """Generate a temporary password for a direct subordinate (1 tier down within scope)."""
    require(actor, "manage_users")

    temp_password = generate_temp_password(12)
    pw_hash, salt = hash_password(temp_password)

    with closing(get_connection()) as conn, conn:
        target = conn.execute(
            "SELECT id, username, role, district_id, mandal_id FROM users WHERE id = ?",
            (target_user_id,),
        ).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn,
                actor,
                target["role"],
                target_district_id=target["district_id"],
                target_mandal_id=target["mandal_id"],
            )
        elif actor.get("role") != "state_head":
            raise PermissionError("Only State Head may force password reset for citizen accounts.")

        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 1, "
            "failed_login_attempts = 0, locked_until = NULL WHERE id = ?",
            (pw_hash, salt, target_user_id),
        )
        conn.execute("DELETE FROM login_attempts WHERE username = ?", (target["username"],))
        _write_audit_log(
            conn,
            actor,
            "FORCE_PASSWORD_RESET",
            "user",
            target_id=str(target_user_id),
            old_value="",
            new_value="must_change_password=1",
            reason=f"Temporary password issued by {actor.get('username', '')}",
        )

    return temp_password


def get_user_jurisdictions(user_id: int) -> list[dict]:
    """Return admin_jurisdictions rows joined with district and optional department names."""
    with closing(get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT aj.id, aj.user_id, aj.district_id, dist.name AS district_name,
                   aj.department_id, dep.name AS department_name
            FROM admin_jurisdictions aj
            JOIN districts dist ON dist.id = aj.district_id
            LEFT JOIN departments dep ON dep.id = aj.department_id
            WHERE aj.user_id = ?
            ORDER BY dist.name, dep.name
            """,
            (int(user_id),),
        ).fetchall()
        if not rows:
            u = conn.execute(
                """
                SELECT u.district_id, dist.name AS district_name
                FROM users u
                LEFT JOIN districts dist ON dist.id = u.district_id
                WHERE u.id = ? AND u.district_id IS NOT NULL
                """,
                (int(user_id),),
            ).fetchone()
            if u:
                return [{
                    "id": None,
                    "user_id": int(user_id),
                    "district_id": u["district_id"],
                    "district_name": u["district_name"],
                    "department_id": None,
                    "department_name": None,
                }]
    return [dict(r) for r in rows]


def create_admin_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    district_ids: list[int],
    department_ids: list[int] | None = None,
    phone: str = "",
    email: str = "",
) -> dict:
    """Create a district-scoped Admin account (super_admin only)."""
    require(actor, "manage_admins")
    if not district_ids:
        raise ValueError("Select at least one district for the Admin account.")
    return create_user_account(
        actor,
        username,
        full_name,
        password,
        role="admin",
        district_ids=district_ids,
        department_ids=department_ids,
        phone=phone,
        email=email,
    )


def update_admin_jurisdiction(
    actor: dict | None,
    admin_user_id: int,
    district_ids: list[int],
    department_ids: list[int] | None = None,
) -> dict:
    """Replace an admin's district & optional department jurisdiction (super_admin only)."""
    require(actor, "manage_admins")
    clean_dists = list(dict.fromkeys([int(d) for d in (district_ids or []) if d is not None]))
    if not clean_dists:
        raise ValueError("An Admin must be assigned at least one district.")
    clean_depts = list(dict.fromkeys([int(x) for x in (department_ids or []) if x is not None]))

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT id, role, district_id, mandal_id FROM users WHERE id = ?", (int(admin_user_id),)).fetchone()
        if target is None or target["role"] != "admin":
            raise ValueError("Target account must be an Admin user.")
        for did in clean_dists:
            if conn.execute("SELECT 1 FROM districts WHERE id = ?", (did,)).fetchone() is None:
                raise ValueError(f"District {did} does not exist.")
            _assert_actor_can_manage_target(conn, actor, "admin", target_district_id=did)

        conn.execute("UPDATE users SET district_id = ? WHERE id = ?", (clean_dists[0], int(admin_user_id)))
        conn.execute("DELETE FROM admin_jurisdictions WHERE user_id = ?", (int(admin_user_id),))
        for did in clean_dists:
            if clean_depts:
                for dep in clean_depts:
                    conn.execute(
                        "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                        "VALUES (?, ?, ?)",
                        (int(admin_user_id), did, dep),
                    )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                    "VALUES (?, ?, NULL)",
                    (int(admin_user_id), did),
                )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(admin_user_id),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def set_user_jurisdiction(
    actor: dict | None,
    target_user_id: int,
    district_id: int | None,
    mandal_id: int | None = None,
    *,
    town_village_ids: list[int] | None = None,
    urban_body_unit_id: int | None = None,
) -> dict:
    """Set district/mandal/village jurisdiction for a subordinate account within actor's scope."""
    require(actor, "manage_users")
    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT id, role, district_id, mandal_id FROM users WHERE id = ?", (int(target_user_id),)).fetchone()
        if target is None:
            raise ValueError("User not found.")
        eff_dist = int(district_id) if district_id is not None else target["district_id"]
        eff_mandal = int(mandal_id) if mandal_id is not None else None
        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn,
                actor,
                target["role"],
                target_district_id=eff_dist,
                target_mandal_id=eff_mandal,
            )
        if district_id is not None:
            if conn.execute("SELECT 1 FROM districts WHERE id = ?", (int(district_id),)).fetchone() is None:
                raise ValueError("Selected district does not exist.")
        if mandal_id is not None:
            if conn.execute("SELECT 1 FROM mandals WHERE id = ?", (int(mandal_id),)).fetchone() is None:
                raise ValueError("Selected mandal does not exist.")
        conn.execute(
            "UPDATE users SET district_id = ?, mandal_id = ?, needs_jurisdiction = 0 WHERE id = ?",
            (int(district_id) if district_id is not None else None, int(mandal_id) if mandal_id is not None else None, int(target_user_id)),
        )
        if target["role"] == "admin" and district_id is not None:
            conn.execute("DELETE FROM admin_jurisdictions WHERE user_id = ?", (int(target_user_id),))
            conn.execute(
                "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
                (int(target_user_id), int(district_id)),
            )
        _bind_user_jurisdictions_in_conn(
            conn,
            int(target_user_id),
            target["role"],
            district_id=int(district_id) if district_id is not None else None,
            mandal_id=int(mandal_id) if mandal_id is not None else None,
            urban_body_unit_id=urban_body_unit_id,
            town_village_ids=town_village_ids,
            assigned_by=actor.get("id"),
        )
        _write_audit_log(
            conn,
            actor,
            "JURISDICTION_UPDATED",
            "user",
            target_id=str(target_user_id),
            old_value=f"dist={target['district_id']},mandal={target['mandal_id']}",
            new_value=f"dist={district_id},mandal={mandal_id},villages={len(town_village_ids or [])}",
            reason="Jurisdiction updated",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(target_user_id),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def reassign_district_to_admin(
    actor: dict | None,
    district_id: int,
    target_admin_id: int,
    from_admin_id: int | None = None,
) -> dict:
    """Assign district jurisdiction to target_admin_id (and optionally remove from from_admin_id)."""
    require(actor, "manage_admins")
    with closing(get_connection()) as conn, conn:
        if conn.execute("SELECT 1 FROM districts WHERE id = ?", (int(district_id),)).fetchone() is None:
            raise ValueError("Selected district does not exist.")
        adm = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (int(target_admin_id),)).fetchone()
        if adm is None or adm["role"] != "admin" or not adm["is_active"]:
            raise ValueError("Target user must be an active Admin.")

        conn.execute(
            "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
            (int(target_admin_id), int(district_id)),
        )
        conn.execute(
            "UPDATE users SET district_id = COALESCE(district_id, ?) WHERE id = ?",
            (int(district_id), int(target_admin_id)),
        )
        if from_admin_id is not None and int(from_admin_id) != int(target_admin_id):
            conn.execute(
                "DELETE FROM admin_jurisdictions WHERE user_id = ? AND district_id = ?",
                (int(from_admin_id), int(district_id)),
            )
            remaining = conn.execute(
                "SELECT district_id FROM admin_jurisdictions WHERE user_id = ? ORDER BY id LIMIT 1",
                (int(from_admin_id),),
            ).fetchone()
            conn.execute(
                "UPDATE users SET district_id = ? WHERE id = ?",
                (remaining["district_id"] if remaining else None, int(from_admin_id)),
            )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(target_admin_id),)).fetchone()
    return _row_to_user(updated)


def get_all_users(actor: dict | None) -> list[dict]:
    """
    Return accounts visible within actor's tier and jurisdiction (no password fields):
      - state_head: all accounts statewide
      - super_admin: admin & employee accounts inside actor's district
      - admin: employee accounts inside actor's mandal (or district if mandal unset)
    """
    require(actor, "manage_users")
    role = actor.get("role")
    clauses = ["1=1"]
    params: list = []

    if role == "super_admin":
        a_dist = actor.get("district_id")
        if a_dist is not None:
            clauses.append("u.role IN ('admin', 'employee') AND u.district_id = ?")
            params.append(int(a_dist))
        else:
            clauses.append("u.role IN ('admin', 'employee')")
    elif role == "admin":
        a_mandal = actor.get("mandal_id")
        a_dist = actor.get("district_id")
        if a_mandal is not None:
            clauses.append("u.role = 'employee' AND u.mandal_id = ?")
            params.append(int(a_mandal))
        elif a_dist is not None:
            clauses.append("u.role = 'employee' AND u.district_id = ?")
            params.append(int(a_dist))
        else:
            clauses.append("u.role = 'employee'")

    with closing(get_connection()) as conn:
        rows = conn.execute(
            _USER_SELECT + f" WHERE {' AND '.join(clauses)} ORDER BY u.id",
            tuple(params),
        ).fetchall()
        j_rows = conn.execute(
            """
            SELECT aj.user_id, dist.name AS district_name, dep.name AS department_name
            FROM admin_jurisdictions aj
            JOIN districts dist ON dist.id = aj.district_id
            LEFT JOIN departments dep ON dep.id = aj.department_id
            """
        ).fetchall()
        uj_rows = conn.execute(
            """
            SELECT uj.user_id, ju.id AS unit_id, ju.unit_type, ju.name AS unit_name,
                   ju.town_village_id
            FROM user_jurisdictions uj
            JOIN jurisdiction_units ju ON ju.id = uj.jurisdiction_unit_id
            WHERE ju.is_active = 1
            """
        ).fetchall()

    j_map: dict[int, list[str]] = {}
    for jr in j_rows:
        lbl = jr["district_name"] + (f" ({jr['department_name']})" if jr["department_name"] else "")
        j_map.setdefault(jr["user_id"], []).append(lbl)

    uj_map: dict[int, list[dict]] = {}
    for ur in uj_rows:
        uj_map.setdefault(ur["user_id"], []).append(dict(ur))

    return [
        {
            "id":                   row["id"],
            "username":             row["username"],
            "full_name":            row["full_name"],
            "role":                 row["role"],
            "department_id":        row["department_id"],
            "department":           row["department_name"],
            "district_id":          row["district_id"],
            "district":             row["district_name"],
            "mandal_id":            row["mandal_id"],
            "mandal":               row["mandal_name"],
            "employee_id":          row["employee_id"] if "employee_id" in row.keys() else "",
            "needs_jurisdiction":   bool(row["needs_jurisdiction"]) if "needs_jurisdiction" in row.keys() else False,
            "mobile_verified":      bool(row["mobile_verified"]) if "mobile_verified" in row.keys() else False,
            "jurisdiction_units":   uj_map.get(row["id"], []),
            "jurisdiction_unit_ids": [int(u["unit_id"]) for u in uj_map.get(row["id"], [])],
            "town_village_ids":     [int(u["town_village_id"]) for u in uj_map.get(row["id"], []) if u.get("town_village_id") is not None],
            "jurisdictions":        ", ".join(j_map.get(row["id"], [])),
            "is_active":            bool(row["is_active"]),
            "must_change_password": bool(row["must_change_password"]),
            "preferred_language":   row["preferred_language"],
            "phone":                row["phone"],
            "email":                row["email"],
            "email_verified":       bool(row["email_verified"]),
            "email_notifications":  bool(row["email_notifications"]),
            "in_app_notifications": bool(row["in_app_notifications"]),
            "confirmed_spam_count": int(row["confirmed_spam_count"] or 0),
            "spam_blocked_until":   row["spam_blocked_until"],
            "created_at":           row["created_at"],
        }
        for row in rows
    ]


def request_password_reset(
    identifier_or_email: str,
    *,
    now: datetime | None = None,
    smtp_sender=None,
) -> str:
    """
    Request a 15-minute single-use password reset code for a citizen account (hashed in DB,
    rate-limited per identifier). Always returns the SAME generic confirmation message
    regardless of whether the account exists or not.
    """
    import secrets
    from core.config import get_env_int

    clean_id = sanitize_text(identifier_or_email or "", max_length=120, field_name="Account identifier").strip()
    generic_msg = (
        "If an active citizen account matching that username or verified email exists, "
        "a one-time password reset code (valid for 15 minutes) has been sent."
    )
    if not clean_id:
        raise ValueError("Please enter your username or email address.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    limit_per_hr = get_env_int("CGS_RESET_RATE_LIMIT_PER_HOUR", 5)
    ttl_mins = get_env_int("CGS_RESET_CODE_TTL_MINUTES", 15)
    key = clean_id.lower()

    with closing(get_connection()) as conn, conn:
        rl = conn.execute(
            "SELECT attempt_count, window_start FROM password_reset_rate_limits WHERE identifier = ?",
            (key,),
        ).fetchone()
        if rl:
            win_dt = _parse_dt(rl["window_start"]) or now_dt
            if (now_dt - win_dt).total_seconds() < 3600:
                if int(rl["attempt_count"]) >= limit_per_hr:
                    raise ValueError("Too many password reset requests. Please try again in an hour.")
                conn.execute(
                    "UPDATE password_reset_rate_limits SET attempt_count = attempt_count + 1 WHERE identifier = ?",
                    (key,),
                )
            else:
                conn.execute(
                    "UPDATE password_reset_rate_limits SET attempt_count = 1, window_start = ? WHERE identifier = ?",
                    (now_str, key),
                )
        else:
            conn.execute(
                "INSERT INTO password_reset_rate_limits (identifier, attempt_count, window_start) VALUES (?, 1, ?)",
                (key, now_str),
            )

        user_row = conn.execute(
            """
            SELECT id, username, role, email, email_verified, is_active
            FROM users
            WHERE is_active = 1
              AND (lower(username) = ? OR (email != '' AND lower(email) = ?))
            ORDER BY id ASC LIMIT 1
            """,
            (key, key),
        ).fetchone()

        if user_row is not None and user_row["email"]:
            code = f"{secrets.randbelow(900000) + 100000:06d}"
            c_hash, c_salt = hash_password(code)
            exp_str = _fmt_dt(now_dt + timedelta(minutes=ttl_mins))
            # Invalidate prior unused codes for cleanliness
            conn.execute(
                "UPDATE password_reset_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                (now_str, user_row["id"]),
            )
            conn.execute(
                """
                INSERT INTO password_reset_codes (user_id, email, code_hash, code_salt, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_row["id"], user_row["email"], c_hash, c_salt, exp_str, now_str),
            )
        else:
            code = ""
            user_row = None

    if user_row is not None and code:
        try:
            from notifications.service import _send_via_smtp
            sender = smtp_sender or _send_via_smtp
            sender(
                user_row["email"],
                "Password Reset Code - Citizen Grievance Portal",
                f"Your one-time password reset code is: {code}\n"
                f"This code expires in {ttl_mins} minutes and can only be used once.",
            )
        except Exception:
            pass

    return generic_msg


def confirm_password_reset(
    identifier_or_email: str,
    code: str,
    new_password: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Validate single-use unexpired OTP reset code and update the user's password."""
    clean_id = sanitize_text(identifier_or_email or "", max_length=120, field_name="Account identifier").strip().lower()
    clean_code = sanitize_text(code or "", max_length=20, field_name="Reset code").strip()
    if len(new_password or "") < 8:
        raise ValueError("New password must be at least 8 characters long.")
    if not clean_id or not clean_code:
        raise ValueError("Account identifier and reset code are required.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(get_connection()) as conn, conn:
        user_row = conn.execute(
            """
            SELECT id, username FROM users
            WHERE is_active = 1
              AND (lower(username) = ? OR (email != '' AND lower(email) = ?))
            ORDER BY id ASC LIMIT 1
            """,
            (clean_id, clean_id),
        ).fetchone()
        if user_row is None:
            raise ValueError("Invalid or expired password reset code.")

        codes = conn.execute(
            """
            SELECT id, code_hash, code_salt, expires_at
            FROM password_reset_codes
            WHERE user_id = ? AND used_at IS NULL
            ORDER BY id DESC LIMIT 5
            """,
            (user_row["id"],),
        ).fetchall()

        matched_id = None
        for cr in codes:
            exp_dt = _parse_dt(cr["expires_at"])
            if exp_dt is None or now_dt > exp_dt:
                continue
            if verify_password(clean_code, cr["code_hash"], cr["code_salt"]):
                matched_id = cr["id"]
                break

        if matched_id is None:
            raise ValueError("Invalid or expired password reset code.")

        pw_hash, pw_salt = hash_password(new_password)
        conn.execute(
            "UPDATE password_reset_codes SET used_at = ? WHERE id = ?",
            (now_str, matched_id),
        )
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 0 WHERE id = ?",
            (pw_hash, pw_salt, user_row["id"]),
        )
        revoke_all_user_sessions_in_conn(conn, user_row["id"], now_str=now_str)
        _clear_failed_attempts(conn, user_row["username"])
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_row["id"],)).fetchone()
    return _row_to_user(updated)


# ---------------------------------------------------------------------------
# Phase 0 Master Spec: One-Time Invite / Production Setup Tokens (No Default Passwords)
# ---------------------------------------------------------------------------


def _derive_unique_username(conn: sqlite3.Connection, email: str, preferred: str | None = None) -> str:
    """Derive a valid unique username from a preferred handle or email local part."""
    raw_base = (preferred or email.split("@", 1)[0] or "staff_user").strip().lower()
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in raw_base).strip("_")
    if len(cleaned) < 3:
        cleaned = f"user_{cleaned or 'staff'}"
    base = cleaned[:40]
    candidate = base
    suffix = 1
    while conn.execute("SELECT 1 FROM users WHERE lower(username) = ?", (candidate.lower(),)).fetchone() is not None:
        candidate = f"{base[:34]}_{suffix}"
        suffix += 1
    return candidate


def _deliver_setup_link(
    email: str,
    full_name: str,
    role: str,
    setup_url: str,
    ttl_hours: int,
    *,
    smtp_sender=None,
) -> str:
    """Send setup link via SMTP in live mode, or avoid logging secrets while returning delivery mode."""
    smtp_mode = get_env_str("SMTP_MODE", "console").strip().lower() or "console"
    subject = "Account Setup Link - Citizen Grievance Portal"
    body = (
        f"Hello {full_name},\n\n"
        f"An account with role '{role}' has been created for you on Citizen Grievance Portal.\n"
        f"Complete your password setup using this one-time link (expires in {ttl_hours} hours):\n\n"
        f"{setup_url}\n\n"
        "This link can only be used once. If you did not expect this invitation, please ignore this email."
    )
    if smtp_sender is not None:
        smtp_sender(email, subject, body)
        return "smtp"
    if smtp_mode != "console":
        from notifications.service import _send_via_smtp

        _send_via_smtp(email, subject, body)
        return "smtp"
    return "console"


def create_setup_invite(
    email: str,
    full_name: str,
    role: str = "state_head",
    *,
    username: str | None = None,
    phone: str = "",
    department_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    ttl_hours: int = 48,
    purpose: str = "account_setup",
    base_url: str | None = None,
    now: datetime | None = None,
    smtp_sender=None,
) -> dict:
    """
    Create or refresh an unactivated staff/state_head account with a cryptographic
    single-use hashed setup token in `invite_tokens`. Never assigns a default password
    and never logs tokens/links in live mode.
    """
    import secrets

    clean_phone, clean_email = _validate_contact_fields(phone, email)
    clean_email = clean_email.lower()
    if not clean_email or not _EMAIL_RE.match(clean_email):
        raise ValueError("A valid official email address is required.")

    clean_full_name = sanitize_text(full_name or "", max_length=100, field_name="Full name")
    if len(clean_full_name) < 2:
        raise ValueError("Full name must be at least 2 characters long.")

    allowed_roles = ("state_head", "super_admin", "admin", "employee")
    if role not in allowed_roles:
        raise ValueError(f"Invite role must be one of: {', '.join(allowed_roles)}.")

    if int(ttl_hours) < 1 or int(ttl_hours) > 168:
        raise ValueError("Invite expiry must be between 1 and 168 hours.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    exp_str = _fmt_dt(now_dt + timedelta(hours=int(ttl_hours)))

    # Unusable cryptographic placeholder hash until invite is redeemed
    unusable_secret = secrets.token_urlsafe(36)
    pw_hash, pw_salt = hash_password(unusable_secret)
    raw_token = secrets.token_urlsafe(32)
    tok_hash, tok_salt = hash_password(raw_token)

    with closing(get_connection()) as conn, conn:
        existing = conn.execute(
            "SELECT id, username, role, is_active, email_verified FROM users WHERE lower(email) = ?",
            (clean_email,),
        ).fetchone()
        if existing is not None:
            if existing["is_active"] and existing["email_verified"]:
                raise ValueError("An active verified account already exists for that email.")
            user_id = int(existing["id"])
            resolved_username = existing["username"]
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, role = ?, password_hash = ?, salt = ?,
                    department_id = ?, district_id = ?, mandal_id = ?,
                    phone = COALESCE(NULLIF(?, ''), phone),
                    is_active = 0, email_verified = 0, must_change_password = 1
                WHERE id = ?
                """,
                (
                    clean_full_name,
                    role,
                    pw_hash,
                    pw_salt,
                    department_id,
                    district_id,
                    mandal_id,
                    clean_phone,
                    user_id,
                ),
            )
        else:
            resolved_username = _derive_unique_username(conn, clean_email, preferred=username)
            cur = conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role,
                     department_id, district_id, mandal_id,
                     is_active, must_change_password, preferred_language,
                     phone, email, email_verified, email_notifications, in_app_notifications)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 1, 'en', ?, ?, 0, 1, 1)
                """,
                (
                    resolved_username,
                    clean_full_name,
                    pw_hash,
                    pw_salt,
                    role,
                    department_id,
                    district_id,
                    mandal_id,
                    clean_phone,
                    clean_email,
                ),
            )
            user_id = int(cur.lastrowid)

        conn.execute(
            "UPDATE invite_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now_str, user_id),
        )
        conn.execute(
            """
            INSERT INTO invite_tokens
                (user_id, email, token_hash, token_salt, purpose, expires_at, used_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (user_id, clean_email, tok_hash, tok_salt, purpose, exp_str, now_str),
        )

    app_base = (base_url or get_env_str("APP_BASE_URL", "") or get_env_str("PUBLIC_BASE_URL", "http://localhost:8501")).rstrip("/")
    setup_url = f"{app_base}/?setup_token={raw_token}"
    delivery_mode = _deliver_setup_link(
        clean_email,
        clean_full_name,
        role,
        setup_url,
        int(ttl_hours),
        smtp_sender=smtp_sender,
    )
    return {
        "user_id": user_id,
        "username": resolved_username,
        "full_name": clean_full_name,
        "email": clean_email,
        "role": role,
        "expires_at": exp_str,
        "delivery_mode": delivery_mode,
        "token": raw_token if (delivery_mode == "console" or smtp_sender is not None) else "",
        "setup_url": setup_url if (delivery_mode == "console" or smtp_sender is not None) else "",
    }


def _match_invite_row(conn: sqlite3.Connection, clean_token: str) -> sqlite3.Row | None:
    rows = conn.execute(
        """
        SELECT it.id, it.user_id, it.email, it.token_hash, it.token_salt,
               it.purpose, it.expires_at, it.used_at, it.created_at,
               u.username, u.full_name, u.role
        FROM invite_tokens it
        JOIN users u ON u.id = it.user_id
        WHERE it.used_at IS NULL
        ORDER BY it.id DESC
        LIMIT 50
        """
    ).fetchall()
    for row in rows:
        if verify_password(clean_token, row["token_hash"], row["token_salt"]):
            return row
    return None


def get_invite_token_info(token: str, *, now: datetime | None = None) -> dict | None:
    """Inspect a setup/invite token without consuming it; returns metadata or None if invalid/expired."""
    clean_token = (token or "").strip()
    if len(clean_token) < 16 or len(clean_token) > 256:
        return None
    now_dt = _utc_now(now)
    with closing(get_connection()) as conn:
        row = _match_invite_row(conn, clean_token)
    if row is None:
        return None
    exp_dt = _parse_dt(row["expires_at"])
    if exp_dt is None or exp_dt <= now_dt:
        return None
    return {
        "user_id": int(row["user_id"]),
        "username": row["username"],
        "full_name": row["full_name"],
        "email": row["email"],
        "role": row["role"],
        "purpose": row["purpose"],
        "expires_at": row["expires_at"],
    }


def redeem_invite_token(
    token: str,
    new_password: str,
    *,
    full_name: str | None = None,
    username: str | None = None,
    now: datetime | None = None,
) -> dict:
    """
    Validate a single-use 48-hour setup/invite token, set the account password,
    mark email_verified=1 & is_active=1, and consume the token atomically.
    """
    clean_token = (token or "").strip()
    if len(clean_token) < 16 or len(clean_token) > 256:
        raise ValueError("Invalid or already used setup link.")
    if not isinstance(new_password, str) or len(new_password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(new_password) > 128:
        raise ValueError("Password must not exceed 128 characters.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(get_connection()) as conn, conn:
        row = _match_invite_row(conn, clean_token)
        if row is None:
            raise ValueError("Invalid or already used setup link.")
        exp_dt = _parse_dt(row["expires_at"])
        if exp_dt is None or exp_dt <= now_dt:
            raise ValueError("This setup link has expired. Please request a new setup link.")

        target_username = row["username"]
        if username is not None and username.strip():
            clean_un = sanitize_text(username, max_length=50, field_name="Username")
            if len(clean_un) < 3 or not _USERNAME_RE.match(clean_un):
                raise ValueError("Username must be at least 3 characters (letters, digits, underscores).")
            conflict = conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = ? AND id != ?",
                (clean_un.lower(), row["user_id"]),
            ).fetchone()
            if conflict is not None:
                raise ValueError(f"Username '{clean_un}' is already taken.")
            target_username = clean_un

        target_name = row["full_name"]
        if full_name is not None and full_name.strip():
            clean_fn = sanitize_text(full_name, max_length=100, field_name="Full name")
            if len(clean_fn) < 2:
                raise ValueError("Full name must be at least 2 characters long.")
            target_name = clean_fn

        new_hash, new_salt = hash_password(new_password)
        conn.execute(
            "UPDATE invite_tokens SET used_at = ? WHERE id = ?",
            (now_str, row["id"]),
        )
        conn.execute(
            """
            UPDATE users
            SET username = ?, full_name = ?, password_hash = ?, salt = ?,
                is_active = 1, email_verified = 1, must_change_password = 0
            WHERE id = ?
            """,
            (target_username, target_name, new_hash, new_salt, row["user_id"]),
        )
        _clear_failed_attempts(conn, target_username)
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (row["user_id"],)).fetchone()
        _write_audit_log(
            conn,
            {"id": row["user_id"], "username": target_username},
            "INVITE_REDEEMED",
            "user",
            target_id=str(row["user_id"]),
            old_value="pending_invite",
            new_value=f"active:{row['role']}",
            reason="One-time setup link redeemed",
        )
        return _hydrate_user_in_conn(conn, updated)


def invite_staff_member(
    actor: dict | None,
    *,
    email: str,
    full_name: str,
    phone: str = "",
    employee_id: str = "",
    role: str | None = None,
    department_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    urban_body_unit_id: int | None = None,
    town_village_ids: list[int] | None = None,
    username: str | None = None,
    ttl_hours: int = 48,
    base_url: str | None = None,
    smtp_sender=None,
) -> dict:
    """
    Phase 1 hierarchical staff invitation workflow (strictly 1 tier down, within actor's jurisdiction):
      - state_head  -> invites super_admin (requires district_id)
      - super_admin -> invites admin (inside actor's district; mandal_id OR urban_body_unit_id)
      - admin       -> invites employee (inside actor's mandal; requires department_id + 1+ town/village if available)
    Optional CGS_STAFF_EMAIL_DOMAINS comma-separated domain allowlist is enforced when set.
    """
    require(actor, "manage_users")
    actor_role = actor.get("role", "")
    expected_child = ALLOWED_CHILD_ROLE.get(actor_role)
    if not expected_child:
        raise PermissionError("Your role cannot invite subordinate staff accounts.")
    target_role = role or expected_child
    if target_role != expected_child:
        raise PermissionError(
            f"Role '{actor_role}' can only invite '{expected_child}', never '{target_role}'."
        )

    clean_phone, clean_email = _validate_contact_fields(phone, email)
    clean_email = clean_email.lower()
    if not clean_email or not _EMAIL_RE.match(clean_email):
        raise ValueError("A valid official email address is required.")

    allowed_domains = [
        d.strip().lower().lstrip("@")
        for d in get_env_str("CGS_STAFF_EMAIL_DOMAINS", "").split(",")
        if d.strip()
    ]
    if allowed_domains:
        domain = clean_email.split("@", 1)[1].lower()
        if domain not in allowed_domains:
            raise ValueError(
                f"Official email domain '@{domain}' is not in allowed domains: {', '.join(allowed_domains)}."
            )

    clean_emp_id = sanitize_text(employee_id or "", max_length=40, field_name="Employee ID")

    eff_dist_id = int(district_id) if district_id is not None else (
        int(actor["district_id"]) if actor.get("district_id") is not None and actor_role in ("super_admin", "admin") else None
    )
    eff_mandal_id = int(mandal_id) if mandal_id is not None else (
        int(actor["mandal_id"]) if actor.get("mandal_id") is not None and actor_role == "admin" else None
    )
    clean_tvs = list(dict.fromkeys([int(tv) for tv in (town_village_ids or []) if tv is not None]))

    with closing(get_connection()) as conn:
        _assert_actor_can_manage_target(
            conn,
            actor,
            target_role,
            target_district_id=eff_dist_id,
            target_mandal_id=eff_mandal_id,
        )
        if target_role == "super_admin":
            if eff_dist_id is None or conn.execute("SELECT 1 FROM districts WHERE id = ?", (eff_dist_id,)).fetchone() is None:
                raise ValueError("A valid district is required when inviting a District Super Admin.")
        elif target_role == "admin":
            if eff_dist_id is None:
                raise ValueError("A valid district is required for Mandal / Urban Admin.")
            if urban_body_unit_id is not None:
                ju = conn.execute(
                    "SELECT id, district_id, mandal_id, unit_type FROM jurisdiction_units WHERE id = ? AND is_active = 1",
                    (int(urban_body_unit_id),),
                ).fetchone()
                if ju is None or ju["unit_type"] not in ("urban_body", "mandal") or int(ju["district_id"]) != int(eff_dist_id):
                    raise ValueError("Selected Urban Body / Mandal unit is outside your district.")
            elif eff_mandal_id is not None:
                m_row = conn.execute("SELECT district_id FROM mandals WHERE id = ?", (eff_mandal_id,)).fetchone()
                if m_row is None or int(m_row["district_id"]) != int(eff_dist_id):
                    raise ValueError("Selected mandal does not belong to your district.")
            else:
                raise ValueError("Select a Mandal or Urban Body unit for the Admin account.")
        elif target_role == "employee":
            _validate_department_for_role(conn, "employee", department_id)
            if eff_mandal_id is not None:
                m_row = conn.execute("SELECT district_id FROM mandals WHERE id = ?", (eff_mandal_id,)).fetchone()
                if m_row is None:
                    raise ValueError("Selected mandal does not exist.")
                if eff_dist_id is None:
                    eff_dist_id = int(m_row["district_id"])
                if clean_tvs:
                    for tv_id in clean_tvs:
                        tv = conn.execute(
                            "SELECT id, mandal_id FROM towns_villages WHERE id = ?",
                            (tv_id,),
                        ).fetchone()
                        if tv is None or int(tv["mandal_id"]) != int(eff_mandal_id):
                            raise ValueError("Every assigned village/town must belong to your mandal.")
                else:
                    has_tvs = conn.execute(
                        "SELECT 1 FROM towns_villages WHERE mandal_id = ? AND is_active = 1 LIMIT 1",
                        (eff_mandal_id,),
                    ).fetchone()
                    if has_tvs is not None:
                        raise ValueError("Select at least one village/town inside your mandal for the Employee.")
            elif eff_dist_id is None:
                raise ValueError("A valid district/mandal jurisdiction is required for the Employee.")

    invite = create_setup_invite(
        email=clean_email,
        full_name=full_name,
        role=target_role,
        username=username,
        phone=clean_phone,
        department_id=department_id if target_role == "employee" else None,
        district_id=eff_dist_id,
        mandal_id=eff_mandal_id,
        ttl_hours=ttl_hours,
        purpose="staff_invite",
        base_url=base_url,
        smtp_sender=smtp_sender,
    )

    with closing(get_connection()) as conn, conn:
        conn.execute(
            "UPDATE users SET employee_id = ?, needs_jurisdiction = 0 WHERE id = ?",
            (clean_emp_id, int(invite["user_id"])),
        )
        if target_role == "admin" and eff_dist_id is not None:
            conn.execute("DELETE FROM admin_jurisdictions WHERE user_id = ?", (int(invite["user_id"]),))
            conn.execute(
                "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
                (int(invite["user_id"]), int(eff_dist_id)),
            )
        _bind_user_jurisdictions_in_conn(
            conn,
            int(invite["user_id"]),
            target_role,
            district_id=eff_dist_id,
            mandal_id=eff_mandal_id,
            urban_body_unit_id=urban_body_unit_id,
            town_village_ids=clean_tvs,
            assigned_by=actor.get("id"),
        )
        _write_audit_log(
            conn,
            actor,
            "STAFF_INVITED",
            "user",
            target_id=str(invite["user_id"]),
            old_value="",
            new_value=f"role={target_role},email={clean_email},emp_id={clean_emp_id},dist={eff_dist_id},mandal={eff_mandal_id}",
            reason=f"Invited by {actor.get('username', '')}",
        )
    return invite


def get_staff_vacancies(actor: dict | None) -> dict:
    """
    Report coverage vacancies across jurisdictions visible to actor:
      - districts missing active super_admin (for state_head)
      - mandals missing active admin (for state_head / district super_admin)
      - understaffed villages below target_employees (for state_head / super_admin / mandal admin)
    """
    require(actor, "view_all")
    role = actor.get("role")
    eff_dist = int(actor["district_id"]) if role in ("super_admin", "admin") and actor.get("district_id") is not None else None
    eff_mandal = int(actor["mandal_id"]) if role == "admin" and actor.get("mandal_id") is not None else None

    with closing(get_connection()) as conn:
        vacant_districts: list[dict] = []
        if role == "state_head":
            vacant_districts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT d.id AS district_id, d.name AS district_name
                    FROM districts d
                    WHERE COALESCE(d.is_active, 1) = 1
                      AND NOT EXISTS (
                        SELECT 1 FROM users u
                        WHERE u.role = 'super_admin' AND u.is_active = 1 AND u.district_id = d.id
                      )
                    ORDER BY d.name
                    """
                ).fetchall()
            ]

        vacant_mandals: list[dict] = []
        if role in ("state_head", "super_admin"):
            m_clause = "WHERE COALESCE(m.is_active, 1) = 1"
            m_params: list = []
            if eff_dist is not None:
                m_clause += " AND m.district_id = ?"
                m_params.append(eff_dist)
            vacant_mandals = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT m.id AS mandal_id, m.name AS mandal_name, d.id AS district_id, d.name AS district_name
                    FROM mandals m
                    JOIN districts d ON d.id = m.district_id
                    {m_clause}
                      AND NOT EXISTS (
                        SELECT 1 FROM users u
                        WHERE u.role = 'admin' AND u.is_active = 1 AND u.mandal_id = m.id
                      )
                    ORDER BY d.name, m.name
                    """,
                    tuple(m_params),
                ).fetchall()
            ]

    from core.locations import get_mandal_village_coverage

    village_rows = get_mandal_village_coverage(actor, mandal_id=eff_mandal, district_id=eff_dist)
    understaffed_villages = [v for v in village_rows if v["vacancy_gap"] > 0]
    return {
        "vacant_districts": vacant_districts,
        "vacant_mandals": vacant_mandals,
        "understaffed_villages": understaffed_villages,
    }


def get_audit_logs(
    actor: dict | None,
    *,
    action: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Return system/role/jurisdiction `audit_logs` rows (state_head or super_admin oversight)."""
    require(actor, "view_admin_oversight")
    clauses = ["1=1"]
    params: list = []
    if action:
        clauses.append("action = ?")
        params.append(action)
    if actor.get("role") == "super_admin":
        clauses.append("(actor = ? OR new_value LIKE ?)")
        params.extend([actor.get("username", ""), f"%dist={actor.get('district_id')}%"])
    with closing(get_connection()) as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_logs WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            (*params, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Phase 2 Master Spec: Persistent Sessions, Email OTP & Email Change
# ---------------------------------------------------------------------------


def revoke_all_user_sessions_in_conn(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    now_str: str = "",
) -> None:
    """Revoke every active persistent server-side session for a user."""
    ts = now_str or _fmt_dt(_utc_now())
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (ts, int(user_id)),
    )


def create_persistent_session(
    user_id: int,
    *,
    device_id: str = "",
    ip_address: str = "",
    ttl_hours: int = 12,
    now: datetime | None = None,
) -> str:
    """
    Create a persistent server-side session with hashed secret in `sessions`.
    Returns opaque token `<session_id>.<secret>` safe to persist across page refresh.
    """
    import secrets

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    exp_str = _fmt_dt(now_dt + timedelta(hours=max(1, int(ttl_hours))))
    raw_secret = secrets.token_urlsafe(32)
    t_hash, t_salt = hash_password(raw_secret)
    clean_dev = sanitize_text(device_id or "", max_length=120, field_name="Device ID")
    clean_ip = sanitize_text(ip_address or "", max_length=64, field_name="IP address")

    with closing(get_connection()) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO sessions
                (user_id, token_hash, token_salt, device_id, ip_address, expires_at, revoked_at, last_seen_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (int(user_id), t_hash, t_salt, clean_dev, clean_ip, exp_str, now_str, now_str),
        )
        sid = int(cur.lastrowid)
    return f"{sid}.{raw_secret}"


def restore_session_from_token(raw_token: str | None, *, now: datetime | None = None) -> dict | None:
    """
    Validate an opaque `<session_id>.<secret>` session token against `sessions`:
      - rejects unknown, revoked, expired, idle-timed-out, or inactive user sessions
      - updates `last_seen_at` on success and returns hydrated user dict
    """
    if not isinstance(raw_token, str) or "." not in raw_token:
        return None
    sid_part, secret = raw_token.strip().split(".", 1)
    if not sid_part.isdigit() or len(secret) < 16:
        return None

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(get_connection()) as conn, conn:
        srow = conn.execute(
            "SELECT * FROM sessions WHERE id = ?",
            (int(sid_part),),
        ).fetchone()
        if srow is None or srow["revoked_at"] is not None:
            return None
        exp_dt = _parse_dt(srow["expires_at"])
        if exp_dt is None or exp_dt <= now_dt:
            return None
        if is_session_expired(srow["last_seen_at"], now=now_dt):
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE id = ?",
                (now_str, int(sid_part)),
            )
            return None
        if not verify_password(secret, srow["token_hash"], srow["token_salt"]):
            return None

        urow = conn.execute(
            _USER_SELECT + " WHERE u.id = ? AND u.is_active = 1",
            (int(srow["user_id"]),),
        ).fetchone()
        if urow is None:
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE id = ?",
                (now_str, int(sid_part)),
            )
            return None

        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE id = ?",
            (now_str, int(sid_part)),
        )
        user_dict = _hydrate_user_in_conn(conn, urow)
        user_dict["_session_device_id"] = srow["device_id"] or ""
        return user_dict


def revoke_session_token(raw_token: str | None, *, now: datetime | None = None) -> None:
    """Revoke a specific session token cleanly (used on Logout)."""
    if not isinstance(raw_token, str) or "." not in raw_token:
        return
    sid_part, _ = raw_token.strip().split(".", 1)
    if not sid_part.isdigit():
        return
    now_str = _fmt_dt(_utc_now(now))
    with closing(get_connection()) as conn, conn:
        conn.execute(
            "UPDATE sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now_str, int(sid_part)),
        )


def requires_login_otp(
    user: dict | None,
    *,
    device_id: str = "",
    now: datetime | None = None,
) -> bool:
    """
    Phase 2 staff OTP policy:
      - state_head, super_admin, admin: ALWAYS require Email OTP on login
      - employee: require OTP when never verified before, >14 days since last_otp_at,
        or logging in from an unrecognized device_id
      - user (citizen): False (password + email suffices once email verified)
    """
    if not isinstance(user, dict):
        return False
    role = user.get("role", "user")
    if role in ("state_head", "super_admin", "admin"):
        return True
    if role == "employee":
        last_dt = _parse_dt(user.get("last_otp_at"))
        now_dt = _utc_now(now)
        if last_dt is None or (now_dt - last_dt).total_seconds() > 14 * 86400:
            return True
        if device_id:
            with closing(get_connection()) as conn:
                known = conn.execute(
                    "SELECT 1 FROM sessions WHERE user_id = ? AND device_id = ? LIMIT 1",
                    (int(user["id"]), device_id.strip()),
                ).fetchone()
            if known is None:
                return True
        return False
    return False


def send_email_otp(
    email: str,
    purpose: str,
    *,
    user_id: int | None = None,
    ip_address: str = "",
    ttl_minutes: int | None = None,
    now: datetime | None = None,
    smtp_sender=None,
) -> dict:
    """
    Issue a hashed 6-digit single-use Email OTP with:
      - 60-second resend cooldown
      - per-email hourly rate limit (default 5/hr) & per-IP hourly limit (default 20/hr)
      - Brevo daily quota guard (is_essential=True)
      - NEVER logs OTPs in live SMTP mode
    """
    import secrets
    from notifications.service import reserve_email_send_slot_in_conn

    valid_purposes = ("signup", "login_staff", "password_reset", "email_change")
    if purpose not in valid_purposes:
        raise ValueError(f"Unsupported OTP purpose '{purpose}'.")

    _, clean_email = _validate_contact_fields("", email)
    if not clean_email:
        raise ValueError("A valid email address is required.")

    eff_ttl = int(ttl_minutes) if ttl_minutes is not None else (15 if purpose == "password_reset" else 10)
    cooldown_sec = get_env_int("CGS_OTP_RESEND_COOLDOWN_SECONDS", 60)
    max_per_hr = get_env_int("CGS_OTP_EMAIL_RATE_LIMIT_PER_HOUR", 5)
    max_ip_hr = get_env_int("CGS_OTP_IP_RATE_LIMIT_PER_HOUR", 20)

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    one_hr_ago_str = _fmt_dt(now_dt - timedelta(hours=1))
    exp_str = _fmt_dt(now_dt + timedelta(minutes=eff_ttl))
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    c_hash, c_salt = hash_password(code)
    clean_ip = sanitize_text(ip_address or "", max_length=64, field_name="IP address")

    with closing(get_connection()) as conn, conn:
        last_row = conn.execute(
            "SELECT created_at FROM email_otps WHERE lower(email) = ? AND purpose = ? ORDER BY id DESC LIMIT 1",
            (clean_email, purpose),
        ).fetchone()
        if last_row is not None:
            last_dt = _parse_dt(last_row["created_at"])
            if last_dt is not None:
                elapsed = (now_dt - last_dt).total_seconds()
                if elapsed < cooldown_sec:
                    wait_s = max(1, int(cooldown_sec - elapsed))
                    raise ValueError(f"Please wait {wait_s} second(s) before requesting another verification code.")

        recent_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM email_otps WHERE lower(email) = ? AND created_at >= ?",
                (clean_email, one_hr_ago_str),
            ).fetchone()[0]
        )
        if recent_cnt >= max_per_hr:
            raise ValueError("Too many verification code requests for this email. Please try again later.")

        if clean_ip:
            ip_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM email_send_logs WHERE ip_address = ? AND created_at >= ?",
                    (clean_ip, one_hr_ago_str),
                ).fetchone()[0]
            )
            if ip_cnt >= max_ip_hr:
                raise ValueError("Too many verification requests from this network address. Please try again later.")

        reserve_email_send_slot_in_conn(
            conn,
            clean_email,
            purpose=f"otp_{purpose}",
            is_essential=True,
            ip_address=clean_ip,
            now=now_dt,
        )

        # Invalidate prior unused OTPs for same email + purpose
        conn.execute(
            "UPDATE email_otps SET used_at = ? WHERE lower(email) = ? AND purpose = ? AND used_at IS NULL",
            (now_str, clean_email, purpose),
        )
        conn.execute(
            """
            INSERT INTO email_otps
                (user_id, email, purpose, otp_hash, otp_salt, attempts, max_attempts, expires_at, used_at, created_at)
            VALUES (?, ?, ?, ?, ?, 0, 5, ?, NULL, ?)
            """,
            (user_id, clean_email, purpose, c_hash, c_salt, exp_str, now_str),
        )

    smtp_mode = get_env_str("SMTP_MODE", "console").strip().lower() or "console"
    subject = "Verification Code - Citizen Grievance Portal"
    body = (
        f"Your 6-digit verification code ({purpose.replace('_', ' ')}) is: {code}\n"
        f"This code expires in {eff_ttl} minutes and allows at most 5 attempts."
    )
    if smtp_sender is not None:
        smtp_sender(clean_email, subject, body)
        delivery_mode = "smtp"
    elif smtp_mode != "console":
        from notifications.service import _send_via_smtp

        _send_via_smtp(clean_email, subject, body)
        delivery_mode = "smtp"
    else:
        delivery_mode = "console"

    return {
        "email": clean_email,
        "purpose": purpose,
        "expires_at": exp_str,
        "delivery_mode": delivery_mode,
        "dev_otp": code if delivery_mode == "console" else "",
    }


def verify_email_otp(
    email: str,
    purpose: str,
    code: str,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Verify a 6-digit hashed Email OTP using constant-time verification.
    Enforces max 5 attempts, expiry, single-use, and generic invalid/expired error message.
    """
    _, clean_email = _validate_contact_fields("", email)
    clean_code = sanitize_text(code or "", max_length=20, field_name="OTP").strip()
    if not clean_email or not clean_code:
        raise ValueError("Invalid or expired verification code.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    err_msg: str | None = None
    verified_user_id: int | None = None

    with closing(get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT * FROM email_otps
            WHERE lower(email) = ? AND purpose = ? AND used_at IS NULL
            ORDER BY id DESC LIMIT 1
            """,
            (clean_email, purpose),
        ).fetchone()
        if row is None:
            verify_password(clean_code, "0" * 64, "00" * 32)
            err_msg = "Invalid or expired verification code."
        else:
            exp_dt = _parse_dt(row["expires_at"])
            if exp_dt is None or exp_dt <= now_dt:
                conn.execute("UPDATE email_otps SET used_at = ? WHERE id = ?", (now_str, row["id"]))
                verify_password(clean_code, "0" * 64, "00" * 32)
                err_msg = "Invalid or expired verification code."
            elif int(row["attempts"]) >= int(row["max_attempts"]):
                conn.execute("UPDATE email_otps SET used_at = ? WHERE id = ?", (now_str, row["id"]))
                verify_password(clean_code, "0" * 64, "00" * 32)
                err_msg = "Too many failed attempts. Please request a new verification code."
            elif not verify_password(clean_code, row["otp_hash"], row["otp_salt"]):
                new_att = int(row["attempts"]) + 1
                if new_att >= int(row["max_attempts"]):
                    conn.execute(
                        "UPDATE email_otps SET attempts = ?, used_at = ? WHERE id = ?",
                        (new_att, now_str, row["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE email_otps SET attempts = ? WHERE id = ?",
                        (new_att, row["id"]),
                    )
                err_msg = "Invalid or expired verification code."
            else:
                conn.execute("UPDATE email_otps SET used_at = ? WHERE id = ?", (now_str, row["id"]))
                verified_user_id = row["user_id"]
                if purpose == "signup":
                    conn.execute(
                        "UPDATE users SET email_verified = 1 WHERE lower(email) = ? AND anonymized_at IS NULL",
                        (clean_email,),
                    )
                elif purpose == "login_staff" and row["user_id"] is not None:
                    conn.execute(
                        "UPDATE users SET last_otp_at = ?, email_verified = 1 WHERE id = ?",
                        (now_str, int(row["user_id"])),
                    )

    if err_msg is not None:
        raise ValueError(err_msg)

    return {
        "verified": True,
        "email": clean_email,
        "purpose": purpose,
        "user_id": verified_user_id,
    }


def request_email_change(
    actor: dict | None,
    new_email: str,
    *,
    now: datetime | None = None,
    smtp_sender=None,
) -> dict:
    """Send OTP to the requested new email AND notify the user's current email for security."""
    if not isinstance(actor, dict) or "id" not in actor:
        raise PermissionError("Authentication required.")

    _, clean_new = _validate_contact_fields("", new_email)
    if not clean_new:
        raise ValueError("A valid new email address is required.")

    with closing(get_connection()) as conn:
        me = conn.execute("SELECT id, username, email, is_active FROM users WHERE id = ?", (int(actor["id"]),)).fetchone()
        if me is None or not me["is_active"]:
            raise PermissionError("Account is unavailable.")
        if (me["email"] or "").lower() == clean_new:
            raise ValueError("New email matches your current email address.")
        dup = conn.execute(
            "SELECT 1 FROM users WHERE lower(email) = lower(?) AND id != ? AND anonymized_at IS NULL",
            (clean_new, int(actor["id"])),
        ).fetchone()
        if dup is not None:
            raise ValueError("That email address is already registered to another account.")
        old_email = (me["email"] or "").strip()

    otp_res = send_email_otp(
        clean_new,
        "email_change",
        user_id=int(actor["id"]),
        now=now,
        smtp_sender=smtp_sender,
    )

    if old_email and _EMAIL_RE.match(old_email):
        smtp_mode = get_env_str("SMTP_MODE", "console").strip().lower() or "console"
        notice_subj = "Security Notice: Email Change Requested - Citizen Grievance Portal"
        notice_body = (
            f"Hello {me['username']},\n\n"
            f"A request was made to change your account email to {clean_new}.\n"
            "If you did not request this change, please reset your password immediately."
        )
        try:
            if smtp_sender is not None:
                smtp_sender(old_email, notice_subj, notice_body)
            elif smtp_mode != "console":
                from notifications.service import _send_via_smtp

                _send_via_smtp(old_email, notice_subj, notice_body)
        except Exception:
            pass

    return otp_res


def confirm_email_change(
    actor: dict | None,
    new_email: str,
    code: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Verify the email-change OTP sent to `new_email`, update user email, audit-log & refresh sessions."""
    if not isinstance(actor, dict) or "id" not in actor:
        raise PermissionError("Authentication required.")

    res = verify_email_otp(new_email, "email_change", code, now=now)
    if res.get("user_id") is not None and int(res["user_id"]) != int(actor["id"]):
        raise ValueError("Verification code does not match your account.")

    clean_new = res["email"]
    now_str = _fmt_dt(_utc_now(now))
    with closing(get_connection()) as conn, conn:
        dup = conn.execute(
            "SELECT 1 FROM users WHERE lower(email) = lower(?) AND id != ? AND anonymized_at IS NULL",
            (clean_new, int(actor["id"])),
        ).fetchone()
        if dup is not None:
            raise ValueError("That email address is already registered to another account.")
        old_row = conn.execute("SELECT email FROM users WHERE id = ?", (int(actor["id"]),)).fetchone()
        conn.execute(
            "UPDATE users SET email = ?, email_verified = 1 WHERE id = ?",
            (clean_new, int(actor["id"])),
        )
        revoke_all_user_sessions_in_conn(conn, int(actor["id"]), now_str=now_str)
        _write_audit_log(
            conn,
            actor,
            "EMAIL_CHANGED",
            "user",
            target_id=str(actor["id"]),
            old_value=old_row["email"] if old_row else "",
            new_value=clean_new,
            reason="Verified email change via OTP",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(actor["id"]),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)
