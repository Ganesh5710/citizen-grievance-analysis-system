"""
Complaint lifecycle: submit (with optional photos & auto-assignment), query with role/dept
scoping, detail, audit history, claim, assign/reassign, updates, feedback/reopen, soft delete.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import uuid

from core.classifier import classify
from core.clusters import resolve_group_on_primary_resolution_in_conn
from core.config import get_env_float
import core.database as _db
from core.images import (
    MAX_IMAGES_PER_COMPLAINT,
    get_image_counts_map,
    prepare_images,
    save_prepared_images_in_conn,
)
from core.locations import build_formatted_address, resolve_location_selection
from core.moderation import assess_submission_safety
from core.permissions import require
from core.security import sanitize_text
from core.sla import AUTO_CLOSE_DAYS, compute_due_at, parse_utc
from core.wards import find_nearest_ward
from geo.digipin import check_digipin_against_location
from ml.classifier import predict_complaint
from nlp.duration import looks_like_unparsed_duration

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


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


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
              AND c.status NOT IN ('Resolved', 'Closed')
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


def submit_complaint(
    actor: dict | None,
    department_id: int,
    text: str,
    location: str = "",
    files: list | tuple | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    ward_id: int | None = None,
    pincode: str | None = None,
    country_id: int | None = None,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    area_id: int | None = None,
    *,
    house_no: str = "",
    street: str = "",
    landmark: str = "",
    digipin: str = "",
    require_street_or_landmark: bool = False,
) -> str:
    """
    Requires 'submit_complaint' permission (only 'user' role).
    Validates full country -> state -> district -> (mandal) -> (town/village) -> area -> pincode
    chain, structured address lines (house_no, street, landmark), optional DIGIPIN consistency flag,
    and routes to 'Awaiting Assignment' for District Admin.
    """
    require(actor, "submit_complaint")

    if not isinstance(department_id, int) or isinstance(department_id, bool):
        raise ValueError("Invalid department selection.")

    clean_text = sanitize_text(text, max_length=2000, field_name="Complaint description")
    if len(clean_text) < 10:
        raise ValueError("Complaint description must be at least 10 characters long.")

    clean_house = sanitize_text(house_no or "", max_length=80, field_name="House / Door / Flat number")
    clean_street = sanitize_text(street or "", max_length=150, field_name="Street / Colony / Road")
    clean_landmark = sanitize_text(landmark or "", max_length=200, field_name="Landmark / Locality")
    clean_location = sanitize_text(location or "", max_length=200, field_name="Location / Landmark")

    if not clean_street and not clean_landmark and clean_location:
        clean_landmark = clean_location

    if require_street_or_landmark and not clean_street and not clean_landmark:
        raise ValueError(
            "Landmark or locality description is required when no Street / Road is given."
        )

    has_loc_hierarchy = any(
        x is not None and str(x).strip() != ""
        for x in (pincode, country_id, district_id, mandal_id, town_village_id, area_id)
    )
    if not has_loc_hierarchy and len(clean_location) < 2 and not clean_street and not clean_landmark:
        raise ValueError("Location / Landmark is required (at least 2 characters).")

    resolved_loc = resolve_location_selection(
        pincode=pincode,
        country_id=country_id,
        state_id=state_id,
        district_id=district_id,
        mandal_id=mandal_id,
        town_village_id=town_village_id,
        area_id=area_id,
    )
    res_country_id = resolved_loc["country_id"] or 1
    res_state_id = resolved_loc["state_id"]
    res_dist_id = resolved_loc["district_id"]
    res_mandal_id = resolved_loc["mandal_id"]
    res_tv_id = resolved_loc["town_village_id"]
    res_area_id = resolved_loc["area_id"]
    res_pincode = resolved_loc["pincode"]

    if res_dist_id is None:
        raise ValueError(
            "A valid district and location (via 6-digit pincode or structured address hierarchy) are required."
        )

    # DIGIPIN check (optional & non-blocking; flags invalid/faraway codes for staff review)
    dp_info = check_digipin_against_location(
        digipin,
        resolved_loc.get("latitude"),
        resolved_loc.get("longitude"),
    )
    stored_digipin = dp_info.get("formatted") or dp_info.get("normalized") or ""
    dp_lat = dp_info.get("latitude")
    dp_lon = dp_info.get("longitude")
    dp_flagged = 1 if dp_info.get("flagged") else 0

    # Coordinate preference order: DIGIPIN decode -> explicit/legacy lat/lon -> area/district centroid
    if dp_lat is not None and dp_lon is not None:
        eff_lat: float | None = float(dp_lat)
        eff_lon: float | None = float(dp_lon)
    elif latitude is not None and longitude is not None:
        eff_lat = float(latitude)
        eff_lon = float(longitude)
    else:
        eff_lat = resolved_loc.get("latitude")
        eff_lon = resolved_loc.get("longitude")

    formatted_addr = build_formatted_address(
        house_no=clean_house,
        street=clean_street,
        landmark=clean_landmark,
        area_name=resolved_loc.get("area_name") or "",
        town_village_name=resolved_loc.get("town_village_name") or "",
        mandal_name=resolved_loc.get("mandal_name") or "",
        district_name=resolved_loc.get("district_name") or "",
        state_name=resolved_loc.get("state_name") or "",
        pincode=res_pincode,
        country_name=resolved_loc.get("country_name") or "",
        digipin=stored_digipin,
    )
    if not clean_location:
        clean_location = formatted_addr or ", ".join(
            p for p in (resolved_loc.get("area_name"), resolved_loc.get("district_name"), res_pincode) if p
        ) or "Location recorded"

    file_list = list(files) if files else []
    if len(file_list) > MAX_IMAGES_PER_COMPLAINT:
        raise ValueError(f"Maximum {MAX_IMAGES_PER_COMPLAINT} photos allowed per complaint.")

    # Validate & strip EXIF/GPS before touching the database
    prepared_images = prepare_images(file_list)

    incident_id = "CIV-" + uuid.uuid4().hex[:8].upper()
    now_dt = _utc_now()
    now_str = _fmt_dt(now_dt)

    resolved_ward_id = ward_id
    if resolved_ward_id is None and latitude is not None and longitude is not None:
        nearest = find_nearest_ward(float(latitude), float(longitude))
        if nearest:
            resolved_ward_id = nearest["id"]

    with closing(_db.get_connection()) as conn, conn:
        dept = conn.execute(
            "SELECT id, name, is_active FROM departments WHERE id = ?",
            (department_id,),
        ).fetchone()
        if dept is None or not dept["is_active"]:
            raise ValueError("Selected department does not exist or is inactive.")

        _, rule_priority = classify(clean_text)
        ml_pred = predict_complaint(clean_text, department_hint=dept["name"])
        priority = "High" if (rule_priority == "High" or ml_pred.get("emergency_override")) else ml_pred["priority"]
        ml_suggested_dept = ml_pred.get("department")
        ml_confidence = float(ml_pred.get("confidence", 0.0))
        ml_top_terms_json = json.dumps(ml_pred.get("top_terms", []))
        conf_threshold = get_env_float("ML_CONFIDENCE_THRESHOLD", 0.60)

        duration_hours = ml_pred.get("duration_hours")
        duration_matched = str(ml_pred.get("duration_matched_text") or "")
        duration_conf = ml_pred.get("duration_confidence")
        is_recurring = 1 if ml_pred.get("is_recurring") else 0
        priority_reason = str(ml_pred.get("priority_reason") or "")
        low_dur_conf = bool(ml_pred.get("low_duration_confidence"))

        if resolved_ward_id is not None:
            w_row = conn.execute("SELECT id FROM wards WHERE id = ?", (resolved_ward_id,)).fetchone()
            if w_row is None:
                raise ValueError("Selected ward does not exist.")

        due_at = compute_due_at(conn, department_id, priority, now_dt)

        safety = assess_submission_safety(conn, actor, clean_text, now=now_dt)
        is_spam_val = 1 if safety["is_flagged"] else 0

        # Flagged spam starts in 'Submitted' (never assigned); normal goes to 'Awaiting Assignment'
        initial_status = "Submitted" if safety["is_flagged"] else "Awaiting Assignment"
        assignee = None
        assigned_to = None
        assigned_at = None

        cursor = conn.execute(
            """
            INSERT INTO complaints
                (incident_id, user_id, text, location, department_id, ward_id,
                 country_id, state_id, district_id, mandal_id, town_village_id, area_id, pincode,
                 house_no, street, landmark, digipin, digipin_lat, digipin_lon, digipin_flagged, formatted_address,
                 latitude, longitude,
                 priority, status, assigned_to, assigned_at, due_at, escalation_level, reopen_count,
                 is_deleted, is_spam, ml_suggested_department, ml_confidence, ml_top_terms,
                 duration_hours, duration_matched_text, duration_confidence, is_recurring, priority_reason,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id,
                actor["id"],
                clean_text,
                clean_location,
                department_id,
                resolved_ward_id,
                res_country_id,
                res_state_id,
                res_dist_id,
                res_mandal_id,
                res_tv_id,
                res_area_id,
                res_pincode,
                clean_house,
                clean_street,
                clean_landmark,
                stored_digipin,
                float(dp_lat) if dp_lat is not None else None,
                float(dp_lon) if dp_lon is not None else None,
                dp_flagged,
                formatted_addr,
                float(eff_lat) if eff_lat is not None else None,
                float(eff_lon) if eff_lon is not None else None,
                priority,
                initial_status,
                assigned_to,
                assigned_at,
                due_at,
                is_spam_val,
                ml_suggested_dept,
                ml_confidence,
                ml_top_terms_json,
                duration_hours,
                duration_matched,
                duration_conf,
                is_recurring,
                priority_reason,
                now_str,
                now_str,
            ),
        )
        complaint_id = cursor.lastrowid

        # Flag suspected spam, low ML confidence, citizen-ML mismatch, or low duration confidence
        review_reasons: list[str] = []
        if safety["is_flagged"]:
            review_reasons.append(safety["queue_reason"])
        if ml_confidence < conf_threshold:
            review_reasons.append("Low ML confidence")
        if ml_suggested_dept and ml_suggested_dept.strip().lower() != dept["name"].strip().lower():
            review_reasons.append("Citizen-ML department mismatch")
        if low_dur_conf:
            review_reasons.append("Low duration confidence")
        if review_reasons:
            conn.execute(
                """
                INSERT INTO review_queue
                    (complaint_id, reason, ml_suggested_department, ml_confidence,
                     citizen_department, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'Pending', ?)
                """,
                (
                    complaint_id,
                    "; ".join(review_reasons),
                    ml_suggested_dept,
                    ml_confidence,
                    dept["name"],
                    now_str,
                ),
            )

        if low_dur_conf:
            conn.execute(
                """
                INSERT INTO duration_extraction_logs
                    (complaint_id, incident_id, text, found_hours, matched_text,
                     confidence, status, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'Low Confidence', 'Flagged vague or ambiguous duration phrasing', ?)
                """,
                (complaint_id, incident_id, clean_text, duration_hours, duration_matched, duration_conf, now_str),
            )
        elif looks_like_unparsed_duration(clean_text):
            conn.execute(
                """
                INSERT INTO duration_extraction_logs
                    (complaint_id, incident_id, text, found_hours, matched_text,
                     confidence, status, reason, created_at)
                VALUES (?, ?, ?, NULL, '', NULL, 'Failed', 'Time cue detected without valid duration extraction', ?)
                """,
                (complaint_id, incident_id, clean_text, now_str),
            )

        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'department', '', ?, '', ?, 'citizen_selected', ?, ?)
            """,
            (
                complaint_id,
                actor["id"],
                actor.get("username", ""),
                initial_status,
                dept["name"],
                f"Submitted under {dept['name']} (priority: {priority}, status: {initial_status})",
                now_str,
            ),
        )

        if assignee:
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, NULL, 'system', 'assigned_to', 'Pending', 'Pending',
                        'Unassigned', ?, 'system', ?, ?)
                """,
                (
                    complaint_id,
                    assignee["username"],
                    f"Auto-assigned to {assignee['username']} (fewest open complaints)",
                    now_str,
                ),
            )

        save_prepared_images_in_conn(
            conn, actor, complaint_id, initial_status, prepared_images, now=now_str
        )

    from notifications.service import emit_complaint_event
    emit_complaint_event("complaint_created", complaint_id, status_label=initial_status)
    return incident_id


def get_complaints(user: dict | None, now: datetime | None = None) -> list[dict]:
    """
    - 'user' role: requires 'view_own', returns ONLY their own non-deleted complaints.
    - 'employee' role: sees ONLY tasks assigned to them (plus legacy district-less unassigned queue).
    - 'admin' role: scoped strictly to their assigned district (+ optional department) jurisdictions.
    - 'super_admin' role: returns ALL non-deleted complaints statewide.
    """
    if isinstance(user, dict) and user.get("role") == "user":
        require(user, "view_own")
        with closing(_db.get_connection()) as conn:
            rows = conn.execute(
                _BASE_SELECT
                + " WHERE c.is_deleted = 0 AND c.user_id = ? ORDER BY c.created_at DESC, c.id DESC",
                (user["id"],),
            ).fetchall()
    else:
        require(user, "view_all")
        with closing(_db.get_connection()) as conn:
            role = user.get("role")
            if role == "employee":
                dept_id = user.get("department_id")
                if dept_id is None:
                    return []
                emp_dist_id = user.get("district_id")
                if emp_dist_id is not None:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.department_id = ? "
                        "AND (c.district_id IS NULL OR c.district_id = ?) "
                        "AND (c.assigned_to = ? OR (c.assigned_to IS NULL AND COALESCE(dist.allow_self_claim, 0) = 1 AND c.status NOT IN ('Resolved', 'Closed'))) "
                        "ORDER BY c.created_at DESC, c.id DESC",
                        (dept_id, int(emp_dist_id), user["id"]),
                    ).fetchall()
                else:
                    # District-less employee: sees assigned tasks + legacy unassigned district-less tasks only
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.department_id = ? "
                        "AND (c.assigned_to = ? OR (c.assigned_to IS NULL AND c.district_id IS NULL)) "
                        "ORDER BY c.created_at DESC, c.id DESC",
                        (dept_id, user["id"]),
                    ).fetchall()
            elif role == "admin":
                scopes = _get_admin_jurisdictions_in_conn(conn, user)
                a_mandal = user.get("mandal_id")
                if not scopes:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.district_id IS NULL "
                        "ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
                else:
                    all_rows = conn.execute(
                        _BASE_SELECT + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
                    rows = [
                        r for r in all_rows
                        if r["district_id"] is not None
                        and any(
                            d_id == r["district_id"] and (dep_id is None or dep_id == r["department_id"])
                            for d_id, dep_id in scopes
                        )
                        and (a_mandal is None or r["mandal_id"] is None or int(r["mandal_id"]) == int(a_mandal))
                    ]
            elif role == "super_admin":
                sa_dist = user.get("district_id")
                if sa_dist is not None:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.district_id = ? ORDER BY c.created_at DESC, c.id DESC",
                        (int(sa_dist),),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        _BASE_SELECT + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
            else:
                rows = conn.execute(
                    _BASE_SELECT
                    + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                ).fetchall()

    counts_map = get_image_counts_map([r["id"] for r in rows])
    return [_row_to_complaint(r, photo_count=counts_map.get(r["id"], 0), now=now) for r in rows]


def get_complaint_detail(user: dict | None, complaint_id: int, now: datetime | None = None) -> dict:
    """
    Fetch one non-deleted complaint with strict role, department, assignment & jurisdiction checks.
    """
    if isinstance(user, dict) and user.get("role") == "user":
        require(user, "view_own")
        with closing(_db.get_connection()) as conn:
            row = conn.execute(
                _BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0",
                (complaint_id,),
            ).fetchone()
        if row is None or row["user_id"] != user.get("id"):
            raise PermissionError("You do not have access to this complaint.")
        cnt = get_image_counts_map([row["id"]]).get(row["id"], 0)
        detail = _row_to_complaint(row, photo_count=cnt, now=now)
        from analytics.resolution_predictor import predict_resolution_hours
        detail["estimated_resolution"] = predict_resolution_hours(
            detail["department"],
            detail["priority"],
            district_name=detail.get("district_name") or "",
            created_at=detail.get("created_at"),
            text=detail.get("text") or "",
        )
        return detail

    require(user, "view_all")
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            _BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0",
            (complaint_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        role = user.get("role")
        if role == "employee":
            if user.get("department_id") is None or row["department_id"] != user.get("department_id"):
                raise PermissionError("Employees can only access complaints in their own department.")
            if row["assigned_to"] is not None and row["assigned_to"] != user.get("id"):
                raise PermissionError("Employees cannot view tasks assigned to other employees.")
            if row["district_id"] is not None:
                if user.get("district_id") is None or int(user["district_id"]) != int(row["district_id"]):
                    raise PermissionError("Complaint is outside your district jurisdiction.")
                if row["assigned_to"] != user.get("id"):
                    can_see_unassigned = (
                        row["assigned_to"] is None
                        and bool(row["district_allow_self_claim"])
                        and row["status"] not in ("Resolved", "Closed")
                    )
                    if not can_see_unassigned:
                        raise PermissionError("Employees can only view tasks assigned to them.")
        elif role in ("admin", "super_admin"):
            _assert_admin_jurisdiction(
                conn, user, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
            )

    cnt = get_image_counts_map([row["id"]]).get(row["id"], 0)
    detail = _row_to_complaint(row, photo_count=cnt, now=now)
    from analytics.resolution_predictor import predict_resolution_hours
    detail["estimated_resolution"] = predict_resolution_hours(
        detail["department"],
        detail["priority"],
        district_name=detail.get("district_name") or "",
        created_at=detail.get("created_at"),
        text=detail.get("text") or "",
    )
    return detail


def get_complaint_history(user: dict | None, complaint_id: int) -> list[dict]:
    """
    Enforces ownership / department scope via get_complaint_detail()
    and returns chronological audit log rows for complaint_id.
    """
    get_complaint_detail(user, complaint_id)

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT cu.id,
                   cu.field_name,
                   cu.old_status,
                   cu.new_status,
                   cu.old_value,
                   cu.new_value,
                   cu.source,
                   cu.remark,
                   cu.created_at,
                   COALESCE(u.username, NULLIF(cu.actor_label, ''), 'system') AS actor_username,
                   COALESCE(u.role, 'system') AS actor_role
            FROM complaint_updates cu
            LEFT JOIN users u ON u.id = cu.employee_id
            WHERE cu.complaint_id = ?
            ORDER BY cu.created_at ASC, cu.id ASC
            """,
            (complaint_id,),
        ).fetchall()

    return [
        {
            "id":                row["id"],
            "field_name":        row["field_name"],
            "old_status":        row["old_status"],
            "new_status":        row["new_status"],
            "old_value":         row["old_value"],
            "new_value":         row["new_value"],
            "source":            row["source"],
            "remark":            row["remark"],
            "created_at":        row["created_at"],
            "actor_username":    row["actor_username"],
            "actor_role":        row["actor_role"],
            "employee_username": row["actor_username"],
        }
        for row in rows
    ]


def get_department_employees(
    actor: dict | None,
    department_id: int,
    district_id: int | None = None,
    mandal_id: int | None = None,
) -> list[dict]:
    """Return active employees matching department_id (and district/mandal jurisdiction when scoped)."""
    require(actor, "assign_task")
    where = ["u.role = 'employee'", "u.is_active = 1", "u.department_id = ?"]
    params: list = [department_id]
    if district_id is not None:
        where.append("u.district_id = ?")
        params.append(int(district_id))
    else:
        where.append("u.district_id IS NULL")
    if mandal_id is not None:
        where.append("(u.mandal_id IS NULL OR u.mandal_id = ?)")
        params.append(int(mandal_id))

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT u.id, u.username, u.full_name, u.district_id, u.mandal_id,
                   COUNT(c.id) AS open_count
            FROM users u
            LEFT JOIN complaints c
                   ON c.assigned_to = u.id
                  AND c.is_deleted = 0
                  AND c.status NOT IN ('Resolved', 'Closed')
            WHERE {' AND '.join(where)}
            GROUP BY u.id, u.username, u.full_name, u.district_id, u.mandal_id
            ORDER BY open_count ASC, u.id ASC
            """,
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_suggested_employee(actor: dict | None, complaint_id: int) -> dict | None:
    """Return recommended employee (matching department + jurisdiction, fewest open tasks)."""
    require(actor, "assign_task")
    with closing(_db.get_connection()) as conn:
        comp = conn.execute(
            "SELECT department_id, district_id, mandal_id FROM complaints WHERE id = ? AND is_deleted = 0",
            (complaint_id,),
        ).fetchone()
        if comp is None:
            return None
        _assert_admin_jurisdiction(conn, actor, comp["district_id"], comp["department_id"])
        return _pick_least_loaded_employee(
            conn,
            comp["department_id"],
            district_id=comp["district_id"],
            mandal_id=comp["mandal_id"],
        )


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
        if row["status"] in ("Resolved", "Closed"):
            raise ValueError("Cannot claim a Resolved or Closed complaint.")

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
        if row["status"] in ("Resolved", "Closed"):
            raise ValueError("Cannot accept an already Resolved or Closed complaint.")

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


def get_complaint_feedback(actor: dict | None, complaint_id: int) -> list[dict]:
    """Return feedback entries for a complaint (respects get_complaint_detail scope)."""
    get_complaint_detail(actor, complaint_id)
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT cf.id, cf.complaint_id, cf.user_id, cf.resolution_cycle,
                   cf.rating, cf.comment, cf.accepted, cf.created_at, u.username
            FROM complaint_feedback cf
            JOIN users u ON u.id = cf.user_id
            WHERE cf.complaint_id = ?
            ORDER BY cf.resolution_cycle ASC, cf.id ASC
            """,
            (complaint_id,),
        ).fetchall()
    return [
        {
            "id":               r["id"],
            "complaint_id":     r["complaint_id"],
            "user_id":          r["user_id"],
            "username":         r["username"],
            "resolution_cycle": int(r["resolution_cycle"]),
            "rating":           int(r["rating"]),
            "comment":          r["comment"],
            "accepted":         bool(r["accepted"]),
            "created_at":       r["created_at"],
        }
        for r in rows
    ]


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
            "SELECT id, district_id, department_id, status, withdrawal_requested, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(conn, actor, row["district_id"], row["department_id"])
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
            SELECT c.id, c.department_id, d.name AS old_dept_name, c.district_id,
                   c.priority, c.status, c.assigned_to, u.username AS old_emp, c.is_deleted
            FROM complaints c
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN users u ON u.id = c.assigned_to
            WHERE c.id = ?
            """,
            (int(complaint_id),),
        ).fetchone()
        if row is None or row["is_deleted"]:
            raise ValueError(f"Complaint {complaint_id} not found.")
        _assert_admin_jurisdiction(conn, actor, row["district_id"], row["department_id"])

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
        _assert_admin_jurisdiction(conn, actor, row["district_id"], row["department_id"])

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


def _fetch_complaint_by_id_unscoped(complaint_id: int, now: datetime | None = None) -> dict:
    with closing(_db.get_connection()) as conn:
        row = conn.execute(_BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0", (int(complaint_id),)).fetchone()
    cnt = get_image_counts_map([int(complaint_id)]).get(int(complaint_id), 0)
    return _row_to_complaint(row, photo_count=cnt, now=now)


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


def get_internal_notes(actor: dict | None, complaint_id: int) -> list[dict]:
    """Fetch internal staff notes; citizens ('user') always raise PermissionError."""
    require(actor, "add_internal_note")
    get_complaint_detail(actor, int(complaint_id))
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            "SELECT * FROM complaint_notes WHERE complaint_id = ? ORDER BY created_at ASC, id ASC",
            (int(complaint_id),),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Phase 4 Master Spec: Cross-Village Suggestions, SLA Pause/Resume, Bulk Ops & Appeals
# ---------------------------------------------------------------------------


def suggest_employees_ranked(actor: dict | None, complaint_id: int) -> list[dict]:
    """
    Return active matching-department employees ranked by:
      1. Same town/village coverage (`same_village=True`, cross_village=False)
      2. Other villages inside the complaint's mandal (`cross_village=True`, cross_mandal=False)
      3. For District Super Admin only: employees across other mandals in the same district
    Ordered by lowest active open-complaint workload first.
    """
    require(actor, "assign_task")
    with closing(_db.get_connection()) as conn:
        comp = conn.execute(
            "SELECT id, department_id, district_id, mandal_id, town_village_id, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if comp is None or comp["is_deleted"]:
            return []
        _assert_admin_jurisdiction(
            conn, actor, comp["district_id"], comp["department_id"], mandal_id=comp["mandal_id"]
        )

        clauses = ["u.role = 'employee'", "u.is_active = 1", "u.department_id = ?"]
        params: list = [int(comp["department_id"])]
        if comp["district_id"] is not None:
            clauses.append("u.district_id = ?")
            params.append(int(comp["district_id"]))
        if actor.get("role") == "admin" and comp["mandal_id"] is not None:
            clauses.append("(u.mandal_id IS NULL OR u.mandal_id = ?)")
            params.append(int(comp["mandal_id"]))

        emps = conn.execute(
            f"""
            SELECT u.id, u.username, u.full_name, u.mandal_id, COALESCE(m.name, '') AS mandal_name,
                   COUNT(DISTINCT c2.id) AS active_load
            FROM users u
            LEFT JOIN mandals m ON m.id = u.mandal_id
            LEFT JOIN complaints c2
                ON c2.assigned_to = u.id
               AND c2.is_deleted = 0
               AND c2.status NOT IN ('Resolved', 'Closed', 'Withdrawn')
            WHERE {' AND '.join(clauses)}
            GROUP BY u.id
            ORDER BY active_load ASC, u.id ASC
            """,
            tuple(params),
        ).fetchall()

        uj_rows = conn.execute(
            """
            SELECT uj.user_id, ju.town_village_id, ju.name AS tv_name
            FROM user_jurisdictions uj
            JOIN jurisdiction_units ju ON ju.id = uj.jurisdiction_unit_id
            WHERE ju.town_village_id IS NOT NULL AND ju.is_active = 1
            """
        ).fetchall()

    tv_map: dict[int, set[int]] = {}
    tv_names: dict[int, list[str]] = {}
    for ur in uj_rows:
        uid = int(ur["user_id"])
        tv_map.setdefault(uid, set()).add(int(ur["town_village_id"]))
        tv_names.setdefault(uid, []).append(ur["tv_name"])

    comp_tv = comp["town_village_id"]
    comp_mandal = comp["mandal_id"]
    ranked: list[dict] = []
    for e in emps:
        uid = int(e["id"])
        emp_tvs = tv_map.get(uid, set())
        same_village = (comp_tv is not None and int(comp_tv) in emp_tvs)
        cross_village = bool(comp_tv is not None and not same_village)
        cross_mandal = bool(comp_mandal is not None and e["mandal_id"] is not None and int(e["mandal_id"]) != int(comp_mandal))
        tier_rank = 0 if (not cross_village and not cross_mandal) else (1 if not cross_mandal else 2)
        ranked.append({
            "id": uid,
            "username": e["username"],
            "full_name": e["full_name"],
            "mandal_id": e["mandal_id"],
            "mandal_name": e["mandal_name"],
            "villages": ", ".join(tv_names.get(uid, [])) or e["mandal_name"] or "-",
            "active_load": int(e["active_load"] or 0),
            "same_village": same_village,
            "cross_village": cross_village,
            "cross_mandal": cross_mandal,
            "_tier": tier_rank,
        })
    ranked.sort(key=lambda r: (r["_tier"], r["active_load"], r["id"]))
    for r in ranked:
        r.pop("_tier", None)
    return ranked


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


def get_appeal_for_complaint(actor: dict | None, complaint_id: int) -> dict | None:
    get_complaint_detail(actor, int(complaint_id))
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            "SELECT * FROM complaint_appeals WHERE complaint_id = ?",
            (int(complaint_id),),
        ).fetchone()
    return dict(row) if row else None


def get_appeals_for_district(actor: dict | None, *, status_filter: str | None = "Pending") -> list[dict]:
    """List citizen appeals scoped to District Super Admin's district (or all for State Head)."""
    require(actor, "view_admin_oversight")
    clauses = ["c.is_deleted = 0"]
    params: list = []
    if status_filter:
        clauses.append("ca.status = ?")
        params.append(status_filter)
    if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
        clauses.append("c.district_id = ?")
        params.append(int(actor["district_id"]))
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT ca.*, c.incident_id, c.department_id, c.district_id,
                   d.name AS department_name, COALESCE(dist.name, '') AS district_name,
                   u.username AS citizen_username
            FROM complaint_appeals ca
            JOIN complaints c ON c.id = ca.complaint_id
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            JOIN users u ON u.id = ca.user_id
            WHERE {' AND '.join(clauses)}
            ORDER BY ca.created_at DESC, ca.id DESC
            """,
            tuple(params),
        ).fetchall()
    return [dict(r) for r in rows]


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
