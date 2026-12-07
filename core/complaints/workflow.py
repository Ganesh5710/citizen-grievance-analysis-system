"""Complaint status updates, citizen feedback/reopen, soft delete, overrides, and bulk close."""

from contextlib import closing
from datetime import datetime

from core.clusters import resolve_group_on_primary_resolution_in_conn
import core.database as _db
from core.images import (
    MAX_IMAGES_PER_COMPLAINT,
    prepare_images,
    save_prepared_images_in_conn,
)
from core.permissions import require
from core.security import sanitize_text
from core.sla import AUTO_CLOSE_DAYS, compute_due_at
from core.utils import format_utc as _fmt_dt, parse_utc, utc_now as _utc_now
from .helpers import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    _assert_admin_jurisdiction,
)
from .queries import get_complaint_detail

def update_complaint(
    user: dict | None,
    complaint_id: int,
    new_status: str | None = None,
    remark: str = "",
    department_id: int | None = None,
    priority: str | None = None,
    override_reason: str = "",
    after_files: list | tuple | None = None,
) -> None:
    """
    Update complaint status/remark (employee only when assigned to them; admin within
    own jurisdiction; super_admin on all) and/or department/priority (admin & super_admin ONLY).
    - Admin / Super Admin overriding status requires a mandatory override reason (>= 5 chars).
    - Resolving requires a closing remark >= 10 characters.
    - Changing priority or department recalculates SLA due_at.
    """
    require(user, "update_task_status")

    if department_id is not None or priority is not None:
        require(user, "edit_complaint_fields")

    if new_status is not None and new_status not in VALID_STATUSES:
        raise ValueError(
            f"Invalid status '{new_status}'. Must be one of: {', '.join(VALID_STATUSES)}."
        )
    if priority is not None and priority not in VALID_PRIORITIES:
        raise ValueError(
            f"Invalid priority '{priority}'. Must be one of: {', '.join(VALID_PRIORITIES)}."
        )

    clean_remark = sanitize_text(remark, max_length=1000, field_name="Remark")
    clean_override = sanitize_text(override_reason or "", max_length=500, field_name="Override reason")
    effective_reason = clean_override or clean_remark

    if new_status in ("Resolved", "Closed") and len(clean_remark) < 10 and len(clean_override) < 10:
        if new_status == "Resolved" or user.get("role") == "employee":
            raise ValueError(
                "Resolving a complaint requires a closing remark of at least 10 characters."
            )

    after_list = list(after_files) if after_files else []
    prepared_after = prepare_images(after_list) if after_list else []

    now_dt = _utc_now()
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.incident_id, c.text, c.duration_hours, c.duration_matched_text,
                   c.status, c.department_id, c.district_id, c.mandal_id, c.priority, c.assigned_to,
                   c.due_at, c.resolved_at, c.created_at, c.reopen_count, c.is_deleted,
                   d.name AS dept_name,
                   emp.username AS old_emp_username
            FROM complaints c
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN users emp ON emp.id = c.assigned_to
            WHERE c.id = ?
            """,
            (complaint_id,),
        ).fetchone()

        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")

        if user.get("role") == "employee":
            if user.get("department_id") is None or row["department_id"] != user.get("department_id"):
                raise PermissionError("Employees can only update complaints in their own department.")
            if row["assigned_to"] != user.get("id"):
                raise PermissionError("Employees can only update complaints assigned to them.")
            if row["district_id"] is not None and (
                user.get("district_id") is None or int(user["district_id"]) != int(row["district_id"])
            ):
                raise PermissionError("Employees can only update complaints in their jurisdiction.")
        elif user.get("role") in ("admin", "super_admin"):
            _assert_admin_jurisdiction(
                conn, user, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
            )

        old_status = row["status"]
        old_dept_id = row["department_id"]
        old_dept_name = row["dept_name"]
        old_priority = row["priority"]

        target_status = new_status if new_status is not None else old_status
        target_dept_id = department_id if department_id is not None else old_dept_id
        target_priority = priority if priority is not None else old_priority

        is_admin_override = (
            user.get("role") in ("admin", "super_admin")
            and new_status is not None
            and target_status != old_status
        )
        if is_admin_override and len(effective_reason) < 5:
            raise ValueError("Admin status override requires a mandatory reason (at least 5 characters).")

        new_dept_name = old_dept_name
        if target_dept_id != old_dept_id:
            dept_row = conn.execute(
                "SELECT id, name FROM departments WHERE id = ?",
                (target_dept_id,),
            ).fetchone()
            if dept_row is None:
                raise ValueError(f"Department with id {target_dept_id} not found.")
            new_dept_name = dept_row["name"]

        # Recalculate due_at when priority or department changes
        target_due_at = row["due_at"]
        if target_dept_id != old_dept_id or target_priority != old_priority or target_due_at is None:
            target_due_at = compute_due_at(conn, target_dept_id, target_priority, row["created_at"])

        # Handle resolved_at transitions
        target_resolved_at = row["resolved_at"]
        if target_status == "Resolved" and old_status != "Resolved":
            target_resolved_at = now_str
        elif target_status == "Closed" and target_resolved_at is None:
            target_resolved_at = now_str
        elif target_status not in ("Resolved", "Closed"):
            target_resolved_at = None

        # Department change always clears assignment and returns to Awaiting Assignment
        target_assigned_to = row["assigned_to"]
        target_assigned_at = None
        new_assignee = None
        dept_changed = target_dept_id != old_dept_id
        if dept_changed:
            target_assigned_to = None
            target_assigned_at = None
            if target_status in ("Assigned", "In Progress", "Pending"):
                target_status = "Awaiting Assignment"

        audit_rows: list[tuple[str, str, str, str, str]] = []
        status_src = "admin_override" if is_admin_override else "staff_update"
        if target_status != old_status or (
            not dept_changed and target_priority == old_priority and effective_reason
        ):
            audit_rows.append(("status", old_status, target_status, effective_reason, status_src))

        if dept_changed:
            audit_rows.append(("department", old_dept_name, new_dept_name, effective_reason, "staff_update"))

        if target_priority != old_priority:
            audit_rows.append(("priority", old_priority, target_priority, effective_reason, "staff_update"))
            conn.execute(
                """
                INSERT INTO priority_feedback_log
                    (complaint_id, incident_id, text, duration_hours, matched_text,
                     corrected_priority, corrected_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    complaint_id,
                    row["incident_id"],
                    row["text"],
                    row["duration_hours"],
                    row["duration_matched_text"] or "",
                    target_priority,
                    user["id"],
                    now_str,
                ),
            )

        if not audit_rows:
            audit_rows.append(("status", old_status, target_status, effective_reason, status_src))

        for field_name, old_val, new_val, row_remark, row_src in audit_rows:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    complaint_id,
                    user["id"],
                    user.get("username", ""),
                    field_name,
                    old_status,
                    target_status,
                    old_val,
                    new_val,
                    row_src,
                    row_remark,
                    now_str,
                ),
            )

        if dept_changed:
            old_emp_name = row["old_emp_username"] or "Unassigned"
            new_emp_name = new_assignee["username"] if new_assignee else "Unassigned"
            if old_emp_name != new_emp_name or row["assigned_to"] is not None:
                conn.execute(
                    """
                    INSERT INTO complaint_updates
                        (complaint_id, employee_id, actor_label, field_name,
                         old_status, new_status, old_value, new_value, source, remark, created_at)
                    VALUES (?, NULL, 'system', 'assigned_to', ?, ?, ?, ?, 'system', ?, ?)
                    """,
                    (
                        complaint_id,
                        target_status,
                        target_status,
                        old_emp_name,
                        new_emp_name,
                        f"Updated assignment after department change to {new_dept_name}",
                        now_str,
                    ),
                )

        if dept_changed:
            conn.execute(
                """
                UPDATE complaints
                SET status = ?, department_id = ?, priority = ?, due_at = ?,
                    assigned_to = ?, assigned_at = ?, resolved_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    target_status,
                    target_dept_id,
                    target_priority,
                    target_due_at,
                    target_assigned_to,
                    target_assigned_at,
                    target_resolved_at,
                    now_str,
                    complaint_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE complaints
                SET status = ?, priority = ?, due_at = ?, resolved_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    target_status,
                    target_priority,
                    target_due_at,
                    target_resolved_at,
                    now_str,
                    complaint_id,
                ),
            )

        if prepared_after:
            existing_after = conn.execute(
                "SELECT COUNT(*) FROM complaint_images WHERE complaint_id = ? AND is_removed = 0 AND photo_stage = 'after'",
                (complaint_id,),
            ).fetchone()[0]
            if existing_after + len(prepared_after) > MAX_IMAGES_PER_COMPLAINT:
                raise ValueError(
                    f"Maximum {MAX_IMAGES_PER_COMPLAINT} after-photos allowed per complaint."
                )
            save_prepared_images_in_conn(
                conn, user, complaint_id, target_status, prepared_after, now=now_str, photo_stage="after"
            )

        if target_status == "Resolved" and old_status != "Resolved":
            resolve_group_on_primary_resolution_in_conn(
                conn, complaint_id, effective_reason, now_str
            )

    if target_status != old_status:
        from notifications.service import emit_complaint_event
        ev = "complaint_resolved" if target_status == "Resolved" else "status_changed"
        emit_complaint_event(ev, complaint_id, status_label=target_status)


def update_task_status(
    actor: dict | None,
    complaint_id: int,
    new_status: str | None = None,
    remark: str = "",
    override_reason: str = "",
    after_files: list | tuple | None = None,
    department_id: int | None = None,
    priority: str | None = None,
) -> dict:
    """Service API for employee status/remark/after-photo updates or admin status overrides."""
    update_complaint(
        actor,
        complaint_id,
        new_status=new_status,
        remark=remark,
        department_id=department_id,
        priority=priority,
        override_reason=override_reason,
        after_files=after_files,
    )
    return get_complaint_detail(actor, complaint_id)


def submit_feedback(
    actor: dict | None,
    complaint_id: int,
    accepted: bool,
    rating: int,
    comment: str = "",
    now: datetime | None = None,
) -> dict:
    """
    Citizen feedback on their own Resolved complaint (within 7 days, once per resolution cycle):
      - accepted=True  ("Confirm resolved"): sets status='Closed'.
      - accepted=False ("Not resolved"): requires comment, sets status='Reopened',
        increments reopen_count, resets escalation_level=0, recalculates due_at from now,
        and returns complaint to the same active employee (or unassigned queue).
    """
    require(actor, "submit_feedback")

    if not isinstance(rating, int) or isinstance(rating, bool) or not (1 <= rating <= 5):
        raise ValueError("Rating must be an integer between 1 and 5.")

    clean_comment = sanitize_text(comment, max_length=1000, field_name="Feedback comment")
    if not accepted and len(clean_comment) < 3:
        raise ValueError("Please provide a comment explaining why the issue is not resolved.")

    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT id, user_id, department_id, priority, status, assigned_to,
                   resolved_at, reopen_count, is_deleted
            FROM complaints
            WHERE id = ?
            """,
            (complaint_id,),
        ).fetchone()
        if row is None or row["is_deleted"] or row["user_id"] != actor.get("id"):
            raise PermissionError("You can only submit feedback on your own complaints.")
        if row["status"] != "Resolved":
            raise ValueError("Feedback can only be submitted when a complaint is Resolved.")

        resolved_dt = parse_utc(row["resolved_at"])
        if resolved_dt is not None:
            if (now_dt - resolved_dt).total_seconds() > AUTO_CLOSE_DAYS * 86400:
                raise ValueError("The 7-day feedback window for this resolution has expired.")

        cycle = int(row["reopen_count"] or 0)
        dup = conn.execute(
            "SELECT 1 FROM complaint_feedback WHERE complaint_id = ? AND resolution_cycle = ?",
            (complaint_id, cycle),
        ).fetchone()
        if dup is not None:
            raise ValueError("Feedback has already been submitted for this resolution.")

        conn.execute(
            """
            INSERT INTO complaint_feedback
                (complaint_id, user_id, resolution_cycle, rating, comment, accepted, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (complaint_id, actor["id"], cycle, rating, clean_comment, 1 if accepted else 0, now_str),
        )

        if accepted:
            conn.execute(
                "UPDATE complaints SET status = 'Closed', updated_at = ? WHERE id = ?",
                (now_str, complaint_id),
            )
            remark_msg = f"Citizen confirmed resolution (Rating: {rating}/5)."
            if clean_comment:
                remark_msg += f" {clean_comment}"
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', 'Resolved', 'Closed',
                        'Resolved', 'Closed', 'citizen_feedback', ?, ?)
                """,
                (complaint_id, actor["id"], actor.get("username", ""), remark_msg, now_str),
            )
        else:
            new_reopen_count = cycle + 1
            new_due_at = compute_due_at(conn, row["department_id"], row["priority"], now_dt)

            # Return to the same employee if still active in the department; otherwise unassigned
            keep_assigned = None
            if row["assigned_to"] is not None:
                emp = conn.execute(
                    "SELECT id FROM users WHERE id = ? AND role = 'employee' AND is_active = 1 AND department_id = ?",
                    (row["assigned_to"], row["department_id"]),
                ).fetchone()
                if emp is not None:
                    keep_assigned = emp["id"]

            conn.execute(
                """
                UPDATE complaints
                SET status = 'Reopened',
                    reopen_count = ?,
                    due_at = ?,
                    escalation_level = 0,
                    resolved_at = NULL,
                    assigned_to = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_reopen_count, new_due_at, keep_assigned, now_str, complaint_id),
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', 'Resolved', 'Reopened',
                        'Resolved', 'Reopened', 'citizen_feedback', ?, ?)
                """,
                (
                    complaint_id,
                    actor["id"],
                    actor.get("username", ""),
                    f"Reopened by citizen (Rating: {rating}/5): {clean_comment}",
                    now_str,
                ),
            )

    if not accepted:
        from notifications.service import emit_complaint_event
        emit_complaint_event("complaint_reopened", complaint_id, status_label="Reopened")

    return get_complaint_detail(actor, complaint_id, now=now_dt)


def delete_complaint(user: dict | None, complaint_id: int, reason: str = "") -> None:
    """
    Soft-delete a complaint inside District Super Admin's district with a mandatory reason (>= 5 chars)
    and write audit rows to complaint_updates and audit_logs.
    """
    require(user, "delete_complaint")

    clean_reason = sanitize_text(reason, max_length=500, field_name="Deletion reason")
    if len(clean_reason) < 5:
        raise ValueError("Soft-deleting a complaint requires a mandatory reason (at least 5 characters).")
    now_str = _fmt_dt(_utc_now())

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, status, district_id, department_id, mandal_id, is_deleted FROM complaints WHERE id = ?",
            (complaint_id,),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        _assert_admin_jurisdiction(
            conn, user, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )

        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'deleted', ?, ?, 'Active', 'Deleted', 'staff_update', ?, ?)
            """,
            (
                complaint_id,
                user["id"],
                user.get("username", ""),
                row["status"],
                row["status"],
                clean_reason,
                now_str,
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs
                (actor_id, actor, action, target_type, target_id, old_value, new_value, reason, created_at)
            VALUES (?, ?, 'SOFT_DELETE_COMPLAINT', 'complaint', ?, 'Active', 'Deleted', ?, ?)
            """,
            (user["id"], user.get("username", ""), str(complaint_id), clean_reason, now_str),
        )
        conn.execute(
            "UPDATE complaints SET is_deleted = 1, updated_at = ? WHERE id = ?",
            (now_str, complaint_id),
        )


def override_complaint_status(
    actor: dict | None,
    complaint_id: int,
    new_status: str,
    reason: str,
) -> dict:
    """District Super Admin explicit status override with mandatory audit reason (>= 5 chars)."""
    require(actor, "override_complaint_status")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Override reason")
    if len(clean_reason) < 5:
        raise ValueError("District Super Admin status override requires a mandatory reason (at least 5 characters).")
    if new_status == "Resolved" and len(clean_reason) < 10:
        raise ValueError("Overriding status to Resolved requires a closing reason of at least 10 characters.")
    update_complaint(
        actor,
        complaint_id,
        new_status=new_status,
        remark=clean_reason,
        override_reason=clean_reason,
    )
    return get_complaint_detail(actor, complaint_id)


def bulk_close_complaints(
    actor: dict | None,
    complaint_ids: list[int],
    remark: str,
) -> dict:
    """Batch close multiple complaints (Admin / District Super Admin) with mandatory closing remark >= 10 chars."""
    require(actor, "edit_complaint_fields")
    clean_rem = sanitize_text(remark or "", max_length=1000, field_name="Closing remark")
    if len(clean_rem) < 10:
        raise ValueError("Bulk close requires a closing remark of at least 10 characters.")
    closed: list[int] = []
    errors: list[tuple[int, str]] = []
    for cid in complaint_ids:
        try:
            update_complaint(actor, int(cid), new_status="Closed", remark=clean_rem, override_reason=clean_rem)
            closed.append(int(cid))
        except Exception as exc:
            errors.append((int(cid), str(exc)))
    return {"closed": closed, "errors": errors}

