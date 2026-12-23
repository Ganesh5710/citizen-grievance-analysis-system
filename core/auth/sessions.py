"""
Registration, authentication, Argon2id re-hashing, persistent sessions, Email OTP, and email changes.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import math
import secrets
import sqlite3

from core.auth.helpers import (
    _EMAIL_RE,
    _USER_SELECT,
    _VALID_LANGS,
    _clear_failed_attempts,
    _get_active_lock_expiry,
    _hydrate_user_in_conn,
    _logger,
    _record_failed_attempt,
    _record_unknown_attempt,
    _validate_contact_fields,
    _validate_registration_inputs,
    _write_audit_log,
    dummy_password_check,
)
from core.config import get_env_int, get_env_str
from core.database import INTEGRITY_ERRORS, get_connection
from core.permissions import require
from core.security import (
    hash_password,
    needs_password_rehash,
    sanitize_text,
    verify_password,
)
from core.utils import format_utc, normalize_person_name, parse_utc, utc_now
from notifications.service import (
    _send_via_smtp,
    refund_email_send_slot,
    reserve_email_send_slot_in_conn,
)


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
    Public sign-up — creates role='user'.
    When require_email=True, the account remains inactive (is_active=0) until email OTP is verified.
    """
    clean_username, clean_full_name = _validate_registration_inputs(username, full_name, password)
    clean_phone, clean_email = _validate_contact_fields(phone, email)
    if require_email and not clean_email:
        raise ValueError("A valid email address is required for registration.")
    lang = preferred_language if preferred_language in _VALID_LANGS else "en"
    pw_hash, salt = hash_password(password)
    initial_active = 0 if require_email else 1
    dup_phone_warning = False

    try:
        with closing(get_connection()) as conn, conn:
            dup_uname = conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = lower(?)",
                (clean_username,),
            ).fetchone()
            if dup_uname is not None:
                raise ValueError(f"Username '{clean_username}' is already taken.")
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
                VALUES (?, ?, ?, ?, 'user', NULL, ?, 0, ?, ?, 0, ?, 1)
                """,
                (clean_username, clean_full_name, pw_hash, salt, initial_active, lang, clean_phone, clean_email),
            )
            user_id = cursor.lastrowid
            row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_id,)).fetchone()
            user_dict = _hydrate_user_in_conn(conn, row)
    except INTEGRITY_ERRORS:
        raise ValueError(f"Username '{clean_username}' is already taken.")

    if dup_phone_warning:
        user_dict["warning_duplicate_mobile"] = True
    return user_dict


def authenticate_user(
    username: str,
    password: str,
    now: datetime | None = None,
) -> tuple[dict | None, str | None]:
    """
    Authenticate user by username or email with 15-minute lockout protection.
    Returns (user_dict, None) on success, or (None, safe_reason_message) on failure:
      - "Wrong email or password" (generic so unknown email vs wrong password are indistinguishable)
      - "Account deactivated" (only after password matches an inactive account)
      - "Too many attempts, try again in N minutes"
    """
    if not isinstance(username, str) or not isinstance(password, str):
        return None, "Wrong email or password"
    clean_identifier = username.strip()
    if not clean_identifier or not password:
        return None, "Wrong email or password"

    now_dt = utc_now(now)

    with closing(get_connection()) as conn, conn:
        row = conn.execute(
            _USER_SELECT
            + " WHERE lower(u.username) = lower(?) OR (u.email != '' AND lower(u.email) = lower(?))",
            (clean_identifier, clean_identifier),
        ).fetchone()

        if row is None:
            dummy_password_check(password)
            unknown_err = _record_unknown_attempt(conn, now_dt)
            return None, (unknown_err or "Wrong email or password")

        acct_key = str(row["username"]).strip().lower()
        email_key = str(row["email"] or "").strip().lower() if "email" in row.keys() else ""
        row_locked_val = row["locked_until"] if "locked_until" in row.keys() else None
        active_lock_dt = _get_active_lock_expiry(conn, acct_key, email_key, row_locked_val, now_dt)
        if active_lock_dt is not None:
            dummy_password_check(password)
            mins = max(1, math.ceil((active_lock_dt - now_dt).total_seconds() / 60))
            return None, f"Too many attempts, try again in {mins} minutes"

        if not verify_password(password, row["password_hash"], row["salt"]):
            _record_failed_attempt(conn, acct_key, now_dt, email=email_key)
            return None, "Wrong email or password"

        if not row["is_active"]:
            if int(row["email_verified"] or 0) == 0:
                pending_signup = conn.execute(
                    "SELECT 1 FROM email_otps WHERE user_id = ? AND purpose = 'signup' AND used_at IS NULL LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if pending_signup is not None:
                    return None, "Verification code required"
            return None, "Account deactivated"

        if needs_password_rehash(row["password_hash"]):
            new_hash, new_salt = hash_password(password)
            conn.execute(
                "UPDATE users SET password_hash = ?, salt = ? WHERE id = ?",
                (new_hash, new_salt, row["id"]),
            )

        _clear_failed_attempts(conn, row["username"], email_key)
        return _hydrate_user_in_conn(conn, row), None


def login(username: str, password: str, now: datetime | None = None) -> dict | None:
    """Authenticate user by username or email, returning user dict on success or None on failure."""
    user, _ = authenticate_user(username, password, now=now)
    return user


def change_own_password(
    user: dict | None,
    current_password: str,
    new_password: str,
    *,
    current_session_token: str | None = None,
) -> dict:
    """Allow an authenticated user to change password (with strength check) and revoke other sessions."""
    if not isinstance(user, dict) or "id" not in user:
        raise PermissionError("Authentication required to change password.")
    from core.utils import validate_password_strength

    validate_password_strength(new_password, field_name="New password")
    if new_password == current_password:
        raise ValueError("New password must be different from your temporary/current password.")

    with closing(get_connection()) as conn, conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        if row is None or not row["is_active"]:
            raise PermissionError("Account is unavailable.")
        if not verify_password(current_password, row["password_hash"], row["salt"]):
            raise ValueError("Current password is incorrect.")

        keep_sid: int | None = None
        if isinstance(current_session_token, str) and "." in current_session_token:
            sid_part, secret_part = current_session_token.strip().split(".", 1)
            if sid_part.isdigit():
                srow = conn.execute(
                    "SELECT id, user_id, token_hash, token_salt, revoked_at FROM sessions WHERE id = ?",
                    (int(sid_part),),
                ).fetchone()
                if (
                    srow is not None
                    and int(srow["user_id"]) == int(user["id"])
                    and srow["revoked_at"] is None
                    and verify_password(secret_part, srow["token_hash"], srow["token_salt"])
                ):
                    keep_sid = int(srow["id"])

        pw_hash, salt = hash_password(new_password)
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 0 WHERE id = ?",
            (pw_hash, salt, user["id"]),
        )
        revoke_all_user_sessions_in_conn(conn, user["id"], except_session_id=keep_sid)
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def update_own_preferences(
    user: dict | None,
    preferred_language: str | None = None,
    phone: str | None = None,
    email: str | None = None,
    email_notifications: bool | None = None,
    in_app_notifications: bool | None = None,
    full_name: str | None = None,
) -> dict:
    """Allow an authenticated user to update name, language, phone, email, and notification settings."""
    if not isinstance(user, dict) or "id" not in user:
        raise PermissionError("Authentication required.")

    with closing(get_connection()) as conn, conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        if row is None or not row["is_active"]:
            raise PermissionError("Account is unavailable.")

        lang = preferred_language if preferred_language in _VALID_LANGS else row["preferred_language"]
        clean_full_name = row["full_name"]
        if full_name is not None:
            clean_full_name = normalize_person_name(
                sanitize_text(full_name, max_length=100, field_name="Full name")
            )
            if len(clean_full_name) < 2:
                raise ValueError("Full name must be at least 2 characters long.")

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
            SET full_name = ?, preferred_language = ?, phone = ?, email = ?, email_verified = ?,
                email_notifications = ?, in_app_notifications = ?
            WHERE id = ?
            """,
            (clean_full_name, lang, clean_phone, clean_email, verified_val, email_notif, in_app_notif, user["id"]),
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user["id"],)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def verify_user_email(
    actor: dict | None,
    *,
    verified: bool = True,
    target_user_id: int | None = None,
) -> dict:
    """Administrative email verification (or unverification); self-verification requires OTP."""
    if not isinstance(actor, dict) or "id" not in actor:
        raise PermissionError("Authentication required.")
    uid = int(target_user_id) if target_user_id is not None else int(actor["id"])
    if verified and uid == int(actor["id"]):
        raise PermissionError(
            "Email self-verification is disabled. Please verify your email using the OTP confirmation flow."
        )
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
        return _hydrate_user_in_conn(conn, updated)


def revoke_all_user_sessions_in_conn(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    now_str: str | None = None,
    except_session_id: int | None = None,
) -> None:
    """Revoke active persistent server-side sessions for a user (optionally keeping one session)."""
    ts = now_str or format_utc(utc_now())
    if except_session_id is not None:
        conn.execute(
            "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL AND id != ?",
            (ts, int(user_id), int(except_session_id)),
        )
    else:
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
    """Create a persistent hashed server-side session and return `<session_id>.<secret>`."""
    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
    exp_str = format_utc(now_dt + timedelta(hours=max(1, int(ttl_hours))))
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
    """Validate an opaque `<session_id>.<secret>` token and return hydrated user dict."""
    from core.auth.helpers import is_session_expired

    if not isinstance(raw_token, str) or "." not in raw_token:
        return None
    sid_part, secret = raw_token.strip().split(".", 1)
    if not sid_part.isdigit() or len(secret) < 16:
        return None

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)

    with closing(get_connection()) as conn, conn:
        srow = conn.execute("SELECT * FROM sessions WHERE id = ?", (int(sid_part),)).fetchone()
        if srow is None or srow["revoked_at"] is not None:
            return None
        exp_dt = parse_utc(srow["expires_at"])
        if exp_dt is None or exp_dt <= now_dt:
            return None
        if is_session_expired(srow["last_seen_at"], now=now_dt):
            conn.execute("UPDATE sessions SET revoked_at = ? WHERE id = ?", (now_str, int(sid_part)))
            return None
        if not verify_password(secret, srow["token_hash"], srow["token_salt"]):
            return None

        urow = conn.execute(
            _USER_SELECT + " WHERE u.id = ? AND u.is_active = 1",
            (int(srow["user_id"]),),
        ).fetchone()
        if urow is None:
            conn.execute("UPDATE sessions SET revoked_at = ? WHERE id = ?", (now_str, int(sid_part)))
            return None

        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now_str, int(sid_part)))
        user_dict = _hydrate_user_in_conn(conn, urow)
        user_dict["_session_device_id"] = srow["device_id"] or ""
        return user_dict


def revoke_session_token(raw_token: str | None, *, now: datetime | None = None) -> None:
    """Revoke a specific session token cleanly on Logout."""
    if not isinstance(raw_token, str) or "." not in raw_token:
        return
    sid_part, _ = raw_token.strip().split(".", 1)
    if not sid_part.isdigit():
        return
    now_str = format_utc(utc_now(now))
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
    """Require Email OTP on staff login according to role/interval/new-device policy."""
    if not isinstance(user, dict) or not user.get("id"):
        return False
    role = user.get("role", "user")
    if role in ("state_head", "super_admin", "admin"):
        return True
    if role == "employee":
        last_otp = parse_utc(user.get("last_otp_at"))
        if last_otp is None:
            return True
        if utc_now(now) - last_otp >= timedelta(days=7):
            return True
        clean_dev = (device_id or "").strip()
        if clean_dev:
            with closing(get_connection()) as conn:
                seen = conn.execute(
                    "SELECT 1 FROM sessions WHERE user_id = ? AND device_id = ? LIMIT 1",
                    (int(user["id"]), clean_dev),
                ).fetchone()
            if seen is None:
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
    """Issue a hashed 6-digit single-use Email OTP with cooldown, rate limits, and quota check."""
    valid_purposes = ("signup", "login_staff", "password_reset", "email_change")
    if purpose not in valid_purposes:
        raise ValueError(f"Unsupported OTP purpose '{purpose}'.")

    _, clean_email = _validate_contact_fields("", email)
    if not clean_email:
        raise ValueError("A valid email address is required.")

    eff_ttl = int(ttl_minutes) if ttl_minutes is not None else 10
    cooldown_sec = get_env_int("CGS_OTP_RESEND_COOLDOWN_SECONDS", 60)
    max_per_hr = get_env_int("CGS_OTP_EMAIL_RATE_LIMIT_PER_HOUR", 5)
    max_ip_hr = get_env_int("CGS_OTP_IP_RATE_LIMIT_PER_HOUR", 20)

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
    one_hr_ago_str = format_utc(now_dt - timedelta(hours=1))
    exp_str = format_utc(now_dt + timedelta(minutes=eff_ttl))
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    c_hash, c_salt = hash_password(code)
    clean_ip = sanitize_text(ip_address or "", max_length=64, field_name="IP address")

    with closing(get_connection()) as conn, conn:
        last_row = conn.execute(
            "SELECT created_at FROM email_otps WHERE lower(email) = ? AND purpose = ? ORDER BY id DESC LIMIT 1",
            (clean_email, purpose),
        ).fetchone()
        if last_row is not None:
            last_dt = parse_utc(last_row["created_at"])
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
    try:
        if smtp_sender is not None:
            smtp_sender(clean_email, subject, body)
            delivery_mode = "smtp"
        elif smtp_mode != "console":
            _send_via_smtp(clean_email, subject, body)
            delivery_mode = "smtp"
        else:
            delivery_mode = "console"
    except Exception:
        refund_email_send_slot(clean_email, f"otp_{purpose}")
        raise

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
    """Verify a 6-digit Email OTP and activate citizen signup accounts on success."""
    _, clean_email = _validate_contact_fields("", email)
    clean_code = sanitize_text(code or "", max_length=20, field_name="OTP").strip()
    if not clean_code:
        raise ValueError("Verification code required")
    if not clean_email:
        raise ValueError("Invalid or expired verification code.")

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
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
            dummy_password_check(clean_code)
            err_msg = "Invalid or expired verification code."
        else:
            exp_dt = parse_utc(row["expires_at"])
            if exp_dt is None or exp_dt <= now_dt:
                conn.execute("UPDATE email_otps SET used_at = ? WHERE id = ?", (now_str, row["id"]))
                dummy_password_check(clean_code)
                err_msg = "Invalid or expired verification code."
            elif int(row["attempts"]) >= int(row["max_attempts"]):
                conn.execute("UPDATE email_otps SET used_at = ? WHERE id = ?", (now_str, row["id"]))
                dummy_password_check(clean_code)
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
                        """
                        UPDATE users
                        SET email_verified = 1, is_active = 1
                        WHERE lower(email) = ? AND anonymized_at IS NULL
                        """,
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
    """Send OTP to new email and notify the user's current email."""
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
                _send_via_smtp(old_email, notice_subj, notice_body)
        except Exception as exc:
            _logger.warning("Failed to deliver email-change notice: %s", exc)

    return otp_res


def confirm_email_change(
    actor: dict | None,
    new_email: str,
    code: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Verify the email-change OTP, update user email, audit-log, and revoke prior sessions."""
    if not isinstance(actor, dict) or "id" not in actor:
        raise PermissionError("Authentication required.")

    res = verify_email_otp(new_email, "email_change", code, now=now)
    if res.get("user_id") is not None and int(res["user_id"]) != int(actor["id"]):
        raise ValueError("Verification code does not match your account.")

    clean_new = res["email"]
    now_str = format_utc(utc_now(now))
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
