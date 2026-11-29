"""
ui/admin.py
Mandal / Urban Body Admin portal:
  - Complaints tab (full edit: status, remark, department, priority, assign/reassign, remove image)
  - Village Coverage tab (set small=1, medium=2, large=3 employee targets for villages in mandal)
  - Mandal Employees tab (invite 1-tier below inside mandal, deactivate with upward cascade)
  - Review Queue tab (ML / spam alerts in mandal)
  - Escalations tab (overdue queue sorted by overdue duration)
  - Performance & Forecast tabs
"""

import html

import pandas as pd
import streamlit as st

from core.auth import get_user_jurisdictions
from core.locations import get_mandal_village_coverage, set_village_coverage
from ui.shared import (
    render_escalations_tab,
    render_forecast_and_predictions_tab,
    render_html,
    render_performance_tab,
    render_review_queue_tab,
    render_staff_dashboard,
)
from ui.super_admin import _render_user_management


def _render_village_coverage_tab(user: dict) -> None:
    if "adm_vc_flash" in st.session_state:
        st.success(st.session_state.pop("adm_vc_flash"))

    st.markdown("### Village Coverage Sizes & Targets")
    st.caption(
        "Configure staffing targets for towns and villages in your mandal "
        "(Small = 1 employee, Medium = 2 employees, Large = 3 employees by default)."
    )

    rows = get_mandal_village_coverage(user)
    if not rows:
        st.info("No towns or villages found for your assigned mandal scope.")
        return

    df_cov = pd.DataFrame([
        {
            "Village / Town": r["village_name"],
            "Size": str(r["size_category"]).title(),
            "Target Employees": r["target_employees"],
            "Active Assigned": r["assigned_count"],
            "Vacancy Gap": r["vacancy_gap"],
        }
        for r in rows
    ])
    st.dataframe(df_cov, width="stretch", hide_index=True)

    if user.get("mandal_id") is None:
        st.caption("Village coverage updates require a mandal-scoped Admin account.")
        return

    st.markdown("#### Update Village Coverage")
    v_map = {r["town_village_id"]: r for r in rows}
    with st.form("adm_village_coverage_form"):
        c1, c2, c3 = st.columns(3)
        with c1:
            sel_tv = st.selectbox(
                "Select Village / Town",
                options=list(v_map.keys()),
                format_func=lambda vid: f"{v_map[vid]['village_name']} ({v_map[vid]['size_category']}, target {v_map[vid]['target_employees']})",
                key="adm_vc_tv_sel",
            )
        with c2:
            sel_size = st.selectbox(
                "Size Category",
                options=["small", "medium", "large"],
                format_func=lambda s: {"small": "Small (Default 1)", "medium": "Medium (Default 2)", "large": "Large (Default 3)"}[s],
                key="adm_vc_size_sel",
            )
        with c3:
            custom_target = st.number_input(
                "Target Employees (0 = use size default)",
                min_value=0,
                max_value=50,
                value=0,
                step=1,
                key="adm_vc_target_num",
            )
        if st.form_submit_button("Save Village Coverage", type="primary"):
            try:
                upd = set_village_coverage(
                    user,
                    sel_tv,
                    sel_size,
                    target_employees=(int(custom_target) if int(custom_target) > 0 else None),
                )
                st.session_state["adm_vc_flash"] = (
                    f"Updated coverage for {v_map[sel_tv]['village_name']}: "
                    f"{upd['size_category']} (target {upd['target_employees']} employees)."
                )
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))


def render_admin_page(user: dict) -> None:
    from analytics.anomaly import detect_anomalies

    detect_anomalies(notify=True)

    display_name = html.escape(str(user.get("full_name", user.get("username", ""))))
    jurs = get_user_jurisdictions(user["id"]) if user.get("id") else []
    dist_names = sorted({j["district_name"] for j in jurs if j.get("district_name")})
    jur_parts = []
    if user.get("mandal"):
        jur_parts.append(f"Mandal: {user['mandal']}")
    if user.get("district"):
        jur_parts.append(f"District: {user['district']}")
    elif dist_names:
        jur_parts.append(f"District(s): {', '.join(dist_names)}")
    jur_str = html.escape(" | ".join(jur_parts)) if jur_parts else "Legacy Unscoped / All"

    render_html(
        f"""
        <div class="cgs-top-line"></div>
        <h2 style="margin:0 0 4px;">Mandal / Urban Admin Dashboard</h2>
        <p class="cgs-muted" style="margin:0 0 24px;">
            Logged in as <b>{display_name}</b> &nbsp;|&nbsp; Jurisdiction: <b>{jur_str}</b>
        </p>
        """
    )

    (
        tab_complaints,
        tab_coverage,
        tab_employees,
        tab_review,
        tab_escalations,
        tab_perf,
        tab_forecast,
    ) = st.tabs([
        "Complaints",
        "Village Coverage",
        "Mandal Employees",
        "Review Queue",
        "Escalations",
        "Performance",
        "Forecast and Predictions",
    ])

    with tab_complaints:
        render_staff_dashboard(user, key_prefix="adm")

    with tab_coverage:
        _render_village_coverage_tab(user)

    with tab_employees:
        _render_user_management(user, key_prefix="adm")

    with tab_review:
        render_review_queue_tab(user, key_prefix="adm")

    with tab_escalations:
        render_escalations_tab(user, key_prefix="adm")

    with tab_perf:
        render_performance_tab(user)

    with tab_forecast:
        render_forecast_and_predictions_tab(user, key_prefix="adm")
