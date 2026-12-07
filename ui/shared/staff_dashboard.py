"""Staff dashboard view, KPI strip, filters, exports, and escalations queue."""


import streamlit as st

from core.analytics_geo import filter_complaints_by_location
from core.complaints import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    assign_complaint,
    bulk_assign_complaints,
    bulk_close_complaints,
    get_complaint_detail,
    get_complaints,
    get_department_employees,
)
from core.departments import get_all_departments
from core.locations import (
    get_areas,
    get_countries,
    get_districts,
    get_mandals,
    get_states,
    get_towns_villages,
)
from core.performance import get_employee_own_performance
from core.permissions import can
from core.sla import acknowledge_escalation, run_escalation_check
from .analytics_views import _render_ml_explainability_panel
from .complaint_controls import _render_edit_and_delete_controls
from .complaint_views import (
    _render_analytics_charts,
    _render_hotspot_map,
    build_complaints_df,
    render_attachments,
    render_complaint_card,
    render_history,
)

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


def _render_live_staff_kpi_strip(user: dict) -> None:
    """Auto-refreshing read-only KPI summary (forms and filters stay outside this fragment)."""
    try:
        fresh = get_complaints(user)
    except Exception:
        return
    total = len(fresh)
    awaiting = sum(1 for c in fresh if c.get("status") in ("Awaiting Assignment", "Submitted", "Pending"))
    high_priority = sum(1 for c in fresh if c.get("priority") == "High")
    overdue_cnt = sum(1 for c in fresh if c.get("is_overdue"))
    resolved = sum(1 for c in fresh if c.get("status") in ("Resolved", "Closed"))

    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("Total Complaints", total)
    col2.metric("Awaiting / Pending", awaiting)
    col3.metric("High Priority", high_priority)
    col4.metric("Overdue", overdue_cnt)
    col5.metric("Resolved / Closed", resolved)
    st.caption("Live KPI summary refreshes automatically every 30 seconds.")


def render_staff_dashboard(user: dict, key_prefix: str) -> None:
    """
    Shared complaint dashboard for Employee, Admin, and Super Admin.
    Runs automated escalation check on load, shows KPIs including Overdue,
    employee queue tabs / compact self-performance, Plotly charts, location filters, and hotspot map.
    """
    run_escalation_check()

    flash_key = f"{key_prefix}_flash_msg"
    if flash_key in st.session_state:
        st.success(st.session_state.pop(flash_key))

    try:
        complaints = get_complaints(user)
        all_departments = get_all_departments(user)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return
    except Exception as exc:
        st.error(f"Could not load complaints: {exc}")
        return

    is_employee = user.get("role") == "employee"

    if is_employee:
        dept_label = user.get("department") or "Unassigned"
        scope_parts = [f"Department scope: {dept_label}"]
        if user.get("district_name"):
            scope_parts.append(f"District: {user['district_name']}")
        if user.get("mandal_name"):
            scope_parts.append(f"Mandal: {user['mandal_name']}")
        st.caption(" | ".join(scope_parts))
        own_perf = get_employee_own_performance(user)
        p1, p2, p3, p4, p5 = st.columns(5)
        p1.metric("Assigned Handled", own_perf["handled"])
        p2.metric("My Open", own_perf["open"])
        p3.metric("My Resolved", own_perf["resolved"])
        p4.metric(
            "My SLA Met",
            f"{own_perf['sla_met_pct']}%" if own_perf["sla_met_pct"] is not None else "N/A",
        )
        p5.metric(
            "Avg Rating",
            f"{own_perf['avg_rating']}/5" if own_perf["avg_rating"] is not None else "N/A",
        )

    # KPIs (auto-refreshed in isolated fragment without disturbing inputs/filters below)
    st.markdown("### Dashboard Overview")
    total = len(complaints)
    _render_live_staff_kpi_strip(user)

    _render_analytics_charts(complaints)

    st.markdown("---")
    st.markdown("### Complaints List")

    queue_mode = "All"
    if is_employee:
        has_claimable = any(
            c.get("assigned_to") is None and c.get("district_allow_self_claim")
            for c in complaints
        )
        q_opts = ["My Queue", "Unassigned"] if has_claimable else ["My Queue"]
        queue_mode = st.radio(
            "Queue View",
            options=q_opts,
            horizontal=True,
            key=f"{key_prefix}_queue_mode",
        )

    if is_employee:
        filter_col1, filter_col2 = st.columns([3, 1], vertical_alignment="bottom")
        selected_dept_ids = [user.get("department_id")] if user.get("department_id") else []
    else:
        filter_col1, filter_col_dept, filter_col2 = st.columns([2, 2, 1], vertical_alignment="bottom")
        dept_filter_options = [d["id"] for d in all_departments]
        dept_filter_labels = {
            d["id"]: (d["name"] if d["is_active"] else f"{d['name']} (Inactive)")
            for d in all_departments
        }
        with filter_col_dept:
            selected_dept_ids = st.multiselect(
                "Filter by Department",
                options=dept_filter_options,
                default=dept_filter_options,
                format_func=lambda did: dept_filter_labels.get(did, str(did)),
                key=f"{key_prefix}_dept_filter",
            )

    with filter_col1:
        selected_statuses = st.multiselect(
            "Filter by Status",
            options=STATUS_OPTIONS,
            default=STATUS_OPTIONS,
            key=f"{key_prefix}_status_filter",
        )
    with filter_col2:
        overdue_only = st.checkbox("Overdue only", key=f"{key_prefix}_overdue_only")

    # Full Address Hierarchy & DIGIPIN Filters
    countries = get_countries(active_only=True)
    f_country_id = None
    f_state_id = None
    f_dist_id = None
    f_mandal_id = None
    f_tv_id = None
    f_area_id = None

    fc1, fc2, fc3, fc4 = st.columns(4)
    with fc1:
        c_opts: list[int | None] = [None, *[co["id"] for co in countries]]
        c_lbls = {None: "All Countries", **{co["id"]: co["name"] for co in countries}}
        f_country_id = st.selectbox(
            "Country",
            options=c_opts,
            format_func=lambda cid: c_lbls.get(cid, str(cid)),
            key=f"{key_prefix}_country_filter",
        )
    with fc2:
        st_rows = get_states(country_id=f_country_id, active_only=True)
        s_opts: list[int | None] = [None, *[s["id"] for s in st_rows]]
        s_lbls = {None: "All States", **{s["id"]: s["name"] for s in st_rows}}
        f_state_id = st.selectbox(
            "State",
            options=s_opts,
            format_func=lambda sid: s_lbls.get(sid, str(sid)),
            key=f"{key_prefix}_state_filter_{f_country_id}",
        )
    with fc3:
        all_districts = get_districts(state_id=f_state_id, active_only=True)
        dist_opts: list[int | None] = [None, *[d["id"] for d in all_districts]]
        dist_lbls: dict[int | None, str] = {None: "All Districts", **{d["id"]: d["name"] for d in all_districts}}
        f_dist_id = st.selectbox(
            "District",
            options=dist_opts,
            format_func=lambda did: dist_lbls.get(did, str(did)),
            key=f"{key_prefix}_district_filter_{f_state_id}",
        )
    with fc4:
        mandal_rows = get_mandals(f_dist_id) if f_dist_id is not None else []
        if mandal_rows:
            m_opts: list[int | None] = [None, *[m["id"] for m in mandal_rows]]
            m_lbls = {None: "All Sub-districts", **{m["id"]: m["name"] for m in mandal_rows}}
            f_mandal_id = st.selectbox(
                "Sub-district (Mandal)",
                options=m_opts,
                format_func=lambda mid: m_lbls.get(mid, str(mid)),
                key=f"{key_prefix}_mandal_filter_{f_dist_id}",
            )
        else:
            st.caption("Sub-district: select district with mandal data")

    fc5, fc6, fc7, fc8 = st.columns([2, 2, 1, 1], vertical_alignment="bottom")
    with fc5:
        tv_rows = get_towns_villages(f_dist_id, mandal_id=f_mandal_id) if f_dist_id is not None else []
        if tv_rows:
            tv_opts: list[int | None] = [None, *[t["id"] for t in tv_rows]]
            tv_lbls = {None: "All Towns / Villages", **{t["id"]: t["name"] for t in tv_rows}}
            f_tv_id = st.selectbox(
                "Town / Village",
                options=tv_opts,
                format_func=lambda tid: tv_lbls.get(tid, str(tid)),
                key=f"{key_prefix}_tv_filter_{f_dist_id}_{f_mandal_id}",
            )
        else:
            st.caption("Town/Village: select district first")
    with fc6:
        area_rows = get_areas(f_dist_id, mandal_id=f_mandal_id, town_village_id=f_tv_id) if f_dist_id is not None else []
        if area_rows:
            a_opts: list[int | None] = [None, *[a["id"] for a in area_rows]]
            a_lbls = {None: "All Areas", **{a["id"]: a["name"] for a in area_rows}}
            f_area_id = st.selectbox(
                "Area / Locality",
                options=a_opts,
                format_func=lambda aid: a_lbls.get(aid, str(aid)),
                key=f"{key_prefix}_area_filter_{f_dist_id}_{f_mandal_id}_{f_tv_id}",
            )
        else:
            st.caption("Area: select district first")
    with fc7:
        pincode_filter = st.text_input(
            "Pincode",
            max_chars=6,
            placeholder="e.g. 522002",
            key=f"{key_prefix}_pincode_filter",
        )
    with fc8:
        digipin_flagged_only = st.checkbox(
            "DIGIPIN flagged",
            key=f"{key_prefix}_dp_flagged_filter",
        )

    search_query = st.text_input(
        "Search by description, Incident ID, Location, Address, DIGIPIN, Department, or Assignee",
        key=f"{key_prefix}_search",
        placeholder="Type to filter...",
    )

    filtered = complaints
    if queue_mode == "My Queue":
        filtered = [c for c in filtered if c.get("assigned_to") == user.get("id")]
    elif queue_mode == "Unassigned":
        filtered = [c for c in filtered if c.get("assigned_to") is None]

    filtered = [c for c in filtered if c.get("status") in selected_statuses]
    if not is_employee:
        filtered = [c for c in filtered if c.get("department_id") in selected_dept_ids]
    if overdue_only:
        filtered = [c for c in filtered if c.get("is_overdue")]

    filtered = filter_complaints_by_location(
        filtered,
        country_id=f_country_id,
        state_id=f_state_id,
        district_id=f_dist_id,
        mandal_id=f_mandal_id,
        town_village_id=f_tv_id,
        area_id=f_area_id,
        pincode=pincode_filter.strip() or None,
        digipin_flagged_only=digipin_flagged_only,
    )

    if search_query.strip():
        q = search_query.strip().lower()
        filtered = [
            c for c in filtered
            if q in (c.get("text") or "").lower()
            or q in (c.get("incident_id") or "").lower()
            or q in (c.get("department") or "").lower()
            or q in (c.get("location") or "").lower()
            or q in (c.get("formatted_address") or "").lower()
            or q in (c.get("digipin") or "").lower()
            or q in (c.get("state_name") or "").lower()
            or q in (c.get("district_name") or "").lower()
            or q in (c.get("mandal_name") or "").lower()
            or q in (c.get("town_village_name") or "").lower()
            or q in (c.get("area_name") or "").lower()
            or q in (c.get("pincode") or "").lower()
            or q in (c.get("assigned_username") or "unassigned").lower()
        ]

    _render_hotspot_map(filtered, key_prefix=key_prefix)

    page_size = 25
    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + page_size - 1) // page_size)
    page_key = f"{key_prefix}_page_num"
    cur_page = min(int(st.session_state.get(page_key, 1)), total_pages)
    if total_pages > 1:
        pcol1, pcol2 = st.columns([1, 3], vertical_alignment="center")
        with pcol1:
            cur_page = st.number_input(
                f"Page (1 - {total_pages})",
                min_value=1,
                max_value=total_pages,
                value=cur_page,
                step=1,
                key=page_key,
            )
        with pcol2:
            st.caption(f"Showing page {cur_page} of {total_pages} ({total_filtered} matching, {total} total)")
    start_idx = (int(cur_page) - 1) * page_size
    page_rows = filtered[start_idx : start_idx + page_size]

    st.dataframe(build_complaints_df(page_rows), width="stretch", hide_index=True)
    if total_pages <= 1:
        st.caption(f"Showing {total_filtered} of {total} complaints")

    st.markdown("---")
    selectable = filtered if filtered else complaints
    if can(user, "assign_task") and selectable:
        with st.expander("Bulk Operations (Assign / Close Selected Tickets)"):
            inc_to_row = {c["incident_id"]: c for c in selectable if c.get("incident_id")}
            sel_incs = st.multiselect(
                "Select Tickets",
                options=list(inc_to_row.keys()),
                key=f"{key_prefix}_bulk_select",
            )
            bc1, bc2 = st.columns(2)
            with bc1:
                bulk_rem = st.text_input(
                    "Bulk Closing Remark (min 10 chars)",
                    key=f"{key_prefix}_bulk_close_rem",
                    placeholder="Verified resolved / consolidated closing remark...",
                )
                if st.button("Bulk Close Selected", key=f"{key_prefix}_bulk_close_btn"):
                    if not sel_incs:
                        st.warning("Select at least one ticket.")
                    else:
                        try:
                            res_b = bulk_close_complaints(user, [inc_to_row[i]["id"] for i in sel_incs], bulk_rem.strip())
                            st.success(f"Closed {len(res_b['closed'])} ticket(s). Errors: {len(res_b['errors'])}")
                            st.rerun()
                        except (PermissionError, ValueError) as exc:
                            st.error(str(exc))
            with bc2:
                if sel_incs:
                    first_c = inc_to_row[sel_incs[0]]
                    cand_emps = get_department_employees(
                        user,
                        first_c["department_id"],
                        district_id=first_c.get("district_id"),
                        mandal_id=first_c.get("mandal_id"),
                    )
                    if cand_emps:
                        emp_map = {e["id"]: f"{e['username']} ({e['full_name']}) - {e['open_count']} open" for e in cand_emps}
                        bulk_emp = st.selectbox(
                            "Target Employee",
                            options=list(emp_map.keys()),
                            format_func=lambda eid: emp_map[eid],
                            key=f"{key_prefix}_bulk_emp_sel",
                        )
                        if st.button("Bulk Assign Selected", key=f"{key_prefix}_bulk_assign_btn"):
                            res_a = bulk_assign_complaints(
                                user, [inc_to_row[i]["id"] for i in sel_incs], bulk_emp, reason="Bulk assignment"
                            )
                            st.success(f"Assigned {len(res_a['assigned'])} ticket(s). Errors: {len(res_a['errors'])}")
                            st.rerun()

    st.markdown("### Complaint Detail and History")

    incident_ids = [c.get("incident_id") for c in selectable if c.get("incident_id")]
    if not incident_ids:
        st.info("No complaints available in this view.")
        return

    select_key = f"{key_prefix}_detail_select"
    if select_key in st.session_state and st.session_state[select_key] not in incident_ids:
        st.session_state[select_key] = incident_ids[0]

    selected_id = st.selectbox(
        "Select a Complaint (Incident ID)",
        options=incident_ids,
        key=select_key,
    )

    matched = next((c for c in selectable if c.get("incident_id") == selected_id), None)
    if not matched:
        return

    try:
        detail = get_complaint_detail(user, matched["id"])
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return
    except Exception as exc:
        st.error(f"Could not load detail: {exc}")
        return

    render_complaint_card(detail)
    _render_ml_explainability_panel(detail, key_prefix)
    render_attachments(user, detail["id"], key_prefix)
    st.markdown("#### Audit History")
    render_history(detail["id"], user)

    _render_edit_and_delete_controls(user, detail, key_prefix)


def render_escalations_tab(user: dict, key_prefix: str) -> None:
    """Escalations dashboard for Admin and Super Admin sorted by overdue duration."""
    run_escalation_check()

    flash_key = f"{key_prefix}_esc_flash"
    if flash_key in st.session_state:
        st.success(st.session_state.pop(flash_key))

    st.markdown("### Escalated and Overdue Complaints")
    try:
        all_complaints = get_complaints(user)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return

    escalated = [
        c for c in all_complaints
        if c.get("status") not in ("Resolved", "Closed")
        and (c.get("escalation_level", 0) >= 1 or c.get("is_overdue"))
    ]
    escalated.sort(key=lambda c: float(c.get("overdue_hours", 0.0)), reverse=True)

    e1, e2, e3 = st.columns(3)
    e1.metric("Total Escalated / Overdue", len(escalated))
    e2.metric("Level 1 (<= 24h overdue)", sum(1 for c in escalated if c.get("escalation_level") == 1))
    e3.metric("Level 2 (> 24h overdue)", sum(1 for c in escalated if c.get("escalation_level") == 2))

    if not escalated:
        st.info("No complaints are currently overdue or escalated.")
        return

    st.dataframe(build_complaints_df(escalated), width="stretch", hide_index=True)

    incident_ids = [c["incident_id"] for c in escalated]
    sel_key = f"{key_prefix}_esc_select"
    if sel_key in st.session_state and st.session_state[sel_key] not in incident_ids:
        st.session_state[sel_key] = incident_ids[0]

    selected_inc = st.selectbox(
        "Select Escalated Complaint",
        options=incident_ids,
        key=sel_key,
    )
    detail = next(c for c in escalated if c["incident_id"] == selected_inc)
    render_complaint_card(detail)

    ver = f"{detail['id']}_{detail['updated_at']}_{detail['assigned_to']}"
    col_ack, col_reassign = st.columns(2)

    with col_ack:
        with st.form(key=f"{key_prefix}_esc_ack_form_{ver}"):
            ack_note = st.text_area(
                "Acknowledgement Note",
                placeholder="Enter action plan or acknowledgement note...",
                key=f"{key_prefix}_esc_ack_note_{ver}",
            )
            if st.form_submit_button("Log Acknowledgement Note", type="primary"):
                try:
                    acknowledge_escalation(user, detail["id"], ack_note.strip())
                    st.session_state[flash_key] = f"Acknowledgement logged for {detail['incident_id']}."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

    with col_reassign:
        dept_emps = get_department_employees(user, detail["department_id"])
        emp_opts: list[int | None] = [None, *[e["id"] for e in dept_emps]]
        emp_lbls: dict[int | None, str] = {None: "Unassigned"}
        for e in dept_emps:
            emp_lbls[e["id"]] = f"{e['username']} ({e['full_name']}) - {e['open_count']} open"

        cur_emp = detail.get("assigned_to")
        if cur_emp not in emp_opts and cur_emp is not None:
            emp_opts.append(cur_emp)
            emp_lbls[cur_emp] = detail.get("assigned_username") or "Employee"

        with st.form(key=f"{key_prefix}_esc_assign_form_{ver}"):
            new_emp = st.selectbox(
                "Reassign Employee",
                options=emp_opts,
                index=emp_opts.index(cur_emp) if cur_emp in emp_opts else 0,
                format_func=lambda eid: emp_lbls[eid],
                key=f"{key_prefix}_esc_emp_{ver}",
            )
            assign_note = st.text_input(
                "Reassignment Note (optional)",
                key=f"{key_prefix}_esc_assign_note_{ver}",
            )
            if st.form_submit_button("Reassign Complaint"):
                try:
                    assign_complaint(user, detail["id"], new_emp, assign_note.strip())
                    st.session_state[flash_key] = f"Reassigned {detail['incident_id']}."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

