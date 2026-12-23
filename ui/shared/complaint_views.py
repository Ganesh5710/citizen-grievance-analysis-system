"""Complaint table, detail cards, attachments, timeline, maps, and notification inbox."""

import html

import pandas as pd
import plotly.express as px
import streamlit as st

from core.analytics_geo import extract_map_points
from core.complaints import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    get_complaint_history,
)
from core.images import get_images, remove_image
from core.permissions import can
from .styles import render_html

STATUS_OPTIONS = list(VALID_STATUSES)
PRIORITY_OPTIONS = list(VALID_PRIORITIES)

_STATUS_BADGE_CLASSES = {
    "Submitted":           "cgs-badge-neutral",
    "Awaiting Assignment": "cgs-badge-warning",
    "Pending":             "cgs-badge-neutral",
    "Assigned":            "cgs-badge-primary",
    "In Progress":         "cgs-badge-warning",
    "Paused":              "cgs-badge-neutral",
    "Resolved":            "cgs-badge-success",
    "Reopened":            "cgs-badge-danger",
    "Withdrawn":           "cgs-badge-neutral",
    "Closed":              "cgs-badge-neutral",
}

_PRIORITY_BADGE_CLASSES = {
    "High":   "cgs-badge-danger",
    "Medium": "cgs-badge-warning",
    "Low":    "cgs-badge-success",
}


def build_complaints_df(complaints: list[dict]) -> pd.DataFrame:
    """Build a display DataFrame excluding internal user_id."""
    rows = [
        {
            "Incident ID": c.get("incident_id", ""),
            "Description": c.get("text", ""),
            "Location":    c.get("formatted_address") or c.get("location") or "",
            "Department":  c.get("department", "") if c.get("department_is_active", True) else f"{c.get('department', '')} (Inactive)",
            "Priority":    c.get("priority", ""),
            "Status":      c.get("status", ""),
            "Assigned To": c.get("assigned_username") or "Unassigned",
            "Due At":      c.get("due_at") or "",
            "SLA":         f"Overdue ({c.get('overdue_hours', 0)}h)" if c.get("is_overdue") else "On Track",
            "Escalation":  f"Level {c.get('escalation_level', 0)}" if c.get("escalation_level", 0) > 0 else "None",
            "Photos":      int(c.get("photo_count", 0)),
            "Created At":  c.get("created_at", ""),
            "Updated At":  c.get("updated_at", ""),
        }
        for c in complaints
    ]
    if not rows:
        return pd.DataFrame(columns=[
            "Incident ID", "Description", "Location", "Department", "Priority",
            "Status", "Assigned To", "Due At", "SLA", "Escalation", "Photos",
            "Created At", "Updated At",
        ])
    return pd.DataFrame(rows)


def render_complaint_card(detail: dict) -> None:
    """Render a theme-aware complaint detail card with HTML-escaped user inputs."""
    status = str(detail.get("status", "Pending"))
    priority = str(detail.get("priority", "Low"))
    s_cls = _STATUS_BADGE_CLASSES.get(status, "cgs-badge-neutral")
    p_cls = _PRIORITY_BADGE_CLASSES.get(priority, "cgs-badge-neutral")

    incident_esc = html.escape(str(detail.get("incident_id", "")))
    dept_name = str(detail.get("department", ""))
    if not detail.get("department_is_active", True):
        dept_name = f"{dept_name} (Inactive)"
    dept_esc = html.escape(dept_name or "Unknown")
    assigned_esc = html.escape(str(detail.get("assigned_username") or "Unassigned"))
    due_esc = html.escape(str(detail.get("due_at") or "Not set"))
    created_esc = html.escape(str(detail.get("created_at", "")))
    updated_esc = html.escape(str(detail.get("updated_at", "")))
    text_esc = html.escape(str(detail.get("text", "")))
    reopen_count = int(detail.get("reopen_count", 0))
    esc_level = int(detail.get("escalation_level", 0))
    rep_cnt = int(detail.get("report_count", 1) or 1)
    grp_id = detail.get("incident_group_id")

    extra_badges = ""
    if grp_id or rep_cnt > 1:
        g_lbl = f"Cluster #G{grp_id} | " if grp_id else ""
        extra_badges += f' <span class="cgs-badge cgs-badge-primary">{html.escape(g_lbl)}Reports: {rep_cnt}</span>'
    if detail.get("is_overdue"):
        extra_badges += f' <span class="cgs-badge cgs-badge-danger">Overdue ({detail.get("overdue_hours", 0)}h)</span>'
    if esc_level > 0:
        extra_badges += f' <span class="cgs-badge cgs-badge-warning">Escalation Level {esc_level}</span>'
    if detail.get("is_recurring"):
        extra_badges += ' <span class="cgs-badge cgs-badge-purple">Recurring</span>'
    if reopen_count > 0:
        extra_badges += f' <span class="cgs-badge cgs-badge-purple">Reopened x{reopen_count}</span>'

    dur_hrs = detail.get("duration_hours")
    dur_txt = detail.get("duration_matched_text") or ""
    dur_conf = detail.get("duration_confidence")
    prio_reason = detail.get("priority_reason") or ""
    dur_line = ""
    if dur_hrs is not None:
        dur_disp = f"{round(float(dur_hrs) / 24.0, 1)} days ({float(dur_hrs):.1f}h)" if float(dur_hrs) >= 24 else f"{float(dur_hrs):.1f}h"
        conf_str = f", conf {float(dur_conf):.2f}" if dur_conf is not None else ""
        dur_line = f"<p><b>Extracted Duration:</b> {html.escape(dur_disp)} &mdash; <i>\"{html.escape(dur_txt)}\"</i>{html.escape(conf_str)}</p>"
    reason_line = f'<p class="cgs-muted" style="font-size:13px;"><b>Priority Reason:</b> {html.escape(prio_reason)}</p>' if prio_reason else ""

    def _clean_opt(val: object) -> str:
        s = str(val or "").strip()
        return "" if s.lower() == "none" else s

    dist_name = _clean_opt(detail.get("district_name"))
    area_name = _clean_opt(detail.get("area_name"))
    pincode_val = _clean_opt(detail.get("pincode"))
    mandal_name = _clean_opt(detail.get("mandal_name"))
    tv_name = _clean_opt(detail.get("town_village_name"))
    state_name = _clean_opt(detail.get("state_name"))
    country_name = _clean_opt(detail.get("country_name"))
    geo_bits = [
        x
        for x in (
            country_name,
            state_name,
            dist_name,
            mandal_name,
            tv_name,
            area_name,
            f"PIN {pincode_val}" if pincode_val else "",
        )
        if x
    ]
    geo_line = f"<p><b>Jurisdiction:</b> {html.escape(' | '.join(geo_bits))}</p>" if geo_bits else ""

    raw_fmt_addr = _clean_opt(detail.get("formatted_address")) or _clean_opt(detail.get("location"))
    fmt_addr_line = f"<p><b>Formatted Address:</b> {html.escape(raw_fmt_addr)}</p>" if raw_fmt_addr else ""
    struct_parts = []
    house_val = _clean_opt(detail.get("house_no"))
    street_val = _clean_opt(detail.get("street"))
    landmark_val = _clean_opt(detail.get("landmark"))
    digipin_val = _clean_opt(detail.get("digipin"))
    if house_val:
        struct_parts.append(f"<b>House/Flat:</b> {html.escape(house_val)}")
    if street_val:
        struct_parts.append(f"<b>Street/Road:</b> {html.escape(street_val)}")
    if landmark_val:
        struct_parts.append(f"<b>Landmark:</b> {html.escape(landmark_val)}")
    if digipin_val:
        dp_lbl = html.escape(digipin_val)
        if detail.get("digipin_flagged"):
            dp_lbl += ' <span class="cgs-badge cgs-badge-danger">DIGIPIN Flagged</span>'
        struct_parts.append(f"<b>DIGIPIN:</b> {dp_lbl}")
    struct_line = f"<p>{' &nbsp;|&nbsp; '.join(struct_parts)}</p>" if struct_parts else ""
    instr_val = detail.get("assignment_instructions") or ""
    instr_line = f"<p><b>Assignment Instructions:</b> {html.escape(instr_val)}</p>" if instr_val else ""
    assigned_by_esc = html.escape(str(detail.get("assigned_by_username") or ""))
    accepted_esc = html.escape(str(detail.get("accepted_at") or ""))
    assign_meta = ""
    if assigned_by_esc or accepted_esc:
        parts = []
        if assigned_by_esc:
            parts.append(f"<b>Assigned By:</b> {assigned_by_esc}")
        if accepted_esc:
            parts.append(f"<b>Accepted (UTC):</b> {accepted_esc}")
        assign_meta = "<p>" + " &nbsp;|&nbsp; ".join(parts) + "</p>"

    est_res = detail.get("estimated_resolution")
    est_line = ""
    if isinstance(est_res, dict) and est_res.get("label"):
        est_line = (
            f"<p><b>Estimated Resolution Time (Estimate Only):</b> "
            f"{html.escape(str(est_res['label']))} &mdash; <i>{html.escape(str(est_res.get('method', '')))}</i></p>"
        )

    text_html = text_esc.replace("\n", "<br/>")
    render_html(
        f"""
        <div class="cgs-card">
            <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
                <span style="font-size:18px;font-weight:700;">#{incident_esc}</span>
                <span>
                    <span class="cgs-badge {s_cls}">{html.escape(status)}</span>
                    <span class="cgs-badge {p_cls}">{html.escape(priority)} Priority</span>
                    {extra_badges}
                </span>
            </div>
            <p><b>Department:</b> {dept_esc} &nbsp;|&nbsp; <b>Assigned To:</b> {assigned_esc}</p>
            {assign_meta}
            {fmt_addr_line}
            {struct_line}
            {geo_line}
            {instr_line}
            <p><b>Due At (UTC):</b> {due_esc} &nbsp;|&nbsp; <b>Photos:</b> {int(detail.get("photo_count", 0))}</p>
            {est_line}
            {dur_line}
            {reason_line}
            <p class="cgs-muted" style="font-size:13px;"><b>Filed:</b> {created_esc} &nbsp;|&nbsp; <b>Updated:</b> {updated_esc}</p>
            <hr class="cgs-divider"/>
            <p style="margin-bottom:0;">{text_html}</p>
        </div>
        """
    )


def render_attachments(user: dict, complaint_id: int, key_prefix: str) -> None:
    """Render secure in-memory photo attachments grid + optional Admin/Super Admin removal."""
    try:
        images = get_images(user, complaint_id)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return
    except Exception as exc:
        st.warning(f"Could not load attachments: {exc}")
        return

    st.markdown("#### Attachments")
    if not images:
        st.caption("No photos attached to this complaint.")
        return

    can_remove = can(user, "remove_image")
    cols_per_row = 3
    for start in range(0, len(images), cols_per_row):
        cols = st.columns(cols_per_row)
        for col, img in zip(cols, images[start : start + cols_per_row]):
            with col:
                if img["data"]:
                    st.image(img["data"], width="stretch")
                    with st.expander("Full size"):
                        st.image(img["data"], width="stretch")
                size_kb = round(img["file_size"] / 1024.0, 1)
                stage_lbl = "After" if img.get("photo_stage") == "after" else "Initial"
                st.caption(f"[{stage_lbl}] {img['original_filename']} ({size_kb} KB)")

                if can_remove:
                    with st.expander("Remove image"):
                        rem_reason = st.text_input(
                            "Reason (optional)",
                            key=f"{key_prefix}_img_reason_{img['id']}",
                        )
                        rem_confirm = st.checkbox(
                            "Confirm removal",
                            key=f"{key_prefix}_img_confirm_{img['id']}",
                        )
                        if st.button(
                            "Remove Image",
                            key=f"{key_prefix}_img_del_{img['id']}",
                        ):
                            if not rem_confirm:
                                st.error("Tick the confirmation box before removing.")
                            else:
                                try:
                                    remove_image(user, img["id"], rem_reason.strip())
                                    st.session_state[f"{key_prefix}_flash_msg"] = (
                                        f"Removed image '{img['original_filename']}'."
                                    )
                                    st.rerun()
                                except (PermissionError, ValueError) as exc:
                                    st.error(str(exc))


def render_history(complaint_id: int, user: dict) -> None:
    """Render chronological audit log cards for a complaint."""
    try:
        history = get_complaint_history(user, complaint_id)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return
    except Exception as exc:
        st.warning(f"Could not load history: {exc}")
        return

    if not history:
        st.info("No audit updates recorded yet.")
        return

    source_labels = {
        "citizen_selected": "Citizen Selected",
        "citizen_upload":   "Citizen Upload",
        "citizen_feedback": "Citizen Feedback",
        "system":           "System",
        "staff_update":     "Staff Update",
    }

    for entry in history:
        field_name = str(entry.get("field_name") or "status").replace("_", " ").title()
        old_val = str(entry.get("old_value") or entry.get("old_status") or "Initial")
        new_val = str(entry.get("new_value") or entry.get("new_status") or "")
        source = str(entry.get("source") or "staff_update")
        remark = html.escape(str(entry.get("remark") or "No remark"))
        who = html.escape(str(entry.get("actor_username") or "system"))
        when = html.escape(str(entry.get("created_at", "")))

        old_cls = _STATUS_BADGE_CLASSES.get(old_val, "cgs-badge-neutral")
        new_cls = _STATUS_BADGE_CLASSES.get(new_val, "cgs-badge-primary")
        if field_name == "Priority":
            old_cls = _PRIORITY_BADGE_CLASSES.get(old_val, "cgs-badge-neutral")
            new_cls = _PRIORITY_BADGE_CLASSES.get(new_val, "cgs-badge-primary")
        elif field_name in ("Deleted", "Image Removed"):
            new_cls = "cgs-badge-danger"
        elif field_name == "Escalation Level":
            new_cls = "cgs-badge-warning"

        source_label = source_labels.get(source, "Staff Update")

        render_html(
            f"""
            <div class="cgs-card">
                <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;margin-bottom:6px;">
                    <span>
                        <b>{html.escape(field_name)}:</b>&nbsp;
                        <span class="cgs-badge {old_cls}">{html.escape(old_val)}</span>
                        &nbsp;→&nbsp;
                        <span class="cgs-badge {new_cls}">{html.escape(new_val)}</span>
                    </span>
                    <span class="cgs-badge cgs-badge-neutral">{html.escape(source_label)}</span>
                </div>
                <small class="cgs-muted">Actor: <b>{who}</b> on {when} UTC</small>
                <p style="margin-top:8px;margin-bottom:0;font-size:14px;">{remark.replace(chr(10), '<br/>')}</p>
            </div>
            """
        )


def _render_analytics_charts(complaints: list[dict]) -> None:
    """Render Plotly Express charts using Streamlit's native theme."""
    if not complaints:
        return

    raw_df = pd.DataFrame(complaints)
    c1, c2, c3 = st.columns(3)

    with c1:
        dept_counts = raw_df["department"].value_counts().reset_index()
        dept_counts.columns = ["Department", "Count"]
        fig_dept = px.bar(
            dept_counts,
            x="Department",
            y="Count",
            text="Count",
            title="By Department",
            color="Department",
        )
        fig_dept.update_layout(showlegend=False, height=320)
        st.plotly_chart(fig_dept, width="stretch", theme="streamlit")

    with c2:
        status_counts = raw_df["status"].value_counts().reset_index()
        status_counts.columns = ["Status", "Count"]
        fig_status = px.bar(
            status_counts,
            x="Status",
            y="Count",
            text="Count",
            title="By Status",
            color="Status",
        )
        fig_status.update_layout(showlegend=False, height=320)
        st.plotly_chart(fig_status, width="stretch", theme="streamlit")

    with c3:
        prio_counts = raw_df["priority"].value_counts().reset_index()
        prio_counts.columns = ["Priority", "Count"]
        fig_prio = px.pie(
            prio_counts,
            names="Priority",
            values="Count",
            hole=0.5,
            title="By Priority",
        )
        fig_prio.update_layout(height=320)
        st.plotly_chart(fig_prio, width="stretch", theme="streamlit")


def _render_hotspot_map(complaints: list[dict], key_prefix: str) -> None:
    """Render geographic complaint markers & heatmap with area centroid fallback."""
    points = extract_map_points(complaints)
    if not points:
        return

    with st.expander(f"Geographic Hotspot Map & Heatmap ({len(points)} mapped)", expanded=False):
        avg_lat = sum(p["lat"] for p in points) / len(points)
        avg_lon = sum(p["lon"] for p in points) / len(points)

        rendered_folium = False
        try:
            import folium
            from folium.plugins import HeatMap
            from streamlit_folium import st_folium

            fmap = folium.Map(location=[avg_lat, avg_lon], zoom_start=7)
            HeatMap([[p["lat"], p["lon"], p["weight"]] for p in points], radius=18, blur=14).add_to(fmap)
            for p in points[:250]:
                label = f"{p['incident_id']} | {p['department']} | {p['priority']} | {p['district']} ({p['source']})"
                color = "red" if p["priority"] == "High" else ("orange" if p["priority"] == "Medium" else "blue")
                folium.CircleMarker(
                    location=[p["lat"], p["lon"]],
                    radius=6,
                    popup=folium.Popup(label, max_width=280),
                    color=color,
                    fill=True,
                    fill_opacity=0.8,
                ).add_to(fmap)
            st_folium(fmap, height=360, width=None, returned_objects=[], key=f"{key_prefix}_hotspot_folium")
            rendered_folium = True
        except Exception:
            rendered_folium = False

        if not rendered_folium:
            pt_df = pd.DataFrame(points)
            fig_geo = px.scatter_geo(
                pt_df,
                lat="lat",
                lon="lon",
                color="priority",
                hover_name="incident_id",
                hover_data=["department", "status", "district", "pincode", "source"],
                title="Complaint Geo Distribution (Offline Scatter Fallback)",
            )
            fig_geo.update_geos(fitbounds="locations", showcountries=True, showsubunits=True)
            fig_geo.update_layout(height=360)
            st.plotly_chart(fig_geo, width="stretch", theme="streamlit")

        centroid_cnt = sum(1 for p in points if p.get("is_centroid"))
        st.caption(
            f"Showing {len(points)} mapped complaint(s) for staff review "
            f"({centroid_cnt} use area/district centroids where exact DIGIPIN was not provided)."
        )


def render_notification_center(user: dict) -> None:
    """In-app notification inbox & email/in-app preferences bar for every logged-in role."""
    from core.auth import update_own_preferences
    from notifications.service import (
        get_unread_count,
        get_user_inbox,
        mark_all_user_notifications_read,
        mark_user_notification_read,
    )

    unread_cnt = get_unread_count(user)
    lbl = f"Notification Inbox ({unread_cnt} Unread)" if unread_cnt else "Notification Inbox (0 Unread)"
    with st.expander(lbl, expanded=False):
        t_inbox, t_prefs = st.tabs(["Inbox", "Notification Settings"])
        with t_inbox:
            inbox = get_user_inbox(user, unread_only=False, limit=30)
            if unread_cnt > 0:
                if st.button("Mark All Read", key=f"notif_mark_all_{user['id']}"):
                    mark_all_user_notifications_read(user)
                    st.rerun()
            if not inbox:
                st.caption("No in-app notifications yet.")
            else:
                for n in inbox:
                    c1, c2 = st.columns([5, 1], vertical_alignment="center")
                    prefix = "[UNREAD] " if not n["is_read"] else ""
                    with c1:
                        st.markdown(f"**{prefix}{html.escape(str(n['title']))}**")
                        st.write(str(n["body"] or ""))
                        st.caption(f"{n['created_at']} UTC | {n['type']}")
                    with c2:
                        if not n["is_read"]:
                            if st.button("Mark Read", key=f"notif_read_{user['id']}_{n['id']}"):
                                mark_user_notification_read(user, n["id"])
                                st.rerun()

        with t_prefs:
            if "notif_pref_flash" in st.session_state:
                st.success(st.session_state.pop("notif_pref_flash"))
            with st.form(key=f"notif_prefs_form_{user['id']}"):
                p_name = st.text_input("Full Name", value=user.get("full_name") or "", key=f"np_name_{user['id']}")
                p_email = st.text_input("Email Address", value=user.get("email") or "", key=f"np_email_{user['id']}")
                p_phone = st.text_input("Phone (optional)", value=user.get("phone") or "", key=f"np_phone_{user['id']}")
                pc1, pc2 = st.columns(2)
                with pc1:
                    p_in_app = st.checkbox(
                        "Enable In-App Notifications",
                        value=bool(user.get("in_app_notifications", True)),
                        key=f"np_inapp_{user['id']}",
                    )
                with pc2:
                    p_em_on = st.checkbox(
                        "Enable Email Notifications (verified address only)",
                        value=bool(user.get("email_notifications", True)),
                        key=f"np_emon_{user['id']}",
                    )
                save_prefs = st.form_submit_button("Save Notification Preferences", type="primary")
            if save_prefs:
                try:
                    upd = update_own_preferences(
                        user,
                        full_name=p_name.strip(),
                        phone=p_phone.strip(),
                        email=p_email.strip(),
                        email_notifications=p_em_on,
                        in_app_notifications=p_in_app,
                    )
                    st.session_state.user = upd
                    st.session_state["notif_pref_flash"] = "Preferences updated."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

            if user.get("phone"):
                st.caption(
                    f"Mobile: {user['phone']} — "
                    + ("Verified" if user.get("mobile_verified") else "Not Verified (SMS verification not enabled)")
                )

            if user.get("email"):
                if user.get("email_verified"):
                    st.success(f"Verified Email: {user['email']}")
                else:
                    st.warning(
                        f"Email '{user['email']}' is unverified (use the OTP verification flow below to verify an email address)."
                    )

            st.markdown("##### Change Email Address via OTP")
            from core.auth import confirm_email_change, request_email_change

            with st.form(key=f"np_email_chg_req_{user['id']}"):
                new_chg_email = st.text_input("New Email Address", key=f"np_chg_email_inp_{user['id']}")
                if st.form_submit_button("Send Email Change OTP"):
                    try:
                        res = request_email_change(user, new_chg_email.strip())
                        st.session_state[f"np_chg_target_{user['id']}"] = new_chg_email.strip()
                        hint = f" [Console OTP: {res['dev_otp']}]" if res.get("dev_otp") else ""
                        st.info(f"Verification OTP sent to {res['email']} (security notice sent to old email).{hint}")
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))
            if st.session_state.get(f"np_chg_target_{user['id']}"):
                with st.form(key=f"np_email_chg_conf_{user['id']}"):
                    chg_code = st.text_input("Enter 6-Digit Email Change OTP", key=f"np_chg_code_{user['id']}")
                    if st.form_submit_button("Confirm Email Change", type="primary"):
                        try:
                            upd = confirm_email_change(
                                user,
                                st.session_state[f"np_chg_target_{user['id']}"],
                                chg_code.strip(),
                            )
                            st.session_state.user = upd
                            st.session_state.pop(f"np_chg_target_{user['id']}", None)
                            st.session_state["notif_pref_flash"] = f"Email changed and verified: {upd['email']}."
                            st.rerun()
                        except (PermissionError, ValueError) as exc:
                            st.error(str(exc))

