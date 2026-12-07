"""
Public unauthenticated ticket status lookup (rate-limited, temporary lockout, zero PII) and QR helpers.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import io
import os
import re
from typing import Any
from urllib.parse import quote

import qrcode

import core.database as _db
from core.security import sanitize_text
from core.utils import format_utc, parse_utc, utc_now

_GENERIC_LOOKUP_ERROR = (
    "No matching complaint found. Please check your Ticket ID and verification code "
    "(first 3 characters of registered email or last 4 digits of mobile)."
)
_FAIL_LOCK_THRESHOLD = 5
_FAIL_LOCK_MINUTES = 15


def get_public_lookup_rate_limit() -> int:
    raw = os.getenv("CGS_PUBLIC_LOOKUP_RATE_LIMIT_PER_HOUR", "30")
    try:
        return max(1, int(raw))
    except ValueError:
        return 30


def build_ticket_tracking_url(incident_id: str, base_url: str | None = None) -> str:
    clean_id = (incident_id or "").strip().upper()
    root = (base_url or os.getenv("PUBLIC_BASE_URL", "http://localhost:8501")).strip().rstrip("/")
    return f"{root}/?ticket={quote(clean_id)}"


def generate_ticket_qr_png(incident_id: str, base_url: str | None = None) -> bytes:
    """Render a PNG QR code pointing to the public ticket status lookup URL."""
    url = build_ticket_tracking_url(incident_id, base_url=base_url)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _check_and_bump_rate_limit(conn, client_key: str, now_dt: datetime) -> str:
    limit = get_public_lookup_rate_limit()
    key = sanitize_text(client_key or "global", max_length=100, field_name="Client key") or "global"
    row = conn.execute(
        "SELECT attempt_count, window_start FROM public_status_rate_limits WHERE client_key = ?",
        (key,),
    ).fetchone()
    now_str = format_utc(now_dt)
    if row is None:
        conn.execute(
            "INSERT INTO public_status_rate_limits (client_key, attempt_count, window_start) VALUES (?, 1, ?)",
            (key, now_str),
        )
        return key

    ws = parse_utc(row["window_start"]) or now_dt
    if now_dt - ws >= timedelta(hours=1):
        conn.execute(
            "UPDATE public_status_rate_limits SET attempt_count = 1, window_start = ? WHERE client_key = ?",
            (now_str, key),
        )
        return key

    cnt = int(row["attempt_count"] or 0)
    if cnt >= limit:
        raise ValueError("Too many public ticket lookup attempts. Please try again later.")
    conn.execute(
        "UPDATE public_status_rate_limits SET attempt_count = ? WHERE client_key = ?",
        (cnt + 1, key),
    )
    return key


def _assert_not_target_locked(conn, lock_key: str, now_dt: datetime) -> None:
    row = conn.execute(
        "SELECT attempt_count, window_start FROM public_status_rate_limits WHERE client_key = ?",
        (lock_key,),
    ).fetchone()
    if row is None:
        return
    ws = parse_utc(row["window_start"]) or now_dt
    if now_dt - ws >= timedelta(minutes=_FAIL_LOCK_MINUTES):
        conn.execute("DELETE FROM public_status_rate_limits WHERE client_key = ?", (lock_key,))
        return
    if int(row["attempt_count"] or 0) >= _FAIL_LOCK_THRESHOLD:
        raise ValueError("Too many public ticket lookup attempts. Please try again later.")


def _record_target_failure(conn, lock_key: str, now_dt: datetime) -> None:
    now_str = format_utc(now_dt)
    row = conn.execute(
        "SELECT attempt_count, window_start FROM public_status_rate_limits WHERE client_key = ?",
        (lock_key,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO public_status_rate_limits (client_key, attempt_count, window_start) VALUES (?, 1, ?)",
            (lock_key, now_str),
        )
        return
    ws = parse_utc(row["window_start"]) or now_dt
    if now_dt - ws >= timedelta(minutes=_FAIL_LOCK_MINUTES):
        conn.execute(
            "UPDATE public_status_rate_limits SET attempt_count = 1, window_start = ? WHERE client_key = ?",
            (now_str, lock_key),
        )
        return
    conn.execute(
        "UPDATE public_status_rate_limits SET attempt_count = attempt_count + 1 WHERE client_key = ?",
        (lock_key,),
    )


def _matches_last4(phone: str | None, email: str | None, contact_hint: str) -> bool:
    hint = (contact_hint or "").strip()
    if len(hint) == 4 and hint.isdigit():
        phone_digits = re.sub(r"\D", "", phone or "")
        if len(phone_digits) >= 4 and phone_digits[-4:] == hint:
            return True
    if len(hint) == 3:
        clean_email = (email or "").strip().lower()
        if len(clean_email) >= 3 and clean_email[:3] == hint.lower():
            return True
    return False


def _sanitize_timeline_row(row: Any) -> dict[str, str]:
    field = (row["field_name"] or "status").lower()
    new_v = str(row["new_value"] or row["new_status"] or "").strip()
    if field == "status":
        label = f"Status updated to {new_v}" if new_v else "Status updated"
    elif field == "department":
        label = f"Department routed to {new_v}" if new_v else "Department updated"
    elif field == "priority":
        label = f"Priority set to {new_v}" if new_v else "Priority updated"
    elif field == "assigned_to":
        label = "Officer assignment updated"
    elif field == "escalation":
        label = f"SLA escalation level {new_v}" if new_v else "SLA escalation recorded"
    elif field == "cluster_merge":
        label = "Linked to neighborhood incident cluster"
    elif field == "withdrawal_request":
        label = "Withdrawal request updated"
    else:
        label = f"Ticket {field.replace('_', ' ')} updated"
    return {
        "timestamp": row["created_at"] or "",
        "event": label,
    }


def lookup_public_status(
    incident_id: str,
    last4_contact: str,
    *,
    now: datetime | None = None,
    client_key: str = "global",
) -> dict[str, Any]:
    """
    Public unauthenticated status lookup by Ticket ID + last 4 digits of registered
    mobile OR first 3 characters of registered email.
    Enforces hourly rate limits, temporary 15-minute lockout after 5 failures,
    and returns a single generic error message so ticket existence is never leaked.
    """
    now_dt = utc_now(now)
    clean_ticket = sanitize_text(incident_id or "", max_length=40, field_name="Ticket ID").upper()
    clean_hint = (last4_contact or "").strip()

    with closing(_db.get_connection()) as conn, conn:
        norm_key = _check_and_bump_rate_limit(conn, client_key, now_dt)
        lock_key = f"lock:{norm_key[:40]}:{clean_ticket[:40]}"
        _assert_not_target_locked(conn, lock_key, now_dt)

    valid_hint = (len(clean_hint) == 4 and clean_hint.isdigit()) or len(clean_hint) == 3
    if len(clean_ticket) < 4 or not valid_hint:
        with closing(_db.get_connection()) as conn, conn:
            _record_target_failure(conn, lock_key, now_dt)
        raise ValueError(_GENERIC_LOOKUP_ERROR)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.id, c.incident_id, c.status, c.priority,
                   c.created_at, c.updated_at, c.due_at, c.resolved_at,
                   d.name AS department, dist.name AS district,
                   u.phone, u.email
            FROM complaints c
            JOIN users u ON u.id = c.user_id
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            WHERE UPPER(c.incident_id) = ? AND c.is_deleted = 0
            """,
            (clean_ticket,),
        ).fetchone()

        if row is None or not _matches_last4(row["phone"], row["email"], clean_hint):
            _record_target_failure(conn, lock_key, now_dt)
            conn.commit()
            raise ValueError(_GENERIC_LOOKUP_ERROR)

        conn.execute("DELETE FROM public_status_rate_limits WHERE client_key = ?", (lock_key,))
        upd_rows = conn.execute(
            """
            SELECT field_name, new_status, new_value, created_at
            FROM complaint_updates
            WHERE complaint_id = ?
            ORDER BY id ASC
            """,
            (row["id"],),
        ).fetchall()

    timeline = [_sanitize_timeline_row(u) for u in upd_rows]
    return {
        "incident_id": row["incident_id"],
        "status": row["status"],
        "department": row["department"],
        "district": row["district"] or "",
        "priority": row["priority"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "due_at": row["due_at"],
        "resolved_at": row["resolved_at"],
        "tracking_url": build_ticket_tracking_url(row["incident_id"]),
        "timeline": timeline,
    }
