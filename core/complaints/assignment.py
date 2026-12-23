"""Complaint assignment, self-claim, acceptance, and bulk assignment."""

from contextlib import closing

import core.database as _db
from core.permissions import require
from core.security import sanitize_text
from core.utils import format_utc as _fmt_dt, utc_now as _utc_now
from .helpers import (
    _assert_admin_jurisdiction,
)
from .queries import get_complaint_detail

def claim_complaint(actor: dict | None, complaint_id: int) -> dict:
    """
    Allow an active employee to claim an unassigned complaint in their own department
    and district ONLY when an Admin/Super Admin has enabled allow_self_claim for that district.
    Disabled by default (self-claim forbidden outside admin assignment flow).
    """
    require(actor, "claim_complaint")

    now_str = _fmt_dt(_utc_now())
    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.id, c.department_id, c.district_id, c.mandal_id, c.status,
                   c.assigned_to, c.is_deleted,
                   COALESCE(d.allow_self_claim, 0) AS allow_self_claim
            FROM complaints c
            LEFT JOIN districts d ON d.id = c.district_id
            WHERE c.id = ?
            """,
            (complaint_id,),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        if not int(row["allow_self_claim"] or 0):
            raise PermissionError(
                "Self-claim is disabled for this district; tasks must be assigned by an Admin."
            )
        if actor.get("department_id") is None or row["department_id"] != actor.get("department_id"):
            raise PermissionError("You can only claim complaints in your own department.")
        if row["district_id"] is not None:
            if actor.get("district_id") is None or int(actor["district_id"]) != int(row["district_id"]):
                raise PermissionError("You can only claim complaints in your own district.")
            if actor.get("mandal_id") is not None and row["mandal_id"] is not None:
                if int(actor["mandal_id"]) != int(row["mandal_id"]):
                    raise PermissionError("You can only claim complaints in your own mandal.")
        if row["assigned_to"] is not None:
            raise ValueError("Complaint is already assigned.")
        if row["status"] in ("Resolved", "Closed", "Withdrawn", "Paused"):
            raise ValueError(f"Cannot claim a {row['status']} complaint.")

        old_status = row["status"]
        new_status = "Assigned" if old_status in ("Awaiting Assignment", "Pending", "Submitted") else old_status

        conn.execute(
            """
            UPDATE complaints
            SET assigned_to = ?, assigned_at = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (actor["id"], now_str, new_status, now_str, complaint_id),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'assigned_to', ?, ?, 'Unassigned', ?, 'staff_update', ?, ?)
            """,
            (
                complaint_id,
                actor["id"],
                actor.get("username", ""),
                old_status,
                new_status,
                actor.get("username", ""),
                "Claimed from unassigned queue",
                now_str,
            ),
        )
        if new_status != old_status:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', ?, ?, ?, ?, 'staff_update', ?, ?)
                """,
                (
                    complaint_id,
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    new_status,
                    old_status,
                    new_status,
                    "Status moved to Assigned on claim",
                    now_str,
                ),
            )

    from notifications.service import emit_complaint_event
    emit_complaint_event("complaint_assigned", complaint_id, detail_note="Claimed by officer")

    return get_complaint_detail(actor, complaint_id)


def assign_task(
    actor: dict | None,
    complaint_id: int,
    employee_id: int | None,
    due_at: str | None = None,
    instructions: str = "",
    reason: str = "",
) -> dict:
    """
    Hierarchical assignment: Admin (within own jurisdiction) or Super Admin assigns/reassigns
    a complaint to an active employee in the matching department & district/mandal, sets optional
    due date and instructions, moves status to 'Assigned', and audit-logs assigned_by, assigned_to,
    time, and reason. Passing employee_id=None returns it to 'Awaiting Assignment' (if districted).
    """
    require(actor, "assign_task")

    clean_instructions = sanitize_text(instructions or "", max_length=500, field_name="Instructions")
    clean_reason = sanitize_text(reason or "", max_length=500, field_name="Assignment reason")
    now_str = _fmt_dt(_utc_now())

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT c.id, c.department_id, c.district_id, c.mandal_id, c.status,
                   c.assigned_to, c.due_at, c.is_deleted,
                   u.username AS old_emp_username
            FROM complaints c
            LEFT JOIN users u ON u.id = c.assigned_to
            WHERE c.id = ?
            """,
            (complaint_id,),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")

        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )
        if row["status"] in ("Resolved", "Closed", "Withdrawn"):
            raise ValueError(f"Cannot assign or reassign a {row['status']} complaint.")

        new_emp_username = "Unassigned"
        if employee_id is not None:
            emp = conn.execute(
                "SELECT id, username, role, department_id, district_id, mandal_id, is_active "
                "FROM users WHERE id = ?",
                (employee_id,),
            ).fetchone()
            if emp is None or not emp["is_active"] or emp["role"] != "employee":
                raise ValueError("Assignee must be an active employee account.")
            if emp["department_id"] != row["department_id"]:
                raise ValueError("Employee must belong to the complaint's current department.")
            if row["district_id"] is not None:
                if emp["district_id"] is None or int(emp["district_id"]) != int(row["district_id"]):
                    raise ValueError("Employee must belong to the complaint's district jurisdiction.")
                # Mandal admins are restricted to employees inside their mandal;
                # District Super Admin may reassign across mandals inside the district.
                if actor.get("role") == "admin" and emp["mandal_id"] is not None and row["mandal_id"] is not None:
                    if int(emp["mandal_id"]) != int(row["mandal_id"]):
                        raise ValueError("Employee mandal jurisdiction does not match the complaint.")
            elif emp["district_id"] is not None:
                raise ValueError("District-scoped employee cannot be assigned to a district-less complaint.")
            new_emp_username = emp["username"]

        old_emp_username = row["old_emp_username"] or "Unassigned"
        assigned_at = now_str if employee_id is not None else None
        assigned_by = actor["id"] if employee_id is not None else None
        old_status = row["status"]
        if employee_id is not None:
            new_status = "Assigned" if old_status in ("Submitted", "Awaiting Assignment", "Pending", "Reopened") else old_status
        else:
            new_status = "Awaiting Assignment" if row["district_id"] is not None else "Pending"

        target_due = due_at.strip() if isinstance(due_at, str) and due_at.strip() else row["due_at"]

        conn.execute(
            """
            UPDATE complaints
            SET assigned_to = ?, assigned_by = ?, assigned_at = ?, accepted_at = NULL,
                assignment_instructions = ?, due_at = ?, status = ?,
                unassigned_escalated = 0, updated_at = ?
            WHERE id = ?
            """,
            (
                employee_id,
                assigned_by,
                assigned_at,
                clean_instructions,
                target_due,
                new_status,
                now_str,
                complaint_id,
            ),
        )
        audit_note = clean_reason or f"Assigned by {actor.get('username', '')} to {new_emp_username}"
        if clean_instructions:
            audit_note += f" | Instructions: {clean_instructions}"

        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'assigned_to', ?, ?, ?, ?, 'staff_update', ?, ?)
            """,
            (
                complaint_id,
                actor["id"],
                actor.get("username", ""),
                old_status,
                new_status,
                old_emp_username,
                new_emp_username,
                audit_note,
                now_str,
            ),
        )
        if new_status != old_status:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, ?, ?, 'status', ?, ?, ?, ?, 'staff_update', ?, ?)
                """,
                (
                    complaint_id,
                    actor["id"],
                    actor.get("username", ""),
                    old_status,
                    new_status,
                    old_status,
                    new_status,
                    audit_note,
                    now_str,
                ),
            )

    if employee_id is not None:
        from notifications.service import emit_complaint_event
        emit_complaint_event("complaint_assigned", complaint_id, detail_note=clean_instructions)

    return get_complaint_detail(actor, complaint_id)


def assign_complaint(
    actor: dict | None,
    complaint_id: int,
    employee_id: int | None,
    remark: str = "",
) -> dict:
    """Backward-compatible wrapper around assign_task preserving original status when district_id is None."""
    require(actor, "assign_complaint")
    clean_remark = sanitize_text(remark, max_length=500, field_name="Assignment remark")
    return assign_task(
        actor,
        complaint_id,
        employee_id,
        reason=clean_remark,
    )


def accept_task(actor: dict | None, complaint_id: int) -> dict:
    """Employee accepts a task assigned to them, recording accepted_at and moving to In Progress."""
    require(actor, "accept_task")
    now_str = _fmt_dt(_utc_now())
    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, status, assigned_to, department_id, district_id, is_deleted "
            "FROM complaints WHERE id = ?",
            (complaint_id,),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        if row["assigned_to"] != actor.get("id"):
            raise PermissionError("You can only accept tasks assigned to you.")
        if row["status"] in ("Resolved", "Closed", "Withdrawn", "Paused"):
            raise ValueError(f"Cannot accept a {row['status']} complaint.")

        old_status = row["status"]
        new_status = "In Progress" if old_status in ("Assigned", "Pending", "Reopened") else old_status
        conn.execute(
            "UPDATE complaints SET accepted_at = ?, status = ?, updated_at = ? WHERE id = ?",
            (now_str, new_status, now_str, complaint_id),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'status', ?, ?, ?, ?, 'staff_update', ?, ?)
            """,
            (
                complaint_id,
                actor["id"],
                actor.get("username", ""),
                old_status,
                new_status,
                old_status,
                new_status,
                f"Task accepted by {actor.get('username', '')}",
                now_str,
            ),
        )
    from notifications.service import emit_complaint_event
    emit_complaint_event("task_accepted", complaint_id)
    return get_complaint_detail(actor, complaint_id)


def bulk_assign_complaints(
    actor: dict | None,
    complaint_ids: list[int],
    employee_id: int,
    *,
    reason: str = "Bulk assignment",
) -> dict:
    """Batch assign multiple complaints within actor's jurisdiction."""
    require(actor, "assign_task")
    assigned: list[int] = []
    errors: list[tuple[int, str]] = []
    for cid in complaint_ids:
        try:
            assign_task(actor, int(cid), int(employee_id), reason=reason)
            assigned.append(int(cid))
        except Exception as exc:
            errors.append((int(cid), str(exc)))
    return {"assigned": assigned, "errors": errors}

