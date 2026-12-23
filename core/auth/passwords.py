"""
Password reset (10-minute default TTL, single-use, brute-force locked) and staff setup invites.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import secrets
import sqlite3

from core.auth.helpers import (
    _EMAIL_RE,
    _USER_SELECT,
    _clear_failed_attempts,
    _hydrate_user_in_conn,
    _logger,
    _validate_contact_fields,
    _validate_department_for_role,
    _write_audit_log,
    _assert_actor_can_manage_target,
    dummy_password_check,
)
from core.auth.sessions import revoke_all_user_sessions_in_conn
from core.auth.staff import _bind_user_jurisdictions_in_conn
from core.config import get_env_int, get_env_str
from core.database import get_connection
from core.permissions import ALLOWED_CHILD_ROLE, require
from core.security import hash_password, sanitize_text, verify_password
from core.utils import (
    format_utc,
    normalize_person_name,
    parse_utc,
    utc_now,
    validate_password_strength,
    validate_username,
)
from notifications.service import (
    _send_via_smtp,
    refund_email_send_slot,
    reserve_email_send_slot_in_conn,
)

_RESET_MAX_VERIFY_ATTEMPTS = 5


def request_password_reset(
    identifier_or_email: str,
    *,
    now: datetime | None = None,
    smtp_sender=None,
    return_details: bool = False,
) -> str | dict[str, str]:
    """
    Request a single-use password reset code (default 10-minute TTL, rate-limited per user_id).
    Requires email_verified = 1, respects SMTP_MODE, and reserves an essential email quota slot.
    Always returns the same generic confirmation message.
    """
    clean_id = sanitize_text(identifier_or_email or "", max_length=120, field_name="Account identifier").strip()
    ttl_mins = get_env_int("CGS_RESET_CODE_TTL_MINUTES", 10)
    generic_msg = (
        "If an active account matching that username or verified email exists, "
        f"a one-time password reset code (valid for {ttl_mins} minutes) has been sent."
    )
    if not clean_id:
        raise ValueError("Please enter your username or email address.")

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
    limit_per_hr = get_env_int("CGS_RESET_RATE_LIMIT_PER_HOUR", 5)
    key = clean_id.lower()
    smtp_mode = get_env_str("SMTP_MODE", "console").strip().lower() or "console"

    with closing(get_connection()) as conn, conn:
        user_row = conn.execute(
            """
            SELECT id, username, role, email, email_verified, is_active
            FROM users
            WHERE is_active = 1
              AND email_verified = 1
              AND (lower(username) = ? OR (email != '' AND lower(email) = ?))
            ORDER BY id ASC LIMIT 1
            """,
            (key, key),
        ).fetchone()

        rl_key = f"user:{int(user_row['id'])}" if user_row is not None else f"anon:{key}"
        rl = conn.execute(
            "SELECT attempt_count, window_start FROM password_reset_rate_limits WHERE identifier = ?",
            (rl_key,),
        ).fetchone()
        if rl:
            win_dt = parse_utc(rl["window_start"]) or now_dt
            if (now_dt - win_dt).total_seconds() < 3600:
                if int(rl["attempt_count"]) >= limit_per_hr:
                    raise ValueError("Too many password reset requests. Please try again in an hour.")
                conn.execute(
                    "UPDATE password_reset_rate_limits SET attempt_count = attempt_count + 1 WHERE identifier = ?",
                    (rl_key,),
                )
            else:
                conn.execute(
                    "UPDATE password_reset_rate_limits SET attempt_count = 1, window_start = ? WHERE identifier = ?",
                    (now_str, rl_key),
                )
        else:
            conn.execute(
                "INSERT INTO password_reset_rate_limits (identifier, attempt_count, window_start) VALUES (?, 1, ?)",
                (rl_key, now_str),
            )

        if user_row is not None and user_row["email"]:
            reserve_email_send_slot_in_conn(
                conn,
                user_row["email"],
                purpose="password_reset",
                is_essential=True,
                now=now_dt,
            )
            code = f"{secrets.randbelow(900000) + 100000:06d}"
            c_hash, c_salt = hash_password(code)
            exp_str = format_utc(now_dt + timedelta(minutes=ttl_mins))
            conn.execute(
                "UPDATE password_reset_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                (now_str, user_row["id"]),
            )
            conn.execute("DELETE FROM password_reset_rate_limits WHERE identifier = ?", (f"verify:{user_row['id']}",))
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

    dev_otp = ""
    if user_row is not None and code:
        if smtp_sender is not None or smtp_mode != "console":
            try:
                sender = smtp_sender or _send_via_smtp
                sender(
                    user_row["email"],
                    "Password Reset Code - Citizen Grievance Portal",
                    f"Your one-time password reset code is: {code}\n"
                    f"This code expires in {ttl_mins} minutes and can only be used once.",
                )
            except Exception as exc:
                refund_email_send_slot(user_row["email"], "password_reset")
                _logger.warning("Password reset email delivery failed for user_id=%s: %s", user_row["id"], exc)
        else:
            dev_otp = code

    if return_details:
        return {"message": generic_msg, "dev_otp": dev_otp}
    return generic_msg


def confirm_password_reset(
    identifier_or_email: str,
    code: str,
    new_password: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Validate single-use unexpired reset code (max 5 failed tries) and update password."""
    clean_id = sanitize_text(identifier_or_email or "", max_length=120, field_name="Account identifier").strip().lower()
    clean_code = sanitize_text(code or "", max_length=20, field_name="Reset code").strip()
    validate_password_strength(new_password, field_name="New password")
    if not clean_id or not clean_code:
        raise ValueError("Account identifier and reset code are required.")

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)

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
            dummy_password_check(clean_code)
            raise ValueError("Invalid or expired password reset code.")

        verify_key = f"verify:{user_row['id']}"
        vrl = conn.execute(
            "SELECT attempt_count, window_start FROM password_reset_rate_limits WHERE identifier = ?",
            (verify_key,),
        ).fetchone()
        if vrl is not None:
            v_win = parse_utc(vrl["window_start"]) or now_dt
            if (now_dt - v_win).total_seconds() < 900 and int(vrl["attempt_count"]) >= _RESET_MAX_VERIFY_ATTEMPTS:
                conn.execute(
                    "UPDATE password_reset_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                    (now_str, user_row["id"]),
                )
                conn.commit()
                raise ValueError("Too many incorrect reset code attempts. Please request a new code.")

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
            exp_dt = parse_utc(cr["expires_at"])
            if exp_dt is None or now_dt > exp_dt:
                continue
            if verify_password(clean_code, cr["code_hash"], cr["code_salt"]):
                matched_id = cr["id"]
                break

        if matched_id is None:
            if vrl is None or (now_dt - (parse_utc(vrl["window_start"]) or now_dt)).total_seconds() >= 900:
                conn.execute(
                    """
                    INSERT INTO password_reset_rate_limits (identifier, attempt_count, window_start)
                    VALUES (?, 1, ?)
                    ON CONFLICT(identifier) DO UPDATE SET attempt_count = 1, window_start = excluded.window_start
                    """,
                    (verify_key, now_str),
                )
            else:
                new_cnt = int(vrl["attempt_count"]) + 1
                conn.execute(
                    "UPDATE password_reset_rate_limits SET attempt_count = ? WHERE identifier = ?",
                    (new_cnt, verify_key),
                )
                if new_cnt >= _RESET_MAX_VERIFY_ATTEMPTS:
                    conn.execute(
                        "UPDATE password_reset_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                        (now_str, user_row["id"]),
                    )
            conn.commit()
            raise ValueError("Invalid or expired password reset code.")

        pw_hash, pw_salt = hash_password(new_password)
        conn.execute("UPDATE password_reset_codes SET used_at = ? WHERE id = ?", (now_str, matched_id))
        conn.execute("DELETE FROM password_reset_rate_limits WHERE identifier = ?", (verify_key,))
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 0 WHERE id = ?",
            (pw_hash, pw_salt, user_row["id"]),
        )
        revoke_all_user_sessions_in_conn(conn, user_row["id"], now_str=now_str)
        _clear_failed_attempts(conn, user_row["username"])
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_row["id"],)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def _derive_unique_username(conn: sqlite3.Connection, email: str, preferred: str | None = None) -> str:
    """Derive a valid unique 3-20 char username starting with a letter."""
    raw_base = (preferred or email.split("@", 1)[0] or "staff_user").strip().lower()
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in raw_base).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"u_{cleaned or 'staff'}"
    if len(cleaned) < 3:
        cleaned = f"{cleaned}_usr"
    base = cleaned[:20]
    candidate = base
    suffix = 1
    while conn.execute("SELECT 1 FROM users WHERE lower(username) = ?", (candidate.lower(),)).fetchone() is not None:
        tag = f"_{suffix}"
        candidate = f"{base[: 20 - len(tag)]}{tag}"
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
    """Create or refresh an unactivated staff/state_head account with a cryptographic setup token."""
    clean_phone, clean_email = _validate_contact_fields(phone, email)
    clean_email = clean_email.lower()
    if not clean_email or not _EMAIL_RE.match(clean_email):
        raise ValueError("A valid official email address is required.")

    clean_full_name = normalize_person_name(sanitize_text(full_name or "", max_length=100, field_name="Full name"))
    if len(clean_full_name) < 2:
        raise ValueError("Full name must be at least 2 characters long.")

    allowed_roles = ("state_head", "super_admin", "admin", "employee")
    if role not in allowed_roles:
        raise ValueError(f"Invite role must be one of: {', '.join(allowed_roles)}.")

    if int(ttl_hours) < 1 or int(ttl_hours) > 168:
        raise ValueError("Invite expiry must be between 1 and 168 hours.")

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
    exp_str = format_utc(now_dt + timedelta(hours=int(ttl_hours)))

    pw_hash, pw_salt = hash_password(secrets.token_urlsafe(36))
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
    """Inspect a setup/invite token without consuming it."""
    clean_token = (token or "").strip()
    if len(clean_token) < 16 or len(clean_token) > 256:
        return None
    now_dt = utc_now(now)
    with closing(get_connection()) as conn:
        row = _match_invite_row(conn, clean_token)
    if row is None:
        return None
    exp_dt = parse_utc(row["expires_at"])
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
    """Validate single-use setup/invite token, enforce password strength, activate user, and consume token."""
    clean_token = (token or "").strip()
    if len(clean_token) < 16 or len(clean_token) > 256:
        raise ValueError("Invalid or already used setup link.")
    validate_password_strength(new_password)

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)

    with closing(get_connection()) as conn, conn:
        row = _match_invite_row(conn, clean_token)
        if row is None:
            raise ValueError("Invalid or already used setup link.")
        exp_dt = parse_utc(row["expires_at"])
        if exp_dt is None or exp_dt <= now_dt:
            raise ValueError("This setup link has expired. Please request a new setup link.")

        target_username = row["username"]
        if username is not None and username.strip():
            clean_un = validate_username(sanitize_text(username, max_length=50, field_name="Username"))
            conflict = conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = ? AND id != ?",
                (clean_un.lower(), row["user_id"]),
            ).fetchone()
            if conflict is not None:
                raise ValueError(f"Username '{clean_un}' is already taken.")
            target_username = clean_un

        target_name = row["full_name"]
        if full_name is not None and full_name.strip():
            clean_fn = normalize_person_name(sanitize_text(full_name, max_length=100, field_name="Full name"))
            if len(clean_fn) < 2:
                raise ValueError("Full name must be at least 2 characters long.")
            target_name = clean_fn

        new_hash, new_salt = hash_password(new_password)
        conn.execute("UPDATE invite_tokens SET used_at = ? WHERE id = ?", (now_str, row["id"]))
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
    """Hierarchical staff invitation strictly one tier below actor within actor's jurisdiction."""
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
