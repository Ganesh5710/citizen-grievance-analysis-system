"""Complaint submission workflow."""

from contextlib import closing
import json
import uuid

from core.classifier import classify
from core.config import get_env_float
import core.database as _db
from core.images import (
    MAX_IMAGES_PER_COMPLAINT,
    prepare_images,
    save_prepared_images_in_conn,
)
from core.locations import build_formatted_address, resolve_location_selection
from core.moderation import assess_submission_safety
from core.permissions import require
from core.security import sanitize_text
from core.sla import compute_due_at
from core.utils import format_utc as _fmt_dt, utc_now as _utc_now
from core.wards import find_nearest_ward
from geo.digipin import check_digipin_against_location
from ml.classifier import predict_complaint
from nlp.duration import looks_like_unparsed_duration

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

