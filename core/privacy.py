"""
Citizen privacy tools designed with India's Digital Personal Data Protection (DPDP) Act, 2023 in mind:
  - Single-user data export (JSON & CSV) covering profile, complaints, feedback, and supports
  - Account anonymization / deletion preserving de-identified civic governance records and audit logs
  - Configurable data retention purge job (default 730 days)
  - Accurate Privacy Notice matching implemented behavior
"""

from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime, timedelta
import io
import json
import secrets
from typing import Any

from core.config import get_env_int, get_env_str
import core.database as _db
from core.permissions import require
from core.security import hash_password, sanitize_text
from core.utils import format_utc, utc_now


def get_retention_days() -> int:
    return get_env_int("CGS_DATA_RETENTION_DAYS", 730)


def get_grievance_officer_contact() -> str:
    return get_env_str(
        "CGS_GRIEVANCE_OFFICER_CONTACT",
        "Grievance Officer (Placeholder): grievance-officer@example.gov.in | Response window: 7 working days",
    )


def get_privacy_notice_markdown() -> str:
    days = get_retention_days()
    officer = get_grievance_officer_contact()
    return f"""
### Privacy Notice (Designed with the DPDP Act, 2023 in mind)

1. **Consent & Purpose Limitation:** By creating an account and submitting a grievance, you consent to the processing of your contact details (username, name, verified email, optional mobile) and grievance address strictly to route, investigate, and resolve civic complaints and send ticket updates.
2. **Security & Metadata Controls:** Passwords are hashed with Argon2id, citizen accounts require email OTP verification before activation, and uploaded complaint photos are automatically stripped of EXIF/GPS metadata. Automated email alerts send only your **Ticket ID** and **Status**—not descriptions, addresses, phone numbers, or personal names.
3. **Your Data Rights:**
   - **Right to Access & Export:** Signed-in citizens can download their profile, complaints, feedback, and support records in **JSON** or **CSV** under *Privacy & Data Export*.
   - **Right to Correction:** You can update your name, email (re-verified via OTP), mobile number, language, and notification settings anytime from *Notification Settings*.
   - **Right to Erasure / Anonymization:** You may anonymize and close your citizen account at any time. Personal identifiers and street/DIGIPIN details are erased, while de-identified ticket counts and audit records remain for public accountability and SLA tracking.
4. **Data Retention:** Inactive citizen accounts with no activity within **{days} days** are automatically anonymized by the scheduled retention job unless retained for an open grievance or statutory audit obligation.
5. **Minors' Data:** This portal is intended for adults (18+). Grievances concerning a minor should be submitted by a parent or lawful guardian without including unnecessary personal details of the minor in free text; if minor PII is reported, staff or the Grievance Officer can anonymize or remove it on request.
6. **Grievance Officer Contact:** {officer}
"""


def _anonymize_user_in_conn(
    conn,
    uid: int,
    reason: str,
    now_str: str,
    *,
    actor_label: str | None = None,
) -> dict[str, Any]:
    anon_username = f"anon_user_{uid}_{secrets.token_hex(3)}"
    rand_hash, rand_salt = hash_password(secrets.token_urlsafe(32))

    conn.execute(
        """
        UPDATE users
        SET username = ?,
            full_name = 'Anonymized Citizen',
            password_hash = ?,
            salt = ?,
            phone = '',
            email = '',
            email_verified = 0,
            email_notifications = 0,
            in_app_notifications = 0,
            is_active = 0,
            anonymized_at = ?
        WHERE id = ?
        """,
        (anon_username, rand_hash, rand_salt, now_str, uid),
    )
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (now_str, uid),
    )
    conn.execute(
        """
        UPDATE complaints
        SET location = 'Anonymized Area',
            house_no = '',
            street = '',
            landmark = '',
            digipin = '',
            digipin_lat = NULL,
            digipin_lon = NULL,
            digipin_flagged = 0,
            formatted_address = 'Anonymized Area',
            updated_at = ?
        WHERE user_id = ?
        """,
        (now_str, uid),
    )
    conn.execute(
        """
        INSERT INTO moderation_audit_log
            (actor_id, actor_username, target_user_id, target_username, complaint_id, action, reason, created_at)
        VALUES (?, ?, ?, ?, NULL, 'dpdp_account_anonymized', ?, ?)
        """,
        (
            uid if actor_label is None else None,
            actor_label or anon_username,
            uid,
            anon_username,
            reason,
            now_str,
        ),
    )
    return {"anonymized_user_id": uid, "anonymized_username": anon_username, "anonymized_at": now_str}


def purge_expired_personal_data(
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Scheduled 730-day retention job:
    Anonymizes citizen accounts older than `retention_days` that have no recent complaints
    or open grievances, preserving anonymized civic statistics and audit rows.
    """
    days = int(retention_days) if retention_days is not None else get_retention_days()
    if days <= 0:
        return {"anonymized_count": 0, "retention_days": days}

    now_dt = utc_now(now)
    now_str = format_utc(now_dt)
    cutoff_str = format_utc(now_dt - timedelta(days=days))

    anonymized_ids: list[int] = []
    with closing(_db.get_connection()) as conn, conn:
        candidates = conn.execute(
            """
            SELECT u.id
            FROM users u
            WHERE u.role = 'user'
              AND u.anonymized_at IS NULL
              AND COALESCE(u.created_at, '') <> ''
              AND u.created_at < ?
              AND NOT EXISTS (
                  SELECT 1 FROM complaints c
                  WHERE c.user_id = u.id
                    AND c.is_deleted = 0
                    AND (
                        c.updated_at >= ?
                        OR c.status NOT IN ('Resolved', 'Closed', 'Withdrawn')
                    )
              )
            ORDER BY u.id ASC
            """,
            (cutoff_str, cutoff_str),
        ).fetchall()

        for row in candidates:
            uid = int(row["id"])
            _anonymize_user_in_conn(
                conn,
                uid,
                f"Automated {days}-day retention policy anonymization",
                now_str,
                actor_label="system",
            )
            anonymized_ids.append(uid)

    return {
        "anonymized_count": len(anonymized_ids),
        "anonymized_user_ids": anonymized_ids,
        "retention_days": days,
        "cutoff_utc": cutoff_str,
    }


def export_own_data(actor: dict | None, fmt: str = "json") -> dict[str, Any]:
    """
    Export only the authenticated citizen's own profile (without password hashes/salts),
    complaints, feedback, and complaint supports in JSON or CSV.
    """
    require(actor, "export_own_data")
    uid = int(actor["id"])
    clean_fmt = (fmt or "json").strip().lower()
    if clean_fmt not in ("json", "csv"):
        raise ValueError("Export format must be 'json' or 'csv'.")

    with closing(_db.get_connection()) as conn:
        u_row = conn.execute(
            """
            SELECT id, username, full_name, role, preferred_language, phone, email,
                   email_verified, email_notifications, in_app_notifications, created_at
            FROM users WHERE id = ?
            """,
            (uid,),
        ).fetchone()
        if u_row is None:
            raise ValueError("User record not found.")

        comp_rows = conn.execute(
            """
            SELECT c.id, c.incident_id, d.name AS department, c.text, c.location,
                   c.house_no, c.street, c.landmark, c.digipin, c.formatted_address,
                   c.pincode, co.name AS country, st.name AS state,
                   dist.name AS district, mnd.name AS mandal, tv.name AS town_village,
                   ar.name AS area,
                   c.priority, c.status, c.due_at, c.resolved_at, c.created_at, c.updated_at
            FROM complaints c
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN countries co ON co.id = c.country_id
            LEFT JOIN states st ON st.id = c.state_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            LEFT JOIN mandals mnd ON mnd.id = c.mandal_id
            LEFT JOIN towns_villages tv ON tv.id = c.town_village_id
            LEFT JOIN areas ar ON ar.id = c.area_id
            WHERE c.user_id = ? AND c.is_deleted = 0
            ORDER BY c.id ASC
            """,
            (uid,),
        ).fetchall()

        fb_rows = conn.execute(
            """
            SELECT cf.complaint_id, c.incident_id, cf.resolution_cycle, cf.rating,
                   cf.comment, cf.accepted, cf.created_at
            FROM complaint_feedback cf
            JOIN complaints c ON c.id = cf.complaint_id
            WHERE cf.user_id = ?
            ORDER BY cf.id ASC
            """,
            (uid,),
        ).fetchall()

        sup_rows = conn.execute(
            """
            SELECT cs.complaint_id, c.incident_id, cs.created_at
            FROM complaint_supports cs
            JOIN complaints c ON c.id = cs.complaint_id
            WHERE cs.user_id = ?
            ORDER BY cs.id ASC
            """,
            (uid,),
        ).fetchall()

    payload = {
        "exported_at_utc": format_utc(utc_now()),
        "retention_policy_days": get_retention_days(),
        "profile": dict(u_row),
        "complaints": [dict(r) for r in comp_rows],
        "feedback": [dict(r) for r in fb_rows],
        "supports": [dict(r) for r in sup_rows],
    }

    if clean_fmt == "json":
        return {
            "format": "json",
            "content": json.dumps(payload, indent=2),
            "filename": f"dpdp_export_user_{uid}.json",
            "mime_type": "application/json",
            "data": payload,
        }

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "record_type", "incident_id", "department", "country", "state", "district",
        "mandal", "town_village", "area", "pincode", "house_no", "street",
        "landmark", "digipin", "priority", "status", "text_or_comment", "rating_or_detail", "created_at",
    ])
    p = payload["profile"]
    writer.writerow([
        "profile", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "",
        f"username={p['username']}; full_name={p['full_name']}; email={p['email']}",
        f"phone={p['phone']}; lang={p['preferred_language']}", p["created_at"],
    ])
    for c in payload["complaints"]:
        writer.writerow([
            "complaint", c["incident_id"], c["department"],
            c.get("country") or "", c.get("state") or "", c.get("district") or "",
            c.get("mandal") or "", c.get("town_village") or "", c.get("area") or "",
            c.get("pincode") or "", c.get("house_no") or "", c.get("street") or "",
            c.get("landmark") or "", c.get("digipin") or "",
            c["priority"], c["status"], c["text"], c.get("formatted_address") or c["location"], c["created_at"],
        ])
    for f in payload["feedback"]:
        writer.writerow([
            "feedback", f["incident_id"], "", "", "", "", "", "", "", "", "", "", "", "", "",
            "Accepted" if f["accepted"] else "Reopened", f["comment"] or "", f"rating={f['rating']}", f["created_at"],
        ])
    for s in payload["supports"]:
        writer.writerow([
            "support", s["incident_id"], "", "", "", "", "", "", "", "", "", "", "", "", "", "",
            "Supported existing cluster", "", s["created_at"],
        ])

    return {
        "format": "csv",
        "content": buf.getvalue(),
        "filename": f"dpdp_export_user_{uid}.csv",
        "mime_type": "text/csv",
        "data": payload,
    }


def anonymize_own_account(actor: dict | None, reason: str = "") -> dict[str, Any]:
    """Citizen right-to-erasure workflow preserving anonymized civic metrics."""
    require(actor, "export_own_data")
    uid = int(actor["id"])
    clean_reason = sanitize_text(reason or "", max_length=300, field_name="Deletion reason")
    now_str = format_utc(utc_now())

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute("SELECT id, username, role, is_active FROM users WHERE id = ?", (uid,)).fetchone()
        if row is None:
            raise ValueError("Account not found.")
        if row["role"] != "user":
            raise PermissionError("Only citizen accounts may self-anonymize via this workflow.")

        return _anonymize_user_in_conn(
            conn,
            uid,
            clean_reason or "Citizen DPDP account deletion request",
            now_str,
        )
