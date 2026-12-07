"""ML models, priority rules, admin oversight, audit log, and location admin views."""


import pandas as pd
import plotly.express as px
import streamlit as st

from core.auth import (
    get_all_users,
    get_audit_logs,
    get_staff_vacancies,
    reassign_district_to_admin,
)
from core.departments import (
    get_active_departments,
)
from core.locations import (
    create_urban_body_unit,
    get_default_state,
    get_districts,
    get_location_stats,
    reload_locations_admin,
    set_district_self_claim,
)
from core.ml_service import activate_ml_model, list_ml_models, retrain_ml_models
from core.oversight import (
    get_admin_oversight_metrics,
    get_audit_logs_filtered,
    get_district_ranking_metrics,
    get_mandal_ranking_metrics,
    get_super_admin_notifications,
)
from core.priority_rules import (
    get_duration_extraction_logs,
    get_priority_feedback_logs,
    get_priority_rule_audit_logs,
    load_priority_rules,
    save_priority_rules,
)
from core.sla import run_priority_aging_check

ALL_ROLES = ["user", "employee", "admin", "super_admin", "state_head"]


def _render_ml_models_tab(user: dict, *, read_only: bool = False) -> None:
    """ML model registry (retrain/activate restricted to State Head; read-only for District Super Admin)."""
    if "sa_ml_flash" in st.session_state:
        st.success(st.session_state.pop("sa_ml_flash"))

    st.markdown("### ML Model Versions")
    st.caption(
        "Retraining trains on data/synthetic_complaints.csv plus reviewed complaints and saves a "
        "new versioned artifact without auto-activating it. Activate a version only after checking metrics."
    )

    if not read_only and st.button("Retrain Candidate Model Version", key="sa_ml_retrain_btn", type="primary"):
        with st.spinner("Training and evaluating candidate models..."):
            try:
                meta = retrain_ml_models(user)
                st.session_state["sa_ml_flash"] = (
                    f"Trained candidate version {meta['version']} "
                    f"(Dept {meta['department']['best_model']} F1={meta['department']['best_metrics']['test_macro_f1']}, "
                    f"Priority {meta['priority']['best_model']} F1={meta['priority']['best_metrics']['test_macro_f1']}). "
                    "Not activated automatically."
                )
                st.rerun()
            except (PermissionError, Exception) as exc:
                st.error(f"Retraining failed: {exc}")

    models = list_ml_models(user)
    if not models:
        st.info("No trained ML model artifacts found yet. Run scripts/train.py or click Retrain above.")
        return

    df_models = pd.DataFrame([
        {
            "Version": m["version"],
            "Active": "ACTIVE" if m["is_active"] else "Candidate",
            "Dept Model": m["dept_model_name"],
            "Dept Test F1": round(float(m["dept_test_f1"]), 4) if m.get("dept_test_f1") is not None else None,
            "Priority Model": m["priority_model_name"],
            "Priority Test F1": round(float(m["priority_test_f1"]), 4) if m.get("priority_test_f1") is not None else None,
            "Rows": m["training_rows"],
            "Created By": m["created_by_username"],
            "Created (UTC)": m["created_at"],
            "Activated (UTC)": m.get("activated_at") or "",
        }
        for m in models
    ])
    st.dataframe(df_models, width="stretch", hide_index=True)

    inactive = [m for m in models if not m["is_active"]]
    if not read_only and inactive:
        st.markdown("#### Activate a Model Version")
        sel_ver = st.selectbox(
            "Candidate Version",
            options=[m["version"] for m in inactive],
            key="sa_ml_activate_select",
        )
        if st.button("Activate Selected Version", key="sa_ml_activate_btn"):
            try:
                activate_ml_model(user, sel_ver)
                st.session_state["sa_ml_flash"] = f"Activated ML model version {sel_ver}."
                st.rerun()
            except (PermissionError, ValueError, FileNotFoundError) as exc:
                st.error(str(exc))
    elif read_only:
        st.caption("Read-only view. Model retraining and activation are restricted to the State Head.")


def _render_priority_rules_tab(user: dict, *, read_only: bool = False) -> None:
    """Duration Priority Rules (`config/priority_rules.yaml`). Editable by State Head; read-only for District Super Admin."""
    if "sa_pr_flash" in st.session_state:
        st.success(st.session_state.pop("sa_pr_flash"))

    rules = load_priority_rules()
    st.markdown("### Duration-Aware Priority Rules (`config/priority_rules.yaml`)")
    if read_only:
        st.caption("Read-only view. Priority threshold edits are restricted to the State Head.")
        st.json(rules)
        audits = get_priority_rule_audit_logs(user, limit=25)
        if audits:
            st.markdown("#### Priority Rules Audit Log")
            st.dataframe(pd.DataFrame(audits), width="stretch", hide_index=True)
        return
    st.caption("Configure default duration thresholds, faster escalation overrides, and open-ticket aging. Every edit is audit-logged.")

    with st.form(key="sa_priority_rules_form"):
        st.markdown("#### Default Thresholds")
        c1, c2, c3 = st.columns(3)
        with c1:
            def_med = st.number_input(
                "Default Medium >= (hours)",
                min_value=1.0,
                max_value=720.0,
                value=float(rules["default"]["medium_min_hours"]),
                step=1.0,
                key="sa_pr_def_med",
            )
        with c2:
            def_high = st.number_input(
                "Default High >= (hours)",
                min_value=2.0,
                max_value=2160.0,
                value=float(rules["default"]["high_min_hours"]),
                step=1.0,
                key="sa_pr_def_high",
            )
        with c3:
            rev_thresh = st.number_input(
                "Low-Confidence Review Threshold",
                min_value=0.10,
                max_value=0.95,
                value=float(rules.get("review_confidence_threshold", 0.55)),
                step=0.05,
                key="sa_pr_rev_thresh",
            )

        st.markdown("#### Essential Service Department Overrides")
        overrides = dict(rules.get("department_overrides", {}))
        active_depts = [d["name"] for d in get_active_departments()]
        override_depts = sorted(set(list(overrides.keys()) + ["Water", "Electricity"]))
        edited_overrides: dict[str, dict[str, float]] = {}
        for dname in override_depts:
            if dname not in active_depts and dname not in overrides:
                continue
            ov = overrides.get(dname, rules["default"])
            oc1, oc2, oc3 = st.columns([1.2, 1, 1])
            with oc1:
                enabled_ov = st.checkbox(
                    f"Override: {dname}",
                    value=dname in overrides,
                    key=f"sa_pr_ov_en_{dname}",
                )
            with oc2:
                ov_med = st.number_input(
                    f"{dname} Medium >= (hours)",
                    min_value=1.0,
                    max_value=720.0,
                    value=float(ov["medium_min_hours"]),
                    step=1.0,
                    key=f"sa_pr_ov_med_{dname}",
                )
            with oc3:
                ov_high = st.number_input(
                    f"{dname} High >= (hours)",
                    min_value=2.0,
                    max_value=2160.0,
                    value=float(ov["high_min_hours"]),
                    step=1.0,
                    key=f"sa_pr_ov_high_{dname}",
                )
            if enabled_ov:
                edited_overrides[dname] = {"medium_min_hours": ov_med, "high_min_hours": ov_high}

        st.markdown("#### Open Complaint Aging Rules")
        ac1, ac2, ac3 = st.columns(3)
        with ac1:
            aging_enabled = st.checkbox(
                "Enable Automatic Priority Aging",
                value=bool(rules["aging"].get("enabled", True)),
                key="sa_pr_aging_en",
            )
        with ac2:
            aging_low_med = st.number_input(
                "Low -> Medium after (days)",
                min_value=1.0,
                max_value=90.0,
                value=float(rules["aging"]["low_to_medium_days"]),
                step=1.0,
                key="sa_pr_aging_lm",
            )
        with ac3:
            aging_med_high = st.number_input(
                "Medium -> High after (days)",
                min_value=2.0,
                max_value=180.0,
                value=float(rules["aging"]["medium_to_high_days"]),
                step=1.0,
                key="sa_pr_aging_mh",
            )

        audit_note = st.text_input(
            "Audit Reason / Note",
            key="sa_pr_note",
            placeholder="Reason for changing priority thresholds...",
        )
        if st.form_submit_button("Save Priority Rules", type="primary"):
            try:
                save_priority_rules(
                    user,
                    {
                        "default": {"medium_min_hours": def_med, "high_min_hours": def_high},
                        "department_overrides": edited_overrides,
                        "aging": {
                            "enabled": aging_enabled,
                            "low_to_medium_days": aging_low_med,
                            "medium_to_high_days": aging_med_high,
                        },
                        "review_confidence_threshold": rev_thresh,
                    },
                    note=audit_note,
                )
                st.session_state["sa_pr_flash"] = "Priority rules saved and audit-logged."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    if st.button("Run Open Complaint Aging Check Now", key="sa_pr_run_aging_btn"):
        res = run_priority_aging_check()
        st.session_state["sa_pr_flash"] = (
            f"Priority aging complete: {res['low_to_medium']} moved Low->Medium, "
            f"{res['medium_to_high']} moved Medium->High."
        )
        st.rerun()

    st.markdown("---")
    st.markdown("#### Priority Rules Audit Log")
    audits = get_priority_rule_audit_logs(user, limit=30)
    if audits:
        st.dataframe(
            pd.DataFrame([
                {
                    "Time (UTC)": a["created_at"],
                    "Actor": a["actor_username"],
                    "Note": a["note"],
                    "New Config": a["new_config_json"][:140],
                }
                for a in audits
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.caption("No priority rule edits recorded yet.")

    st.markdown("#### Continuous Improvement: Failed / Low-Confidence Duration Extractions")
    dur_logs = get_duration_extraction_logs(user, limit=50)
    if dur_logs:
        st.dataframe(
            pd.DataFrame([
                {
                    "Incident ID": d["incident_id"],
                    "Status": d["status"],
                    "Found Hours": d["found_hours"],
                    "Matched Text": d["matched_text"],
                    "Confidence": d["confidence"],
                    "Reason": d["reason"],
                    "Complaint Text": d["text"][:140],
                    "Created (UTC)": d["created_at"],
                }
                for d in dur_logs
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.caption("No failed or low-confidence duration extractions logged yet.")

    st.markdown("#### Admin Priority Corrections (Training Feedback)")
    fb_logs = get_priority_feedback_logs(user, limit=50)
    if fb_logs:
        st.dataframe(
            pd.DataFrame([
                {
                    "Incident ID": f["incident_id"],
                    "Corrected Priority": f["corrected_priority"],
                    "Duration (h)": f["duration_hours"],
                    "Matched Text": f["matched_text"],
                    "Corrected By": f["corrected_by_username"],
                    "Text": f["text"][:140],
                    "Created (UTC)": f["created_at"],
                }
                for f in fb_logs
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.caption("No priority corrections logged yet.")


def _render_admin_oversight_tab(user: dict) -> None:
    """Super Admin Oversight: admin metrics, unassigned escalation alerts, district handoff, audit filter."""
    if "sa_oversight_flash" in st.session_state:
        st.success(st.session_state.pop("sa_oversight_flash"))

    st.markdown("### Admin Oversight Dashboard")

    try:
        admin_rows = get_admin_oversight_metrics(user)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return

    unread_esc = get_super_admin_notifications(user, unread_only=True, limit=100)
    from notifications.service import get_email_quota_status

    quota = get_email_quota_status()
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Managed Admins", len(admin_rows))
    m2.metric("Unread Escalation Alerts", len(unread_esc))
    m3.metric("Total Overdue in Admin Scopes", sum(r["overdue_in_district"] for r in admin_rows))
    m4.metric(
        "Email Quota Today",
        f"{quota['sent_today']} / {quota['daily_limit']}",
        delta=f"{quota['percent_used']}% used",
    )
    if quota["exhausted"]:
        st.error("Daily email limit reached (100%). Email delivery is paused until tomorrow UTC.")
    elif quota["non_essential_paused"]:
        st.warning("Email quota >= 90%. Non-essential alerts paused; OTP & password reset emails remain active.")

    if admin_rows:
        st.dataframe(
            pd.DataFrame([
                {
                    "Admin": r["username"],
                    "Full Name": r["full_name"],
                    "Active": "Yes" if r["is_active"] else "No",
                    "Districts": r["districts"],
                    "Awaiting Assignment": r["awaiting_assignment"],
                    "Avg Time to Assign (h)": r["avg_time_to_assign_hours"] if r["avg_time_to_assign_hours"] is not None else None,
                    "Overdue in Districts": r["overdue_in_district"],
                    "Reassignments": r["reassignment_count"],
                    "Status Overrides": r["override_count"],
                }
                for r in admin_rows
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No admin accounts found.")

    if user.get("role") == "state_head":
        st.markdown("---")
        st.markdown("### State District Ranking")
        dist_rank = get_district_ranking_metrics(user)
        if dist_rank:
            dr_df = pd.DataFrame([
                {
                    "District": r["district"],
                    "Total": r["total"],
                    "Open": r["open"],
                    "Overdue": r["overdue"],
                    "SLA Compliance (%)": r["sla_compliance_pct"],
                    "Avg Resolution (h)": r["avg_resolution_hours"],
                    "Active Super Admins": r["active_super_admins"],
                    "Vacant Mandals": r["vacant_mandals"],
                }
                for r in dist_rank
            ])
            st.dataframe(dr_df, width="stretch", hide_index=True)
            top_dr = dr_df[dr_df["Total"] > 0]
            if not top_dr.empty:
                fig_d = px.bar(
                    top_dr.head(20),
                    x="District",
                    y=["Overdue", "Open"],
                    barmode="group",
                    title="District Open vs Overdue Backlog",
                )
                fig_d.update_layout(height=320, margin={"t": 40, "b": 10, "l": 10, "r": 10})
                st.plotly_chart(fig_d, width="stretch", theme="streamlit")
        else:
            st.info("No active districts found.")

    st.markdown("---")
    st.markdown("### Mandal / Urban Body Ranking")
    mandal_rank = get_mandal_ranking_metrics(user)
    if mandal_rank:
        mr_df = pd.DataFrame([
            {
                "District": r["district"],
                "Mandal": r["mandal"],
                "Total": r["total"],
                "Open": r["open"],
                "Overdue": r["overdue"],
                "SLA Compliance (%)": r["sla_compliance_pct"],
                "Active Admins": r["active_admins"],
                "Active Employees": r["active_employees"],
            }
            for r in mandal_rank
        ])
        st.dataframe(mr_df, width="stretch", hide_index=True)
        mr_active = mr_df[mr_df["Total"] > 0]
        if not mr_active.empty:
            fig_m = px.bar(
                mr_active.head(25),
                x="Mandal",
                y="SLA Compliance (%)",
                color="District",
                title="Mandal SLA Compliance (%)",
            )
            fig_m.update_layout(height=300, margin={"t": 40, "b": 10, "l": 10, "r": 10})
            st.plotly_chart(fig_m, width="stretch", theme="streamlit")
    else:
        st.info("No mandals found in scope.")

    st.markdown("---")
    st.markdown("### Reassign District Jurisdiction to Another Admin")

    all_districts = get_districts(active_only=True)
    active_admins = [u for u in get_all_users(user) if u["role"] == "admin" and u["is_active"]]
    if all_districts and active_admins:
        rcol1, rcol2 = st.columns(2)
        dist_map = {d["id"]: d["name"] for d in all_districts}
        adm_map = {a["id"]: f"{a['username']} ({a['full_name']})" for a in active_admins}
        with rcol1:
            sel_dist = st.selectbox(
                "District to Reassign / Hand Off",
                options=list(dist_map.keys()),
                format_func=lambda did: dist_map[did],
                key="sa_reassign_dist_sel",
            )
        with rcol2:
            sel_adm = st.selectbox(
                "Target Active Admin",
                options=list(adm_map.keys()),
                format_func=lambda aid: adm_map[aid],
                key="sa_reassign_adm_sel",
            )
        if st.button("Reassign District to Admin", key="sa_reassign_dist_btn", type="primary"):
            try:
                reassign_district_to_admin(user, sel_dist, sel_adm)
                st.session_state["sa_oversight_flash"] = (
                    f"Reassigned district '{dist_map[sel_dist]}' to admin '{adm_map[sel_adm]}'."
                )
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))
    else:
        st.caption("Need at least one active district and one active admin for district handoff.")

    st.markdown("---")
    st.markdown("### Coverage Vacancies & Staff Gaps")
    try:
        vac = get_staff_vacancies(user)
        v1, v2, v3 = st.columns(3)
        v1.metric("Vacant Districts (No Super Admin)", len(vac.get("vacant_districts", [])))
        v2.metric("Vacant Mandals (No Admin)", len(vac.get("vacant_mandals", [])))
        v3.metric("Understaffed Villages", len(vac.get("understaffed_villages", [])))
        if vac.get("vacant_districts"):
            st.warning(
                "Districts without active Super Admin: "
                + ", ".join(v["district_name"] for v in vac["vacant_districts"][:10])
            )
        if vac.get("vacant_mandals"):
            st.warning(
                "Mandals without active Admin (up to 15): "
                + ", ".join(f"{v['mandal_name']} ({v['district_name']})" for v in vac["vacant_mandals"][:15])
            )
    except Exception:
        pass

    sys_audits = get_audit_logs(user, limit=40)
    if sys_audits:
        st.markdown("#### Governance & Staff Lifecycle Audit Log")
        st.dataframe(pd.DataFrame(sys_audits), width="stretch", hide_index=True)

    from core.complaints import decide_complaint_appeal, get_appeals_for_district

    st.markdown("---")
    st.markdown("### Citizen Appeals Queue")
    appeals = get_appeals_for_district(user, status_filter="Pending")
    if appeals:
        for ap in appeals:
            with st.expander(f"Appeal #{ap['id']} — Ticket #{ap['incident_id']} ({ap['district_name']})", expanded=True):
                st.write(f"**Citizen:** {ap['citizen_username']} | **Submitted:** {ap['created_at']} UTC")
                st.write(f"**Appeal Reason:** {ap['reason']}")
                if user.get("role") == "super_admin":
                    dec_note = st.text_input(
                        "Decision Note (min 5 chars)",
                        key=f"sa_ap_note_{ap['id']}",
                        placeholder="Reason for upholding or rejecting appeal...",
                    )
                    ac1, ac2 = st.columns(2)
                    with ac1:
                        if st.button("Uphold & Reopen Ticket", key=f"sa_ap_uphold_{ap['id']}", type="primary"):
                            try:
                                decide_complaint_appeal(user, ap["id"], "Upheld_Reopened", dec_note.strip())
                                st.session_state["sa_oversight_flash"] = f"Appeal #{ap['id']} upheld; ticket reopened."
                                st.rerun()
                            except (PermissionError, ValueError) as exc:
                                st.error(str(exc))
                    with ac2:
                        if st.button("Reject Appeal", key=f"sa_ap_rej_{ap['id']}"):
                            try:
                                decide_complaint_appeal(user, ap["id"], "Rejected", dec_note.strip())
                                st.session_state["sa_oversight_flash"] = f"Appeal #{ap['id']} rejected."
                                st.rerun()
                            except (PermissionError, ValueError) as exc:
                                st.error(str(exc))
    else:
        st.caption("No pending citizen appeals in your scope.")

    st.markdown("---")
    st.markdown("### Filtered Audit Log (by Admin / District)")

    all_admins_all = [u for u in get_all_users(user) if u["role"] in ("admin", "super_admin")]
    adm_filter_opts: list[int | None] = [None, *[a["id"] for a in all_admins_all]]
    adm_filter_lbls: dict[int | None, str] = {
        None: "All Admins",
        **{a["id"]: f"{a['username']} ({a['role']})" for a in all_admins_all},
    }
    dist_filter_opts: list[int | None] = [None, *[d["id"] for d in all_districts]]
    dist_filter_lbls: dict[int | None, str] = {
        None: "All Districts",
        **{d["id"]: d["name"] for d in all_districts},
    }

    af1, af2 = st.columns(2)
    with af1:
        f_adm = st.selectbox(
            "Filter by Actor (Admin / Super Admin)",
            options=adm_filter_opts,
            format_func=lambda aid: adm_filter_lbls.get(aid, str(aid)),
            key="sa_audit_adm_filter",
        )
    with af2:
        f_dist = st.selectbox(
            "Filter by District",
            options=dist_filter_opts,
            format_func=lambda did: dist_filter_lbls.get(did, str(did)),
            key="sa_audit_dist_filter",
        )

    audit_rows = get_audit_logs_filtered(user, admin_user_id=f_adm, district_id=f_dist, limit=150)
    if audit_rows:
        st.dataframe(
            pd.DataFrame([
                {
                    "Time (UTC)": r["created_at"],
                    "Incident ID": r["incident_id"],
                    "District": r["district_name"] or "-",
                    "Actor": r["actor_username"],
                    "Role": r["actor_role"] or "-",
                    "Field": r["field_name"],
                    "Old Value": r["old_value"] or "-",
                    "New Value": r["new_value"] or "-",
                    "Remark": (r["remark"] or "")[:120],
                }
                for r in audit_rows
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.caption("No audit records match the selected filters.")


def _render_locations_tab(user: dict) -> None:
    """Super Admin Locations view: AP official India Post summary, stats, and reload control."""
    if "sa_loc_flash" in st.session_state:
        st.success(st.session_state.pop("sa_loc_flash"))

    st.markdown("### Location Directory & Jurisdiction Data")
    default_st = get_default_state()
    stats = get_location_stats()

    st.caption(
        f"Configured default region: {default_st['name'] if default_st else 'Andhra Pradesh'} "
        "(official data.gov.in India Post pincode directory)."
    )

    k1, k2, k3, k4, k5, k6, k7 = st.columns(7)
    k1.metric("Countries", stats.get("countries", 1))
    k2.metric("States", stats["states"])
    k3.metric("Districts", stats["districts"])
    k4.metric("Mandals", stats["mandals"])
    k5.metric("Towns / Villages", stats.get("towns_villages", 0))
    k6.metric("Areas / POs", stats["areas"])
    k7.metric("Pincodes", stats["pincodes"])

    if st.button("Reload Official India Post & LGD Data", key="sa_reload_loc_btn", type="primary"):
        try:
            summary = reload_locations_admin(user)
            lgd_part = ""
            if summary.get("lgd"):
                lgd = summary["lgd"]
                lgd_part = (
                    f" | LGD: {lgd['loaded_mandals']} mandals, "
                    f"{lgd['loaded_towns_villages']} towns/villages, {lgd['skipped_rows']} skipped"
                )
            st.session_state["sa_loc_flash"] = (
                f"India Post: {summary['loaded_districts']} districts, {summary['loaded_areas']} areas, "
                f"{summary['loaded_pincodes']} pincodes added ({summary['skipped_rows']} skipped){lgd_part}."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Location reload failed: {exc}")

    logs = stats.get("recent_loads", [])
    if logs:
        st.markdown("#### Recent Location Import Logs")
        st.dataframe(pd.DataFrame(logs), width="stretch", hide_index=True)

    dists = get_districts(active_only=True)
    if dists:
        st.markdown("#### Register Urban Body Jurisdiction Unit")
        ub_d_opts = [user["district_id"]] if (user.get("role") == "super_admin" and user.get("district_id")) else [d["id"] for d in dists]
        ub_d_map = {d["id"]: d["name"] for d in dists}
        ub_c1, ub_c2, ub_c3 = st.columns([1.5, 2, 1], vertical_alignment="bottom")
        with ub_c1:
            ub_dist = st.selectbox(
                "District",
                options=ub_d_opts,
                format_func=lambda did: ub_d_map.get(did, str(did)),
                key="sa_ub_dist",
            )
        with ub_c2:
            ub_name = st.text_input(
                "Urban Body Name",
                key="sa_ub_name",
                placeholder="e.g. Guntur Municipal Corporation",
            )
        with ub_c3:
            if st.button("Add Urban Body", key="sa_ub_add_btn", width="stretch"):
                try:
                    created_ub = create_urban_body_unit(user, ub_dist, ub_name.strip())
                    st.session_state["sa_loc_flash"] = f"Added Urban Body unit '{created_ub['name']}'."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

        st.markdown("#### District Self-Claim Policy (Default: Disabled)")
        d_map = {d["id"]: d for d in dists}
        scol1, scol2 = st.columns([2, 1], vertical_alignment="bottom")
        with scol1:
            sel_sc_dist = st.selectbox(
                "Select District",
                options=list(d_map.keys()),
                format_func=lambda did: f"{d_map[did]['name']} (Self-claim: {'ON' if d_map[did].get('allow_self_claim') else 'OFF'})",
                key="sa_sc_dist_sel",
            )
        cur_sc = bool(d_map[sel_sc_dist].get("allow_self_claim"))
        with scol2:
            if st.button(
                "Disable Self-Claim" if cur_sc else "Enable Self-Claim",
                key="sa_sc_toggle_btn",
                width="stretch",
            ):
                set_district_self_claim(user, sel_sc_dist, not cur_sc)
                st.session_state["sa_loc_flash"] = (
                    f"Self-claim {'disabled' if cur_sc else 'enabled'} for {d_map[sel_sc_dist]['name']}."
                )
                st.rerun()

        st.markdown("#### Loaded Districts")
        st.dataframe(
            pd.DataFrame([
                {
                    "ID": d["id"],
                    "District": d["name"],
                    "Self-Claim Allowed": "Yes" if d.get("allow_self_claim") else "No",
                }
                for d in dists
            ]),
            width="stretch",
            hide_index=True,
        )

