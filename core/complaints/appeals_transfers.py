"""Withdrawals, transfers, location updates, internal notes, SLA pause/resume, and appeals."""

from contextlib import closing
from datetime import datetime, timedelta

import core.database as _db
from core.locations import build_formatted_address, resolve_location_selection
from core.permissions import require
from core.security import sanitize_text
from core.sla import compute_due_at
from core.utils import format_utc as _fmt_dt, parse_utc, utc_now as _utc_now
from geo.digipin import check_digipin_against_location
from .helpers import (
    _assert_admin_jurisdiction,
    _fetch_complaint_by_id_unscoped,
)
from .queries import get_complaint_detail

def withdraw_complaint(
    actor: dict | None,
    complaint_id: int,
    reason: str,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Citizen withdraws their own complaint:
      - Before assignment ('Submitted', 'Awaiting Assignment', 'Pending'): moves immediately to 'Withdrawn'.
      - After assignment ('Assigned', 'In Progress', 'Reopened'): submits a withdrawal request for Admin review.
    """
    require(actor, "withdraw_complaint")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Withdrawal reason")
    if len(clean_reason) < 5:
        raise ValueError("Withdrawal reason is required (at least 5 characters).")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, user_id, status, assigned_to, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        if int(row["user_id"]) != int(actor["id"]):
            raise PermissionError("You can only withdraw your own complaints.")
        if row["status"] in ("Resolved", "Closed", "Withdrawn"):
            raise ValueError(f"Cannot withdraw a complaint in '{row['status']}' status.")

        old_status = row["status"]
        if old_status in ("Submitted", "Awaiting Assignment", "Pending") and row["assigned_to"] is None:
            conn.execute(
                "UPDATE complaints SET status = 'Withdrawn', assigned_to = NULL, updated_at = ? WHERE id = ?",
                (now_str, int(complaint_id)),
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', ?, 'Withdrawn', ?, 'Withdrawn', 'citizen_withdraw', ?, ?)
                """,
                (int(complaint_id), actor["id"], actor.get("username", ""), old_status, old_status, clean_reason, now_str),
            )
            action_mode = "withdrawn"
        else:
            conn.execute(
                """
                UPDATE complaints
                SET withdrawal_requested = 1, withdrawal_request_reason = ?, withdrawal_requested_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (clean_reason, now_str, now_str, int(complaint_id)),
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'withdrawal_request', ?, ?, 'None', 'Requested', 'citizen_withdraw', ?, ?)
                """,
                (int(complaint_id), actor["id"], actor.get("username", ""), old_status, old_status, clean_reason, now_str),
            )
            action_mode = "requested"

    detail = get_complaint_detail(actor, complaint_id, now=now_dt)
    detail["withdrawal_action"] = action_mode
    return detail


def review_withdrawal_request(
    actor: dict | None,
    complaint_id: int,
    approve: bool,
    reason: str = "",
) -> dict:
    """Admin (in jurisdiction) or Super Admin approves or rejects a post-assignment withdrawal request."""
    require(actor, "transfer_complaint")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Review reason")
    now_str = _fmt_dt(_utc_now())

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, district_id, mandal_id, department_id, status, withdrawal_requested, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if not row["withdrawal_requested"]:
            raise ValueError("No pending withdrawal request on this complaint.")

        old_status = row["status"]
        if approve:
            conn.execute(
                """
                UPDATE complaints
                SET status = 'Withdrawn', assigned_to = NULL, withdrawal_requested = 0, updated_at = ?
                WHERE id = ?
                """,
                (now_str, int(complaint_id)),
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', ?, 'Withdrawn', ?, 'Withdrawn', 'staff_update', ?, ?)
                """,
                (
                    int(complaint_id),
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    old_status,
                    clean_reason or "Withdrawal request approved by Admin",
                    now_str,
                ),
            )
        else:
            conn.execute(
                "UPDATE complaints SET withdrawal_requested = 0, updated_at = ? WHERE id = ?",
                (now_str, int(complaint_id)),
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'withdrawal_request', ?, ?, 'Requested', 'Rejected', 'staff_update', ?, ?)
                """,
                (
                    int(complaint_id),
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    old_status,
                    clean_reason or "Withdrawal request rejected by Admin",
                    now_str,
                ),
            )

    from notifications.service import emit_complaint_event
    emit_complaint_event(
        "status_changed",
        complaint_id,
        status_label="Withdrawn" if approve else old_status,
        detail_note="Withdrawal approved" if approve else "Withdrawal request rejected",
    )
    return get_complaint_detail(actor, complaint_id)


def transfer_complaint(
    actor: dict | None,
    complaint_id: int,
    target_department_id: int,
    reason: str,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Admin (in jurisdiction) or Super Admin transfers a complaint to another department
    with a mandatory reason: resets assignment, recalculates SLA due_at, preserves audit history,
    and notifies the citizen.
    """
    require(actor, "transfer_complaint")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Transfer reason")
    if len(clean_reason) < 5:
        raise ValueError("Transfer reason is required (at least 5 characters).")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.id, c.department_id, d.name AS old_dept_name, c.district_id, c.mandal_id,
                   c.priority, c.status, c.assigned_to, u.username AS old_emp, c.is_deleted,
                   COALESCE(c.total_paused_seconds, 0) AS total_paused_seconds
            FROM complaints c
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN users u ON u.id = c.assigned_to
            WHERE c.id = ?
            """,
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if row["status"] in ("Resolved", "Closed", "Withdrawn"):
            raise ValueError(f"Cannot transfer a {row['status']} complaint.")

        target_dept = conn.execute(
            "SELECT id, name, is_active FROM departments WHERE id = ?",
            (int(target_department_id),),
        ).fetchone()
        if target_dept is None or not target_dept["is_active"]:
            raise ValueError("Target department does not exist or is inactive.")
        if int(target_dept["id"]) == int(row["department_id"]):
            raise ValueError("Select a different department for transfer.")

        new_due = compute_due_at(conn, int(target_department_id), row["priority"], now_dt)
        old_status = row["status"]
        new_status = "Awaiting Assignment"

        conn.execute(
            """
            UPDATE complaints
            SET department_id = ?, assigned_to = NULL, assigned_by = NULL, assigned_at = NULL,
                accepted_at = NULL, status = ?, due_at = ?, escalation_level = 0, updated_at = ?
            WHERE id = ?
            """,
            (int(target_department_id), new_status, new_due, now_str, int(complaint_id)),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'department', ?, ?, ?, ?, 'staff_transfer', ?, ?)
            """,
            (
                int(complaint_id),
                actor["id"],
                actor.get("username", ""),
                old_status,
                new_status,
                row["old_dept_name"],
                target_dept["name"],
                f"Transferred department: {clean_reason}",
                now_str,
            ),
        )
        if row["assigned_to"] is not None:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'assigned_to', ?, ?, ?, 'Unassigned', 'staff_transfer', ?, ?)
                """,
                (
                    int(complaint_id),
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    new_status,
                    row["old_emp"] or "Assigned",
                    f"Reset assignment due to department transfer to {target_dept['name']}",
                    now_str,
                ),
            )

    from notifications.service import emit_complaint_event
    emit_complaint_event("complaint_transferred", complaint_id, status_label=new_status)
    return get_complaint_detail(actor, complaint_id, now=now_dt)


def update_complaint_location(
    actor: dict | None,
    complaint_id: int,
    *,
    reason: str,
    country_id: int | None = None,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    area_id: int | None = None,
    pincode: str | None = None,
    now: datetime | None = None,
) -> dict:
    """
    Admin (within jurisdiction) or Super Admin corrects a wrongly chosen area or district
    with a mandatory audit-logged reason (>= 5 chars).
    If district_id changes, resets assignment & SLA and re-routes to the new district's Admin.
    """
    require(actor, "edit_complaint_fields")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Location correction reason")
    if len(clean_reason) < 5:
        raise ValueError("A reason (at least 5 characters) is required to correct complaint location.")

    resolved = resolve_location_selection(
        pincode=pincode,
        country_id=country_id,
        state_id=state_id,
        district_id=district_id,
        mandal_id=mandal_id,
        town_village_id=town_village_id,
        area_id=area_id,
    )
    if resolved["district_id"] is None:
        raise ValueError("Target district is required.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.*, d_old.name AS old_district_name, ar_old.name AS old_area_name,
                   u_emp.username AS old_emp_username
            FROM complaints c
            LEFT JOIN districts d_old ON d_old.id = c.district_id
            LEFT JOIN areas ar_old ON ar_old.id = c.area_id
            LEFT JOIN users u_emp ON u_emp.id = c.assigned_to
            WHERE c.id = ?
            """,
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if row["status"] in ("Resolved", "Closed", "Withdrawn"):
            raise ValueError(f"Cannot edit location on a {row['status']} complaint.")

        old_dist_id = row["district_id"]
        new_dist_id = resolved["district_id"]
        dist_changed = old_dist_id != new_dist_id

        dp_info = check_digipin_against_location(
            row["digipin"],
            resolved.get("latitude"),
            resolved.get("longitude"),
        )
        dp_flagged = 1 if dp_info.get("flagged") else 0
        eff_lat = row["digipin_lat"] if row["digipin_lat"] is not None else resolved.get("latitude")
        eff_lon = row["digipin_lon"] if row["digipin_lon"] is not None else resolved.get("longitude")

        new_formatted = build_formatted_address(
            house_no=row["house_no"] or "",
            street=row["street"] or "",
            landmark=row["landmark"] or "",
            area_name=resolved.get("area_name") or "",
            town_village_name=resolved.get("town_village_name") or "",
            mandal_name=resolved.get("mandal_name") or "",
            district_name=resolved.get("district_name") or "",
            state_name=resolved.get("state_name") or "",
            pincode=resolved.get("pincode") or "",
            country_name=resolved.get("country_name") or "",
            digipin=row["digipin"] or "",
        )

        old_status = row["status"]
        new_status = "Awaiting Assignment" if dist_changed else old_status
        new_assigned_to = None if dist_changed else row["assigned_to"]
        new_assigned_by = None if dist_changed else row["assigned_by"]
        new_assigned_at = None if dist_changed else row["assigned_at"]
        new_accepted_at = None if dist_changed else row["accepted_at"]
        new_due = (
            compute_due_at(conn, row["department_id"], row["priority"], now_dt)
            if dist_changed
            else row["due_at"]
        )

        conn.execute(
            """
            UPDATE complaints
            SET country_id = ?, state_id = ?, district_id = ?, mandal_id = ?,
                town_village_id = ?, area_id = ?, pincode = ?,
                formatted_address = ?, location = ?,
                latitude = ?, longitude = ?, digipin_flagged = ?,
                status = ?, assigned_to = ?, assigned_by = ?, assigned_at = ?, accepted_at = ?,
                due_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                resolved["country_id"] or 1,
                resolved["state_id"],
                new_dist_id,
                resolved["mandal_id"],
                resolved["town_village_id"],
                resolved["area_id"],
                resolved["pincode"] or "",
                new_formatted,
                new_formatted or row["location"],
                float(eff_lat) if eff_lat is not None else None,
                float(eff_lon) if eff_lon is not None else None,
                dp_flagged,
                new_status,
                new_assigned_to,
                new_assigned_by,
                new_assigned_at,
                new_accepted_at,
                new_due,
                now_str,
                int(complaint_id),
            ),
        )

        old_loc_lbl = f"{row['old_district_name'] or ''} / {row['old_area_name'] or ''} ({row['pincode'] or ''})".strip()
        new_loc_lbl = f"{resolved['district_name']} / {resolved['area_name']} ({resolved['pincode']})".strip()
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'location', ?, ?, ?, ?, 'staff_location_fix', ?, ?)
            """,
            (
                int(complaint_id),
                actor["id"],
                actor.get("username", ""),
                old_status,
                new_status,
                old_loc_lbl,
                new_loc_lbl,
                f"Location corrected: {clean_reason}",
                now_str,
            ),
        )
        if dist_changed and row["assigned_to"] is not None:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'assigned_to', ?, ?, ?, 'Unassigned', 'staff_location_fix', ?, ?)
                """,
                (
                    int(complaint_id),
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    new_status,
                    row["old_emp_username"] or "Assigned",
                    f"Re-routed to {resolved['district_name']} district Admin queue",
                    now_str,
                ),
            )

    from notifications.service import emit_complaint_event
    emit_complaint_event(
        "status_changed",
        complaint_id,
        status_label=new_status,
        detail_note=f"Address/jurisdiction updated to {resolved['district_name']}",
    )
    return _fetch_complaint_by_id_unscoped(complaint_id, now=now_dt)


def add_internal_note(actor: dict | None, complaint_id: int, note: str) -> dict:
    """
    Add a confidential internal staff note visible ONLY to assigned employee,
    jurisdiction admin, and super_admin — never exposed to citizens.
    """
    require(actor, "add_internal_note")
    clean_note = sanitize_text(note or "", max_length=1000, field_name="Internal note")
    if len(clean_note) < 2:
        raise ValueError("Internal note must be at least 2 characters.")

    # Enforce view scope (assigned employee, jurisdiction admin, or super_admin)
    get_complaint_detail(actor, int(complaint_id))
    now_str = _fmt_dt(_utc_now())

    with closing(_db.get_connection()) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO complaint_notes (complaint_id, author_id, author_username, author_role, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(complaint_id), actor["id"], actor.get("username", ""), actor.get("role", ""), clean_note, now_str),
        )
        row = conn.execute("SELECT * FROM complaint_notes WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def pause_complaint_sla(
    actor: dict | None,
    complaint_id: int,
    reason: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Pause a complaint's SLA clock with mandatory reason (>= 5 chars) & audit log."""
    require(actor, "pause_sla")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="SLA pause reason")
    if len(clean_reason) < 5:
        raise ValueError("Pausing SLA requires a mandatory reason (at least 5 characters).")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, status, district_id, department_id, mandal_id, sla_paused_at, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if row["status"] in ("Resolved", "Closed", "Withdrawn"):
            raise ValueError("Cannot pause SLA on a Resolved, Closed, or Withdrawn complaint.")
        if row["status"] == "Paused" or row["sla_paused_at"] is not None:
            raise ValueError("SLA is already paused on this complaint.")

        old_status = row["status"]
        conn.execute(
            "UPDATE complaints SET status = 'Paused', sla_paused_at = ?, updated_at = ? WHERE id = ?",
            (now_str, now_str, int(complaint_id)),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'sla_pause', ?, 'Paused', ?, 'Paused', 'staff_update', ?, ?)
            """,
            (int(complaint_id), actor["id"], actor.get("username", ""), old_status, old_status, clean_reason, now_str),
        )
    return get_complaint_detail(actor, int(complaint_id), now=now_dt)


def resume_complaint_sla(
    actor: dict | None,
    complaint_id: int,
    reason: str = "Resumed work after pause",
    *,
    now: datetime | None = None,
) -> dict:
    """
    Resume a paused SLA timer, extending `due_at` forward by exact paused duration
    so paused time never counts toward SLA overdue/breaches.
    """
    require(actor, "pause_sla")
    clean_reason = sanitize_text(reason or "Resumed work after pause", max_length=500, field_name="Resume note")
    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT id, status, district_id, department_id, mandal_id, assigned_to,
                   due_at, sla_paused_at, COALESCE(total_paused_seconds, 0) AS total_paused_seconds, is_deleted
            FROM complaints WHERE id = ?
            """,
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if row["status"] != "Paused" or row["sla_paused_at"] is None:
            raise ValueError("Complaint SLA is not currently paused.")

        paused_dt = parse_utc(row["sla_paused_at"]) or now_dt
        paused_secs = max(0, int((now_dt - paused_dt).total_seconds()))
        new_total_paused = int(row["total_paused_seconds"]) + paused_secs
        due_dt = parse_utc(row["due_at"])
        new_due_str = _fmt_dt(due_dt + timedelta(seconds=paused_secs)) if due_dt is not None else row["due_at"]
        prev_row = conn.execute(
            """
            SELECT old_status FROM complaint_updates
            WHERE complaint_id = ? AND field_name = 'sla_pause'
            ORDER BY id DESC LIMIT 1
            """,
            (int(complaint_id),),
        ).fetchone()
        prior_status = str(prev_row["old_status"] or "").strip() if prev_row else ""
        if prior_status and prior_status not in ("Paused", "Resolved", "Closed", "Withdrawn"):
            resumed_status = prior_status
        else:
            resumed_status = "In Progress" if row["assigned_to"] is not None else "Awaiting Assignment"

        conn.execute(
            """
            UPDATE complaints
            SET status = ?, sla_paused_at = NULL, total_paused_seconds = ?, due_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (resumed_status, new_total_paused, new_due_str, now_str, int(complaint_id)),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'sla_resume', 'Paused', ?, 'Paused', ?, 'staff_update', ?, ?)
            """,
            (
                int(complaint_id),
                actor["id"],
                actor.get("username", ""),
                resumed_status,
                resumed_status,
                f"{clean_reason} (+{round(paused_secs / 3600.0, 2)}h shifted)",
                now_str,
            ),
        )
    return get_complaint_detail(actor, int(complaint_id), now=now_dt)


def submit_complaint_appeal(
    actor: dict | None,
    complaint_id: int,
    reason: str,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Citizen appeals a 'Closed' complaint ONCE per ticket to their District Super Admin.
    Skips vacant District Super Admin to State Head cleanly for notifications.
    """
    require(actor, "appeal_complaint")
    clean_reason = sanitize_text(reason or "", max_length=1000, field_name="Appeal reason")
    if len(clean_reason) < 10:
        raise ValueError("Appeal reason must be at least 10 characters long.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        comp = conn.execute(
            "SELECT id, incident_id, user_id, status, district_id, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if comp is None or comp["is_deleted"] or int(comp["user_id"]) != int(actor["id"]):
            raise PermissionError("You can only appeal your own non-deleted complaints.")
        if comp["status"] != "Closed":
            raise ValueError("Only Closed complaints can be appealed.")
        existing = conn.execute(
            "SELECT id FROM complaint_appeals WHERE complaint_id = ?",
            (int(complaint_id),),
        ).fetchone()
        if existing is not None:
            raise ValueError("An appeal has already been submitted for this complaint.")

        cur = conn.execute(
            """
            INSERT INTO complaint_appeals (complaint_id, user_id, reason, status, created_at)
            VALUES (?, ?, ?, 'Pending', ?)
            """,
            (int(complaint_id), int(actor["id"]), clean_reason, now_str),
        )
        appeal_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'appeal', 'Closed', 'Closed', 'None', 'Appeal Pending', 'citizen_feedback', ?, ?)
            """,
            (int(complaint_id), int(actor["id"]), actor.get("username", ""), clean_reason, now_str),
        )
        from core.auth import _find_next_active_supervisor_ids, _insert_staff_notification_in_conn

        targets = _find_next_active_supervisor_ids(
            conn, district_id=comp["district_id"], min_role="super_admin"
        )
        for tgt in targets:
            _insert_staff_notification_in_conn(
                conn,
                user_id=tgt["id"],
                target_role=tgt["role"],
                title=f"Citizen Appeal Submitted: #{comp['incident_id']}",
                message=f"Citizen appealed Closed ticket #{comp['incident_id']}: {clean_reason[:120]}",
                event_type="complaint_appeal",
                now_str=now_str,
            )
        row = conn.execute("SELECT * FROM complaint_appeals WHERE id = ?", (appeal_id,)).fetchone()
    return dict(row)


def decide_complaint_appeal(
    actor: dict | None,
    appeal_id: int,
    decision: str,
    decision_note: str,
    *,
    now: datetime | None = None,
) -> dict:
    """
    District Super Admin reviews & decides a Pending citizen appeal:
      - 'Upheld_Reopened': moves Closed ticket -> Reopened (unassigned, fresh SLA)
      - 'Rejected': keeps Closed and records decision note
    """
    require(actor, "override_complaint_status")
    if decision not in ("Upheld_Reopened", "Rejected"):
        raise ValueError("Decision must be 'Upheld_Reopened' or 'Rejected'.")
    clean_note = sanitize_text(decision_note or "", max_length=1000, field_name="Appeal decision note")
    if len(clean_note) < 5:
        raise ValueError("Appeal decision note must be at least 5 characters long.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        ap = conn.execute("SELECT * FROM complaint_appeals WHERE id = ?", (int(appeal_id),)).fetchone()
        if ap is None:
            raise ValueError(f"Appeal {appeal_id} not found.")
        if ap["status"] != "Pending":
            raise ValueError("Appeal has already been decided.")

        comp = conn.execute(
            "SELECT id, incident_id, user_id, department_id, district_id, mandal_id, priority, status, is_deleted "
            "FROM complaints WHERE id = ?",
            (int(ap["complaint_id"]),),
        ).fetchone()
        if comp is None or comp["is_deleted"]:
            raise ValueError("Associated complaint not found.")
        _assert_admin_jurisdiction(
            conn, actor, comp["district_id"], comp["department_id"], mandal_id=comp["mandal_id"]
        )

        conn.execute(
            """
            UPDATE complaint_appeals
            SET status = ?, decision_note = ?, reviewed_by = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (decision, clean_note, actor["id"], now_str, int(appeal_id)),
        )
        new_comp_status = "Reopened" if decision == "Upheld_Reopened" else comp["status"]
        if decision == "Upheld_Reopened":
            new_due = compute_due_at(conn, comp["department_id"], comp["priority"], now_dt)
            conn.execute(
                """
                UPDATE complaints
                SET status = 'Reopened', assigned_to = NULL, assigned_by = NULL,
                    escalation_level = 0, resolved_at = NULL,
                    due_at = ?, reopen_count = COALESCE(reopen_count, 0) + 1, updated_at = ?
                WHERE id = ?
                """,
                (new_due, now_str, int(comp["id"])),
            )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'appeal_decision', ?, ?, 'Appeal Pending', ?, 'admin_override', ?, ?)
            """,
            (
                int(comp["id"]),
                actor["id"],
                actor.get("username", ""),
                comp["status"],
                new_comp_status,
                decision,
                clean_note,
                now_str,
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs
                (actor_id, actor, action, target_type, target_id, old_value, new_value, reason, created_at)
            VALUES (?, ?, 'DECIDE_APPEAL', 'complaint_appeal', ?, 'Pending', ?, ?, ?)
            """,
            (actor["id"], actor.get("username", ""), str(appeal_id), decision, clean_note, now_str),
        )
        row = conn.execute("SELECT * FROM complaint_appeals WHERE id = ?", (int(appeal_id),)).fetchone()

    from notifications.service import emit_complaint_event
    emit_complaint_event(
        "complaint_appeal",
        int(comp["id"]),
        status_label=new_comp_status,
        detail_note=f"Appeal {decision}: {clean_note}",
    )
    return dict(row)

