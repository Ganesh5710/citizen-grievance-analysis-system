"""
ui/state_head.py
State Head Governance Portal (Top Tier):
  - Read-Only statewide complaint visibility (cannot edit/assign/resolve/delete complaints)
  - District Oversight, Vacancies & Audit Logs
  - Invite & manage District Super Admins (1 tier below)
  - Manage Global Departments, Locations & Urban Bodies, SLA Policies, Priority Rules YAML, and ML Models
  - Escalations, Performance & Forecasting across the whole state
"""

from __future__ import annotations

import html

import streamlit as st

from core.oversight import (
    get_super_admin_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    run_unassigned_escalation_check,
)
from ui.shared import (
    render_escalations_tab,
    render_forecast_and_predictions_tab,
    render_html,
    render_performance_tab,
    render_staff_dashboard,
)
from ui.super_admin import (
    _render_admin_oversight_tab,
    _render_department_management,
    _render_locations_tab,
    _render_ml_models_tab,
    _render_priority_rules_tab,
    _render_sla_settings,
    _render_user_management,
)


def render_state_head_page(user: dict) -> None:
    from analytics.anomaly import detect_anomalies

    run_unassigned_escalation_check()
    detect_anomalies(notify=True)

    display_name = html.escape(str(user.get("full_name", user.get("username", ""))))
    render_html(
        f"""
        <div class="cgs-top-line"></div>
        <h2 style="margin:0 0 4px;">State Head Governance Portal</h2>
        <p class="cgs-muted" style="margin:0 0 24px;">
            Logged in as <b>{display_name}</b> &nbsp;|&nbsp;
            Scope: <b>Statewide (Read-Only on Complaints)</b>
        </p>
        """
    )

    unread_notifs = get_super_admin_notifications(user, unread_only=True, limit=15)
    if unread_notifs:
        with st.expander(f"Escalation & Vacancy Alerts ({len(unread_notifs)} unread)", expanded=True):
            if st.button("Mark All Alerts Read", key="sh_mark_all_notifs_read"):
                mark_all_notifications_read(user)
                st.rerun()
            for n in unread_notifs:
                ncol1, ncol2 = st.columns([5, 1], vertical_alignment="center")
                with ncol1:
                    st.warning(f"{n['title']}: {n['message']} ({n['created_at']} UTC)")
                with ncol2:
                    if st.button("Mark Read", key=f"sh_mark_notif_{n['id']}"):
                        mark_notification_read(user, n["id"])
                        st.rerun()

    (
        tab_complaints,
        tab_oversight,
        tab_super_admins,
        tab_depts,
        tab_locations,
        tab_sla,
        tab_prio_rules,
        tab_ml,
        tab_analytics,
    ) = st.tabs([
        "Complaints (Read-Only)",
        "District Oversight & Vacancies",
        "Manage Super Admins",
        "Departments",
        "Locations & Urban Bodies",
        "SLA Settings",
        "Priority Rules",
        "ML Models",
        "Escalations & Analytics",
    ])

    with tab_complaints:
        st.info("State Head has read-only complaint visibility. District Super Admins and Mandal Admins execute ticket operations.")
        render_staff_dashboard(user, key_prefix="sh")

    with tab_oversight:
        _render_admin_oversight_tab(user)

    with tab_super_admins:
        _render_user_management(user, key_prefix="sh")

    with tab_depts:
        _render_department_management(user)

    with tab_locations:
        _render_locations_tab(user)

    with tab_sla:
        _render_sla_settings(user, read_only=False)

    with tab_prio_rules:
        _render_priority_rules_tab(user, read_only=False)

    with tab_ml:
        _render_ml_models_tab(user, read_only=False)

    with tab_analytics:
        render_escalations_tab(user, key_prefix="sh")
        st.markdown("---")
        render_performance_tab(user)
        st.markdown("---")
        render_forecast_and_predictions_tab(user, key_prefix="sh")
