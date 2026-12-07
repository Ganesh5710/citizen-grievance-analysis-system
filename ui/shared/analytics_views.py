"""Performance metrics, ML explainability, review queue, and workload forecasting views."""


import pandas as pd
import plotly.express as px
import streamlit as st

from core.complaints import (
    VALID_PRIORITIES,
    VALID_STATUSES,
)
from core.departments import get_active_departments, get_all_departments
from core.locations import (
    get_districts,
)
from core.ml_service import get_review_queue, resolve_review_item
from core.performance import get_performance_metrics
from core.permissions import can
from core.reports import (
    export_audit_logs_csv,
    export_complaints_csv,
    export_complaints_pdf,
    export_complaints_xlsx,
)
from ml.classifier import explain_with_lime, has_emergency_keyword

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



def render_performance_tab(user: dict) -> None:
    """Admin and Super Admin Performance Analytics tab (per department & per employee)."""
    st.markdown("### Performance Metrics")
    try:
        data = get_performance_metrics(user)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return

    by_dept = data["by_department"]
    by_emp = data["by_employee"]

    st.markdown("#### Department Performance")
    dept_df = pd.DataFrame([
        {
            "Department":           d["department"] if d["department_is_active"] else f"{d['department']} (Inactive)",
            "Handled":              d["handled"],
            "Resolved / Closed":    d["resolved"],
            "Open":                 d["open"],
            "Avg Resolution (hrs)": d["avg_resolution_hours"],
            "SLA Met %":            d["sla_met_pct"],
            "Reopen Rate %":        d["reopen_rate_pct"],
            "Avg Rating":           d["avg_rating"],
        }
        for d in by_dept
    ])
    st.dataframe(dept_df, width="stretch", hide_index=True)

    active_dept_rows = [d for d in by_dept if d["handled"] > 0]
    if active_dept_rows:
        chart_df = pd.DataFrame(active_dept_rows)
        c1, c2 = st.columns(2)
        with c1:
            fig_vol = px.bar(
                chart_df,
                x="department",
                y=["resolved", "open"],
                barmode="group",
                title="Resolved vs Open by Department",
                labels={"value": "Complaints", "department": "Department", "variable": "State"},
            )
            st.plotly_chart(fig_vol, width="stretch", theme="streamlit")
        with c2:
            sla_df = chart_df.dropna(subset=["sla_met_pct"])
            if not sla_df.empty:
                fig_sla = px.bar(
                    sla_df,
                    x="department",
                    y="sla_met_pct",
                    text="sla_met_pct",
                    title="SLA Met (%) by Department",
                    labels={"sla_met_pct": "SLA Met (%)", "department": "Department"},
                )
                st.plotly_chart(fig_sla, width="stretch", theme="streamlit")

    st.markdown("---")
    st.markdown("#### Employee Performance")
    if not by_emp:
        st.info("No employee accounts found.")
        return

    emp_df = pd.DataFrame([
        {
            "Employee":             e["username"],
            "Full Name":            e["full_name"],
            "Department":           e["department"],
            "Active":               "Yes" if e["is_active"] else "No",
            "Handled":              e["handled"],
            "Resolved / Closed":    e["resolved"],
            "Open":                 e["open"],
            "Avg Resolution (hrs)": e["avg_resolution_hours"],
            "SLA Met %":            e["sla_met_pct"],
            "Reopen Rate %":        e["reopen_rate_pct"],
            "Avg Rating":           e["avg_rating"],
        }
        for e in by_emp
    ])
    st.dataframe(emp_df, width="stretch", hide_index=True)

    handled_emps = [e for e in by_emp if e["handled"] > 0]
    if handled_emps:
        emp_chart_df = pd.DataFrame(handled_emps)
        fig_emp = px.bar(
            emp_chart_df,
            x="username",
            y=["resolved", "open"],
            barmode="group",
            title="Complaints Handled by Employee",
            labels={"value": "Complaints", "username": "Employee", "variable": "State"},
        )
        st.plotly_chart(fig_emp, width="stretch", theme="streamlit")

    if can(user, "export_reports"):
        st.markdown("---")
        st.markdown("#### Governance Reports & Filtered Exports (CSV, Excel, PDF & Audit Trail)")
        st.caption("All exports respect your district/department jurisdiction and omit citizen personal identifiers.")
        fc1, fc2, fc3, fc4 = st.columns(4)
        exp_start = fc1.date_input("Start Date (UTC)", value=None, key=f"perf_exp_start_{user['id']}")
        exp_end = fc2.date_input("End Date (UTC)", value=None, key=f"perf_exp_end_{user['id']}")

        all_dists = get_districts()
        if user.get("role") == "admin":
            assigned_dids = set(int(x) for x in (user.get("assigned_districts") or []))
            if not assigned_dids and user.get("district_id") is not None:
                assigned_dids = {int(user["district_id"])}
            scope_dists = [d for d in all_dists if int(d["id"]) in assigned_dids]
        else:
            scope_dists = all_dists
        dist_map = {"All": None, **{d["name"]: d["id"] for d in scope_dists}}
        sel_dist_lbl = fc3.selectbox("District", options=list(dist_map.keys()), key=f"perf_exp_dist_{user['id']}")

        dept_opts = get_all_departments(user)
        if user.get("role") == "admin" and user.get("department_id") is not None:
            dept_opts = [d for d in dept_opts if int(d["id"]) == int(user["department_id"])]
        dept_map = {"All": None, **{d["name"]: d["id"] for d in dept_opts}}
        sel_dept_lbl = fc4.selectbox("Department", options=list(dept_map.keys()), key=f"perf_exp_dept_{user['id']}")

        kw = dict(
            start_date=exp_start.isoformat() if exp_start else None,
            end_date=exp_end.isoformat() if exp_end else None,
            district_id=dist_map[sel_dist_lbl],
            department_id=dept_map[sel_dept_lbl],
        )
        try:
            dc1, dc2, dc3, dc4 = st.columns(4)
            with dc1:
                st.download_button(
                    "Export Complaints CSV",
                    data=export_complaints_csv(user, **kw),
                    file_name="grievance_report.csv",
                    mime="text/csv",
                    key=f"dl_rep_csv_{user['id']}",
                    width="stretch",
                )
            with dc2:
                st.download_button(
                    "Export Excel (.xlsx)",
                    data=export_complaints_xlsx(user, **kw),
                    file_name="grievance_report.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"dl_rep_xlsx_{user['id']}",
                    width="stretch",
                )
            with dc3:
                st.download_button(
                    "Export Summary PDF",
                    data=export_complaints_pdf(user, **kw),
                    file_name="grievance_report.pdf",
                    mime="application/pdf",
                    key=f"dl_rep_pdf_{user['id']}",
                    width="stretch",
                )
            with dc4:
                st.download_button(
                    "Export Audit Log CSV",
                    data=export_audit_logs_csv(user, **kw),
                    file_name="grievance_audit_log.csv",
                    mime="text/csv",
                    key=f"dl_rep_audit_{user['id']}",
                    width="stretch",
                )
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))


def _render_ml_explainability_panel(detail: dict, key_prefix: str) -> None:
    """Display ML department suggestion, confidence, top contributing terms, and LIME attribution."""
    sugg = detail.get("ml_suggested_department")
    conf = detail.get("ml_confidence")
    terms = detail.get("ml_top_terms") or []
    emergency = has_emergency_keyword(detail.get("text", ""))

    if not sugg and not emergency:
        return

    with st.expander("AI Classification and Explainability"):
        c1, c2, c3 = st.columns(3)
        c1.metric("ML Suggested Department", sugg or "N/A")
        c2.metric("Confidence", f"{round(float(conf) * 100, 1)}%" if conf is not None else "N/A")
        c3.metric("Emergency Keyword Rule", "Triggered (High)" if emergency else "Not triggered")

        if detail.get("priority_reason"):
            st.info(f"Priority Engine Decision: {detail['priority_reason']}")
        if detail.get("duration_hours") is not None:
            st.caption(
                f"Extracted Duration: {detail['duration_hours']}h "
                f"('{detail.get('duration_matched_text', '')}', confidence={detail.get('duration_confidence')}) | "
                f"Recurring: {'Yes' if detail.get('is_recurring') else 'No'}"
            )

        if sugg and sugg.lower() != str(detail.get("department", "")).lower():
            st.warning(
                f"Citizen chose '{detail.get('department')}', while ML suggested '{sugg}'."
            )

        if terms:
            st.caption("Top weighted model features for predicted class:")
            term_df = pd.DataFrame(
                [{"Term / N-gram": t.get("term", ""), "Contribution Weight": t.get("weight", 0.0)} for t in terms]
            )
            st.dataframe(term_df, width="stretch", hide_index=True)

        lime_key = f"{key_prefix}_lime_cache_{detail['id']}"
        if st.button("Compute LIME Word Attribution", key=f"{key_prefix}_lime_btn_{detail['id']}"):
            st.session_state[lime_key] = explain_with_lime(detail.get("text", ""), num_features=8)

        if lime_key in st.session_state:
            lime_terms = st.session_state[lime_key]
            if lime_terms:
                lime_df = pd.DataFrame(
                    [{"Word / Phrase": item["term"], "LIME Weight": item["weight"]} for item in lime_terms]
                )
                fig_lime = px.bar(
                    lime_df,
                    x="LIME Weight",
                    y="Word / Phrase",
                    orientation="h",
                    title="LIME Local Explanation",
                )
                fig_lime.update_layout(height=280)
                st.plotly_chart(fig_lime, width="stretch", theme="streamlit")
            else:
                st.caption("LIME attribution unavailable in fallback mode.")


def render_review_queue_tab(user: dict, key_prefix: str) -> None:
    """Paginated Review Queue for Admin and Super Admin."""
    if not can(user, "view_review_queue"):
        st.error("Permission denied.")
        return

    flash_key = f"{key_prefix}_rq_flash"
    if flash_key in st.session_state:
        st.success(st.session_state.pop(flash_key))

    st.markdown("### AI Review Queue")
    st.caption(
        "Complaints flagged for low ML confidence, citizen-vs-ML department disagreement, "
        "photo disagreement, or suspected spam."
    )

    col_f1, col_f2 = st.columns([2, 1])
    with col_f1:
        status_filter = st.selectbox(
            "Queue Status",
            options=["Pending", "Resolved", "All"],
            index=0,
            key=f"{key_prefix}_rq_status_filter",
        )
    with col_f2:
        page_num = int(
            st.number_input(
                "Page",
                min_value=1,
                value=1,
                step=1,
                key=f"{key_prefix}_rq_page",
            )
        )

    page_size = 20
    offset = (page_num - 1) * page_size
    items = get_review_queue(
        user,
        status_filter=None if status_filter == "All" else status_filter,
        limit=page_size,
        offset=offset,
    )

    if not items:
        st.info("No review items match the selected filter.")
        return

    df_rq = pd.DataFrame([
        {
            "Review ID": it["id"],
            "Incident ID": it["incident_id"],
            "Reason": it["reason"],
            "Citizen Dept": it["citizen_department"],
            "ML Suggested": it.get("ml_suggested_department") or "",
            "Confidence": round(float(it["ml_confidence"]), 3) if it.get("ml_confidence") is not None else None,
            "Current Dept": it["current_department_name"],
            "Status": it["status"],
            "Action": it.get("resolution_action") or "",
            "Created (UTC)": it["created_at"],
        }
        for it in items
    ])
    st.dataframe(df_rq, width="stretch", hide_index=True)

    pending_items = [it for it in items if it["status"] == "Pending"]
    if not pending_items or not can(user, "resolve_review_item"):
        return

    st.markdown("---")
    st.markdown("#### Resolve Flagged Item")
    selected_rq_id = st.selectbox(
        "Select Pending Review Item",
        options=[it["id"] for it in pending_items],
        format_func=lambda rid: next(
            f"#{x['incident_id']} - {x['reason']} (Citizen: {x['citizen_department']} vs ML: {x.get('ml_suggested_department') or 'N/A'})"
            for x in pending_items if x["id"] == rid
        ),
        key=f"{key_prefix}_rq_select",
    )
    selected_item = next(x for x in pending_items if x["id"] == selected_rq_id)
    st.info(f"Complaint text: {selected_item['complaint_text']}")

    active_depts = get_active_departments()
    dept_ids = [d["id"] for d in active_depts]
    dept_labels = {d["id"]: d["name"] for d in active_depts}

    note_val = st.text_input(
        "Resolution Note (optional)",
        key=f"{key_prefix}_rq_note_{selected_item['id']}",
        placeholder="Reason for keeping citizen choice or rerouting...",
    )
    prio_override = st.selectbox(
        "Optional Priority Correction (saved for continuous ML training)",
        options=["Keep Current", "High", "Medium", "Low"],
        key=f"{key_prefix}_rq_prio_{selected_item['id']}",
    )
    corr_prio = None if prio_override == "Keep Current" else prio_override

    c_b1, c_b2, c_b3 = st.columns([1, 1, 2])
    with c_b1:
        if st.button(
            f"Keep '{selected_item['citizen_department']}'",
            key=f"{key_prefix}_rq_keep_{selected_item['id']}",
            width="stretch",
        ):
            try:
                resolve_review_item(
                    user, selected_item["id"], "Keep Citizen", note=note_val, corrected_priority=corr_prio
                )
                st.session_state[flash_key] = f"Kept citizen department for #{selected_item['incident_id']}."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    with c_b2:
        ml_sugg = selected_item.get("ml_suggested_department") or ""
        if st.button(
            f"Accept ML ({ml_sugg or 'N/A'})",
            key=f"{key_prefix}_rq_accept_{selected_item['id']}",
            type="primary",
            disabled=not bool(ml_sugg),
            width="stretch",
        ):
            try:
                resolve_review_item(
                    user, selected_item["id"], "Accept ML", note=note_val, corrected_priority=corr_prio
                )
                st.session_state[flash_key] = f"Accepted ML department '{ml_sugg}' for #{selected_item['incident_id']}."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    with c_b3:
        m_c1, m_c2 = st.columns(2)
        with m_c1:
            if st.button(
                "Mark Valid / Release",
                key=f"{key_prefix}_rq_valid_{selected_item['id']}",
                width="stretch",
            ):
                try:
                    resolve_review_item(
                        user, selected_item["id"], "Marked Valid", note=note_val, corrected_priority=corr_prio
                    )
                    st.session_state[flash_key] = f"Marked #{selected_item['incident_id']} valid and released."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))
        with m_c2:
            if st.button(
                "Confirm Spam",
                key=f"{key_prefix}_rq_spam_{selected_item['id']}",
                width="stretch",
            ):
                try:
                    resolve_review_item(
                        user, selected_item["id"], "Confirmed Spam", note=note_val
                    )
                    st.session_state[flash_key] = f"Confirmed spam for #{selected_item['incident_id']}."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

        if dept_ids:
            custom_dept_id = st.selectbox(
                "Or Select Other Department",
                options=dept_ids,
                format_func=lambda did: dept_labels[did],
                key=f"{key_prefix}_rq_custom_dept_{selected_item['id']}",
            )
            if st.button(
                "Apply Custom Department",
                key=f"{key_prefix}_rq_custom_btn_{selected_item['id']}",
            ):
                try:
                    resolve_review_item(
                        user,
                        selected_item["id"],
                        "Custom Department",
                        target_department_id=custom_dept_id,
                        note=note_val,
                        corrected_priority=corr_prio,
                    )
                    st.session_state[flash_key] = (
                        f"Reassigned #{selected_item['incident_id']} to '{dept_labels[custom_dept_id]}'."
                    )
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))


def render_forecast_and_predictions_tab(user: dict, key_prefix: str) -> None:
    """
    Phase 2: Volume Forecasting (4 weeks + confidence band + staffing hint + backtest),
    Resolution-Time Prediction model summary, and Rolling-Window Anomaly Alerts.
    Respects role scope: Employees see own department only; Admins own jurisdiction.
    """
    from analytics.anomaly import detect_anomalies, get_anomaly_alerts
    from analytics.forecast import get_scoped_volume_forecast
    from analytics.resolution_predictor import _get_bundle
    from core.auth import get_user_jurisdictions
    import plotly.graph_objects as go

    st.markdown("### Forecast and Predictions")
    role = user.get("role")
    active_depts = get_active_departments()
    dept_names = [d["name"] for d in active_depts]

    if role == "employee":
        sel_dept = user.get("department") or (dept_names[0] if dept_names else "Water")
        sel_dist_id = user.get("district_id")
        st.caption(f"Employee Scope: Showing 4-week volume forecast strictly for department **{sel_dept}**.")
    else:
        col_f1, col_f2 = st.columns(2)
        with col_f1:
            dept_choices = ["All Departments", *dept_names]
            chosen_dept = st.selectbox(
                "Department Forecast Scope",
                options=dept_choices,
                key=f"{key_prefix}_fc_dept",
            )
            sel_dept = None if chosen_dept == "All Departments" else chosen_dept

        with col_f2:
            if role == "admin":
                jurs = get_user_jurisdictions(user["id"])
                adm_dists = {j["district_id"]: j["district_name"] for j in jurs if j.get("district_id")}
                if adm_dists:
                    sel_dist_id = st.selectbox(
                        "District Jurisdiction",
                        options=list(adm_dists.keys()),
                        format_func=lambda did: adm_dists[did],
                        key=f"{key_prefix}_fc_dist",
                    )
                else:
                    sel_dist_id = None
                    st.text_input("District Jurisdiction", value="No district scope", disabled=True, key=f"{key_prefix}_fc_dist_na")
            else:
                all_dists = get_districts(active_only=True)
                d_opts: list[int | None] = [None, *[d["id"] for d in all_dists]]
                d_lbls = {None: "All Districts (Statewide + Synthetic Calibrated)", **{d["id"]: d["name"] for d in all_dists}}
                sel_dist_id = st.selectbox(
                    "District Filter",
                    options=d_opts,
                    format_func=lambda did: d_lbls.get(did, str(did)),
                    key=f"{key_prefix}_fc_dist",
                )

    try:
        fc = get_scoped_volume_forecast(user, department_name=sel_dept, district_id=sel_dist_id, horizon=4)
    except (PermissionError, ValueError) as exc:
        st.error(str(exc))
        return

    st.info(f"Active Forecast Method: **{fc['chosen_method']}** — {fc['method_note']}")

    hist_rows = fc.get("history", [])[-24:]
    pred_rows = fc.get("forecast", [])
    if hist_rows or pred_rows:
        fig = go.Figure()
        if hist_rows:
            fig.add_trace(go.Scatter(
                x=[r["week_start"] for r in hist_rows],
                y=[r["volume"] for r in hist_rows],
                mode="lines+markers",
                name="Observed Weekly Volume",
            ))
        if pred_rows:
            px_dates = [r["week_start"] for r in pred_rows]
            py_hi = [r["upper_ci"] for r in pred_rows]
            py_lo = [r["lower_ci"] for r in pred_rows]
            fig.add_trace(go.Scatter(
                x=px_dates + px_dates[::-1],
                y=py_hi + py_lo[::-1],
                fill="toself",
                fillcolor="rgba(59, 130, 246, 0.18)",
                line=dict(color="rgba(255,255,255,0)"),
                hoverinfo="skip",
                showlegend=True,
                name="80% Confidence Band",
            ))
            fig.add_trace(go.Scatter(
                x=px_dates,
                y=[r["predicted_volume"] for r in pred_rows],
                mode="lines+markers",
                name=f"Forecast ({fc['chosen_method']})",
            ))
        fig.update_layout(title="4-Week Complaint Volume Forecast", height=360, xaxis_title="Week Start", yaxis_title="Complaints")
        st.plotly_chart(fig, width="stretch", theme="streamlit")

    if pred_rows:
        st.markdown("#### Next 4 Weeks & Staffing Hints")
        st.dataframe(
            pd.DataFrame([
                {
                    "Week Starting": r["week_start"],
                    "Predicted Volume": r["predicted_volume"],
                    "Low Estimate (80% CI)": r["lower_ci"],
                    "High Estimate (80% CI)": r["upper_ci"],
                    "Suggested Active Handlers (15/wk cap)": r["suggested_handlers"],
                }
                for r in pred_rows
            ]),
            width="stretch",
            hide_index=True,
        )

    bt = fc.get("backtest_metrics", {})
    bt_rows = [
        {"Method": m_name, "Rolling MAE": vals["mae"], "Rolling MAPE (%)": vals["mape"]}
        for m_name, vals in bt.items()
    ]
    st.markdown("#### Rolling-Origin Backtest Comparison")
    st.dataframe(pd.DataFrame(bt_rows), width="stretch", hide_index=True)

    st.markdown("---")
    st.markdown("### Resolution-Time Predictor Model")
    bundle = _get_bundle()
    if bundle and bundle.get("metadata"):
        meta = bundle["metadata"]
        bm = meta.get("baseline_metrics", {})
        mm = meta.get("model_metrics", {})
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Model MAE (hrs)", mm.get("mae_hours", "N/A"))
        c2.metric("Baseline MAE (hrs)", bm.get("mae_hours", "N/A"))
        c3.metric("Model RMSE (hrs)", mm.get("rmse_hours", "N/A"))
        c4.metric("Baseline RMSE (hrs)", bm.get("rmse_hours", "N/A"))
        st.caption(meta.get("note", "All resolution predictions displayed on tickets are clearly labeled as estimates."))
    else:
        st.caption("Resolution-time model artifact not trained yet; using department-priority baseline estimates safely.")

    if role in ("admin", "super_admin"):
        st.markdown("---")
        st.markdown("### Rolling-Window Anomaly & Spike Alerts")
        live_spikes = detect_anomalies(notify=True)
        stored_alerts = get_anomaly_alerts(user, unread_only=False, limit=20)
        if live_spikes:
            for sp in live_spikes:
                if role == "super_admin" or sp.get("district_id") == sel_dist_id:
                    st.warning(f"{sp['title']} — {sp['message']}")
        elif not stored_alerts:
            st.success("No abnormal volume spikes detected in the rolling window.")
        if stored_alerts:
            st.dataframe(
                pd.DataFrame([
                    {
                        "Alert": a["title"],
                        "Details": a["message"],
                        "Created (UTC)": a["created_at"],
                        "Read": "Yes" if a["is_read"] else "Unread",
                    }
                    for a in stored_alerts
                ]),
                width="stretch",
                hide_index=True,
            )

