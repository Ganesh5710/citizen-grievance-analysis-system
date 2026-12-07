"""Super Admin control panel package."""

import html

import pandas as pd
import plotly.express as px
import streamlit as st

from core.auth import (
    get_all_users,
    get_audit_logs,
    get_staff_vacancies,
    invite_staff_member,
    reassign_district_to_admin,
    reset_user_password,
    set_user_active,
    set_user_department,
)
from core.departments import (
    create_department,
    get_active_departments,
    get_all_departments,
    rename_department,
    set_department_active,
)
from core.locations import (
    create_urban_body_unit,
    get_default_state,
    get_districts,
    get_jurisdiction_units,
    get_location_stats,
    get_mandals,
    get_towns_villages,
    reload_locations_admin,
    set_district_self_claim,
)
from core.permissions import ALLOWED_CHILD_ROLE
from core.ml_service import activate_ml_model, list_ml_models, retrain_ml_models
from core.moderation import get_moderation_audit_logs, lift_spam_block
from core.oversight import (
    get_admin_oversight_metrics,
    get_audit_logs_filtered,
    get_district_ranking_metrics,
    get_mandal_ranking_metrics,
    get_super_admin_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    run_unassigned_escalation_check,
)
from core.priority_rules import (
    get_duration_extraction_logs,
    get_priority_feedback_logs,
    get_priority_rule_audit_logs,
    load_priority_rules,
    save_priority_rules,
)
from core.sla import VALID_PRIORITIES, get_sla_policies, run_priority_aging_check, update_sla_policy
from ui.shared import (
    render_escalations_tab,
    render_forecast_and_predictions_tab,
    render_html,
    render_performance_tab,
    render_review_queue_tab,
    render_staff_dashboard,
)
from .models_oversight import (
    _render_admin_oversight_tab,
    _render_locations_tab,
    _render_ml_models_tab,
    _render_priority_rules_tab,
)
from .users_depts import (
    _render_department_management,
    _render_sla_settings,
    _render_user_management,
    render_invite_subordinate_panel,
)

ALL_ROLES = ["user", "employee", "admin", "super_admin", "state_head"]


def render_super_admin_page(user: dict) -> None:
    """District Super Admin Command Center: oversees mandals, cross-mandal assignments, overrides, soft-deletes & mandal admins."""
    from analytics.anomaly import detect_anomalies
    run_unassigned_escalation_check()
    detect_anomalies(notify=True)

    display_name = html.escape(str(user.get("full_name", user.get("username", ""))))
    dist_lbl = html.escape(str(user.get("district") or "All Districts (Legacy Scope)"))
    render_html(
        f"""
        <h2 style="margin:0 0 4px;">District Super Admin Control Panel</h2>
        <p class="cgs-muted" style="margin:0 0 20px;">
            Logged in as <b>{display_name}</b> &nbsp;|&nbsp; District Scope: <b>{dist_lbl}</b>
        </p>
        """
    )

    unread_notifs = get_super_admin_notifications(user, unread_only=True, limit=15)
    if unread_notifs:
        with st.expander(f"Unassigned Escalation & Vacancy Alerts ({len(unread_notifs)} unread)", expanded=True):
            if st.button("Mark All Alerts Read", key="sa_mark_all_notifs_read"):
                mark_all_notifications_read(user)
                st.rerun()
            for n in unread_notifs:
                ncol1, ncol2 = st.columns([5, 1], vertical_alignment="center")
                with ncol1:
                    st.warning(f"{n['title']}: {n['message']} ({n['created_at']} UTC)")
                with ncol2:
                    if st.button("Mark Read", key=f"sa_mark_notif_{n['id']}"):
                        mark_notification_read(user, n["id"])
                        st.rerun()

    (
        tab_complaints,
        tab_oversight,
        tab_admins,
        tab_review,
        tab_escalations,
        tab_perf,
        tab_forecast,
        tab_policies,
    ) = st.tabs([
        "District Complaints",
        "Mandal Oversight & Vacancies",
        "Mandal Admins",
        "Review Queue & Moderation",
        "Escalations",
        "Performance",
        "Forecast and Predictions",
        "Policies & ML (Read-Only)",
    ])

    with tab_complaints:
        render_staff_dashboard(user, key_prefix="sa")

    with tab_oversight:
        _render_admin_oversight_tab(user)

    with tab_admins:
        _render_user_management(user, key_prefix="sa")

    with tab_review:
        render_review_queue_tab(user, key_prefix="sa")
        mod_logs = get_moderation_audit_logs(user, limit=30)
        if mod_logs:
            st.markdown("---")
            st.markdown("### Spam & Moderation Audit Log")
            st.dataframe(pd.DataFrame(mod_logs), width="stretch", hide_index=True)

    with tab_escalations:
        render_escalations_tab(user, key_prefix="sa")

    with tab_perf:
        render_performance_tab(user)

    with tab_forecast:
        render_forecast_and_predictions_tab(user, key_prefix="sa")

    with tab_policies:
        dists = get_districts(active_only=True)
        target_dists = [d for d in dists if user.get("district_id") is None or d["id"] == user.get("district_id")]
        if target_dists:
            st.markdown("### District Urban Bodies & Self-Claim Policy")
            d0 = target_dists[0]
            ub_c1, ub_c2 = st.columns([2, 1], vertical_alignment="bottom")
            with ub_c1:
                ub_name = st.text_input(
                    f"Register Urban Body in {d0['name']}",
                    key="sa_ro_ub_name",
                    placeholder="e.g. Guntur Municipal Corporation",
                )
            with ub_c2:
                if st.button("Add Urban Body", key="sa_ro_ub_btn", width="stretch"):
                    try:
                        created_ub = create_urban_body_unit(user, d0["id"], ub_name.strip())
                        st.success(f"Added Urban Body unit '{created_ub['name']}'.")
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

            cur_sc = bool(d0.get("allow_self_claim"))
            if st.button(
                f"{'Disable' if cur_sc else 'Enable'} Employee Self-Claim in {d0['name']}",
                key="sa_ro_sc_btn",
            ):
                try:
                    set_district_self_claim(user, d0["id"], not cur_sc)
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))
        st.markdown("---")
        _render_sla_settings(user, read_only=True)
        st.markdown("---")
        _render_priority_rules_tab(user, read_only=True)
        st.markdown("---")
        _render_ml_models_tab(user, read_only=True)

