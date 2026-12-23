"""Shared constants, SQL base projection, and jurisdiction helpers for complaints."""

from contextlib import closing
from datetime import datetime
import json

import core.database as _db
from core.images import (
    get_image_counts_map,
)
from core.utils import parse_utc, utc_now as _utc_now


VALID_STATUSES = (
    "Submitted",
    "Awaiting Assignment",
    "Pending",
    "Assigned",
    "In Progress",
    "Paused",
    "Resolved",
    "Reopened",
    "Closed",
    "Withdrawn",
)
VALID_PRIORITIES = ("High", "Medium", "Low")

CANNED_REMARKS = (
    "Field inspection team dispatched to site.",
    "Site inspected; repair materials and utility clearance scheduled.",
    "Temporary mitigation completed; permanent restoration in progress.",
    "Awaiting spare parts / third-party utility shutoff (SLA paused).",
    "Issue resolved and verified on-site after physical inspection.",
)



def _pick_least_loaded_employee(
    conn,
    department_id: int,
    district_id: int | None = None,
    mandal_id: int | None = None,
) -> dict | None:
    """Return active employee in matching department + jurisdiction with fewest open complaints."""
    where = ["u.role = 'employee'", "u.is_active = 1", "u.department_id = ?"]
    params: list = [department_id]
    if district_id is not None:
        where.append("u.district_id = ?")
        params.append(int(district_id))
    else:
        where.append("u.district_id IS NULL")

    order_expr = "open_count ASC, u.id ASC"
    if mandal_id is not None:
        order_expr = "CASE WHEN u.mandal_id = ? THEN 0 WHEN u.mandal_id IS NULL THEN 1 ELSE 2 END, " + order_expr
        params_with_order = [*params, int(mandal_id)]
    else:
        params_with_order = params

    row = conn.execute(
        f"""
        SELECT u.id, u.username, u.full_name, u.district_id, u.mandal_id,
               COUNT(c.id) AS open_count
        FROM users u
        LEFT JOIN complaints c
               ON c.assigned_to = u.id
              AND c.is_deleted = 0
              AND c.status NOT IN ('Resolved', 'Closed', 'Withdrawn')
        WHERE {' AND '.join(where)}
        GROUP BY u.id, u.username, u.full_name, u.district_id, u.mandal_id
        ORDER BY {order_expr}
        LIMIT 1
        """,
        params_with_order,
    ).fetchone()
    return dict(row) if row is not None else None


def _get_admin_jurisdictions_in_conn(conn, actor: dict) -> list[tuple[int, int | None]]:
    """Return list of (district_id, department_id_or_None) allowed for this admin."""
    rows = conn.execute(
        "SELECT district_id, department_id FROM admin_jurisdictions WHERE user_id = ?",
        (actor["id"],),
    ).fetchall()
    scopes = [(int(r["district_id"]), r["department_id"]) for r in rows]
    if not scopes and actor.get("district_id") is not None:
        scopes = [(int(actor["district_id"]), None)]
    return scopes


def _assert_admin_jurisdiction(
    conn,
    actor: dict,
    district_id: int | None,
    department_id: int,
    mandal_id: int | None = None,
) -> None:
    """
    Enforce jurisdiction scope across administrative tiers:
      - state_head: whole state (read-only)
      - super_admin: strictly their own district (if assigned)
      - admin: strictly their own mandal (if assigned) and district/department scope
    """
    role = actor.get("role")
    if role == "state_head":
        return
    if role == "super_admin":
        a_dist = actor.get("district_id")
        if a_dist is not None and (district_id is None or int(district_id) != int(a_dist)):
            raise PermissionError("District Super Admin can only access complaints inside their own district.")
        return
    if role != "admin":
        return
    scopes = _get_admin_jurisdictions_in_conn(conn, actor)
    if district_id is None:
        if scopes:
            raise PermissionError("Scoped admin cannot access complaints outside their district jurisdiction.")
        return
    if not any(
        d_id == int(district_id) and (dep_id is None or int(dep_id) == int(department_id))
        for d_id, dep_id in scopes
    ):
        raise PermissionError("You do not have jurisdiction over complaints in this district/department.")
    a_mandal = actor.get("mandal_id")
    if a_mandal is not None and mandal_id is not None and int(mandal_id) != int(a_mandal):
        raise PermissionError("Mandal Admin can only access complaints inside their own mandal.")


def _row_to_complaint(row, photo_count: int = 0, now: datetime | None = None) -> dict:
    now_dt = _utc_now(now)
    due_dt = parse_utc(row["due_at"])
    created_dt = parse_utc(row["created_at"])
    status = row["status"]
    is_open = status not in ("Resolved", "Closed", "Withdrawn", "Paused")
    overdue_hours = 0.0
    is_overdue = False
    is_near_breach = False
    if is_open and due_dt is not None:
        rem_secs = (due_dt - now_dt).total_seconds()
        if rem_secs < 0:
            is_overdue = True
            overdue_hours = round(abs(rem_secs) / 3600.0, 1)
        else:
            total_win_secs = (
                max(1.0, (due_dt - created_dt).total_seconds())
                if created_dt is not None
                else 0.0
            )
            if rem_secs < 4 * 3600 or (total_win_secs > 0 and (rem_secs / total_win_secs) < 0.25):
                is_near_breach = True

    return {
        "id":                   row["id"],
        "incident_id":          row["incident_id"],
        "user_id":              row["user_id"],
        "reporter_username":    row["reporter_username"],
        "text":                 row["text"],
        "location":             row["location"],
        "department_id":        row["department_id"],
        "department":           row["department_name"],
        "department_is_active": bool(row["department_is_active"]),
        "ward_id":              row["ward_id"],
        "ward_name":            row["ward_name"],
        "country_id":           row["country_id"],
        "country_name":         row["country_name"] or "",
        "state_id":             row["state_id"],
        "state_name":           row["state_name"] or "",
        "district_id":          row["district_id"],
        "district_name":        row["district_name"] or "",
        "mandal_id":            row["mandal_id"],
        "mandal_name":          row["mandal_name"] or "",
        "town_village_id":      row["town_village_id"],
        "town_village_name":    row["town_village_name"] or "",
        "area_id":              row["area_id"],
        "area_name":            row["area_name"] or "",
        "pincode":              row["pincode"] or "",
        "house_no":             row["house_no"] or "",
        "street":               row["street"] or "",
        "landmark":             row["landmark"] or "",
        "digipin":              row["digipin"] or "",
        "digipin_lat":          row["digipin_lat"],
        "digipin_lon":          row["digipin_lon"],
        "digipin_flagged":      bool(row["digipin_flagged"] or 0),
        "formatted_address":    row["formatted_address"] or row["location"] or "",
        "latitude": (
            row["digipin_lat"]
            if row["digipin_lat"] is not None
            else (
                row["latitude"]
                if row["latitude"] is not None
                else (row["area_latitude"] if row["area_latitude"] is not None else row["district_latitude"])
            )
        ),
        "longitude": (
            row["digipin_lon"]
            if row["digipin_lon"] is not None
            else (
                row["longitude"]
                if row["longitude"] is not None
                else (row["area_longitude"] if row["area_longitude"] is not None else row["district_longitude"])
            )
        ),
        "coord_source": (
            "digipin"
            if row["digipin_lat"] is not None
            else (
                "area_centroid"
                if row["area_latitude"] is not None
                else (
                    "district_centroid"
                    if row["district_latitude"] is not None
                    else ("gps_legacy" if row["latitude"] is not None else "none")
                )
            )
        ),
        "raw_latitude":         row["latitude"],
        "raw_longitude":        row["longitude"],
        "priority":             row["priority"],
        "status":               status,
        "assigned_to":          row["assigned_to"],
        "assigned_by":          row["assigned_by"],
        "assigned_by_username": row["assigned_by_username"],
        "assigned_username":    row["assigned_username"],
        "assigned_full_name":   row["assigned_full_name"],
        "assigned_at":          row["assigned_at"],
        "accepted_at":          row["accepted_at"],
        "assignment_instructions": row["assignment_instructions"] or "",
        "unassigned_escalated": bool(row["unassigned_escalated"] or 0),
        "unassigned_escalated_at": row["unassigned_escalated_at"],
        "due_at":               row["due_at"],
        "sla_paused_at":        row["sla_paused_at"] if "sla_paused_at" in row.keys() else None,
        "total_paused_seconds": int(row["total_paused_seconds"] or 0) if "total_paused_seconds" in row.keys() else 0,
        "is_overdue":           is_overdue,
        "is_near_breach":       is_near_breach,
        "overdue_hours":        overdue_hours,
        "escalation_level":     int(row["escalation_level"] or 0),
        "resolved_at":          row["resolved_at"],
        "reopen_count":         int(row["reopen_count"] or 0),
        "photo_count":          int(photo_count),
        "ml_suggested_department": row["ml_suggested_department"],
        "ml_confidence":        row["ml_confidence"],
        "ml_top_terms":         json.loads(row["ml_top_terms"] or "[]") if isinstance(row["ml_top_terms"], str) else [],
        "duration_hours":       row["duration_hours"],
        "duration_matched_text": row["duration_matched_text"] or "",
        "duration_confidence":  row["duration_confidence"],
        "is_recurring":         bool(row["is_recurring"] or 0),
        "priority_reason":      row["priority_reason"] or "",
        "incident_group_id":    row["incident_group_id"],
        "cluster_member_count": int(row["cluster_member_count"] or 1),
        "cluster_support_count": int(row["cluster_support_count"] or 0),
        "report_count":         int(row["cluster_member_count"] or 1) + int(row["cluster_support_count"] or 0),
        "is_spam":              int(row["is_spam"] or 0),
        "withdrawal_requested": bool(row["withdrawal_requested"] or 0),
        "withdrawal_request_reason": row["withdrawal_request_reason"] or "",
        "withdrawal_requested_at": row["withdrawal_requested_at"],
        "district_allow_self_claim": bool(row["district_allow_self_claim"] or 0),
        "created_at":           row["created_at"],
        "updated_at":           row["updated_at"],
    }



_BASE_SELECT = """
SELECT c.id,
       c.incident_id,
       c.user_id,
       u.username AS reporter_username,
       c.text,
       c.location,
       c.department_id,
       d.name AS department_name,
       d.is_active AS department_is_active,
       c.ward_id,
       w.name AS ward_name,
       c.country_id,
       co.name AS country_name,
       c.state_id,
       st.name AS state_name,
       c.district_id,
       dist.name AS district_name,
       dist.latitude AS district_latitude,
       dist.longitude AS district_longitude,
       COALESCE(dist.allow_self_claim, 0) AS district_allow_self_claim,
       c.mandal_id,
       mnd.name AS mandal_name,
       c.town_village_id,
       tv.name AS town_village_name,
       c.area_id,
       ar.name AS area_name,
       ar.latitude AS area_latitude,
       ar.longitude AS area_longitude,
       c.pincode,
       COALESCE(c.house_no, '') AS house_no,
       COALESCE(c.street, '') AS street,
       COALESCE(c.landmark, '') AS landmark,
       COALESCE(c.digipin, '') AS digipin,
       c.digipin_lat,
       c.digipin_lon,
       COALESCE(c.digipin_flagged, 0) AS digipin_flagged,
       COALESCE(c.formatted_address, '') AS formatted_address,
       c.latitude,
       c.longitude,
       c.priority,
       c.status,
       c.assigned_to,
       c.assigned_by,
       adm_by.username AS assigned_by_username,
       emp.username AS assigned_username,
       emp.full_name AS assigned_full_name,
       c.assigned_at,
       c.accepted_at,
       c.assignment_instructions,
       c.unassigned_escalated,
       c.unassigned_escalated_at,
       c.due_at,
       c.escalation_level,
       c.resolved_at,
       c.reopen_count,
       c.ml_suggested_department,
       c.ml_confidence,
       c.ml_top_terms,
       c.duration_hours,
       c.duration_matched_text,
       c.duration_confidence,
       c.is_recurring,
       c.priority_reason,
       c.incident_group_id,
       COALESCE(c.is_spam, 0) AS is_spam,
       COALESCE(c.withdrawal_requested, 0) AS withdrawal_requested,
       COALESCE(c.withdrawal_request_reason, '') AS withdrawal_request_reason,
       c.withdrawal_requested_at,
       COALESCE(ig.member_count, 1) AS cluster_member_count,
       COALESCE(ig.support_count, (
           SELECT COUNT(*) FROM complaint_supports cs WHERE cs.complaint_id = c.id
       )) AS cluster_support_count,
       c.is_deleted,
       c.sla_paused_at,
       COALESCE(c.total_paused_seconds, 0) AS total_paused_seconds,
       c.created_at,
       c.updated_at
FROM complaints c
JOIN departments d ON d.id = c.department_id
JOIN users u ON u.id = c.user_id
LEFT JOIN wards w ON w.id = c.ward_id
LEFT JOIN countries co ON co.id = c.country_id
LEFT JOIN states st ON st.id = c.state_id
LEFT JOIN districts dist ON dist.id = c.district_id
LEFT JOIN mandals mnd ON mnd.id = c.mandal_id
LEFT JOIN towns_villages tv ON tv.id = c.town_village_id
LEFT JOIN areas ar ON ar.id = c.area_id
LEFT JOIN incident_groups ig ON ig.id = c.incident_group_id
LEFT JOIN users emp ON emp.id = c.assigned_to
LEFT JOIN users adm_by ON adm_by.id = c.assigned_by
"""



def _fetch_complaint_by_id_unscoped(complaint_id: int, now: datetime | None = None) -> dict:
    with closing(_db.get_connection()) as conn:
        row = conn.execute(_BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0", (int(complaint_id),)).fetchone()
    cnt = get_image_counts_map([int(complaint_id)]).get(int(complaint_id), 0)
    return _row_to_complaint(row, photo_count=cnt, now=now)

