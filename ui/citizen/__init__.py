"""Citizen portal package."""

from datetime import datetime, timezone
import html

import streamlit as st

from analytics.resolution_predictor import predict_resolution_hours
from core.chatbot import answer_citizen_query
from core.clusters import find_similar_open_complaints, support_complaint
from core.complaints import (
    get_complaint_detail,
    get_complaint_feedback,
    get_complaints,
    get_appeal_for_complaint,
    submit_complaint,
    submit_complaint_appeal,
    submit_feedback,
    withdraw_complaint,
)
from core.privacy import anonymize_own_account, export_own_data, get_privacy_notice_markdown
from core.public_status import build_ticket_tracking_url, generate_ticket_qr_png
from core.departments import get_active_departments
from core.images import MAX_IMAGES_PER_COMPLAINT, add_images
from core.locations import (
    build_formatted_address,
    get_areas,
    get_countries,
    get_default_country,
    get_default_state,
    get_districts,
    get_mandals,
    get_states,
    get_towns_villages,
    lookup_pincode,
)
from core.moderation import generate_captcha_challenge, is_captcha_enabled, verify_captcha_answer
from core.sla import AUTO_CLOSE_DAYS, parse_utc
from geo.digipin import check_digipin_against_location
from ml.classifier import predict_complaint
from ui.shared import (
    build_complaints_df,
    render_attachments,
    render_complaint_card,
    render_history,
    render_html,
)


from .submission_form import _render_complaint_form, _render_department_selection

def _render_citizen_feedback_section(user: dict, detail: dict) -> None:
    """Display feedback history and, for Resolved complaints within 7 days, Confirm/Reopen form."""
    feedback_list = get_complaint_feedback(user, detail["id"])
    if feedback_list:
        st.markdown("#### Resolution Feedback History")
        for fb in feedback_list:
            outcome = "Confirmed Resolved" if fb["accepted"] else "Marked Not Resolved (Reopened)"
            comment_esc = html.escape(fb["comment"] or "No comment").replace("\n", "<br/>")
            render_html(
                f"""
                <div class="cgs-card">
                    <b>{html.escape(outcome)}</b> &nbsp;|&nbsp; Rating: {fb['rating']}/5
                    <br/><small class="cgs-muted">Submitted on {html.escape(fb['created_at'])} UTC</small>
                    <p style="margin-top:6px;margin-bottom:0;">{comment_esc}</p>
                </div>
                """
            )

    if detail.get("status") != "Resolved":
        return

    current_cycle = int(detail.get("reopen_count", 0))
    already_responded = any(fb["resolution_cycle"] == current_cycle for fb in feedback_list)
    if already_responded:
        return

    resolved_dt = parse_utc(detail.get("resolved_at"))
    if resolved_dt is not None:
        age_secs = (datetime.now(timezone.utc) - resolved_dt).total_seconds()
        if age_secs > AUTO_CLOSE_DAYS * 86400:
            st.info("The 7-day feedback window for this resolution has expired.")
            return

    st.markdown("#### Resolution Confirmation")
    st.info(
        "This complaint has been marked Resolved. Confirm resolution to close it, "
        "or report it as not resolved within 7 days to reopen it."
    )

    ver = f"{detail['id']}_{current_cycle}"
    rating = st.slider(
        "Satisfaction Rating (1 = Poor, 5 = Excellent)",
        min_value=1,
        max_value=5,
        value=5,
        key=f"citizen_fb_rating_{ver}",
    )
    fb_comment = st.text_area(
        "Comment (optional when confirming; required when reopening)",
        placeholder="Share your feedback or explain why the issue persists...",
        key=f"citizen_fb_comment_{ver}",
    )

    col_ok, col_reopen = st.columns(2)
    with col_ok:
        if st.button("Confirm resolved", key=f"citizen_fb_confirm_{ver}", type="primary", width="stretch"):
            try:
                submit_feedback(user, detail["id"], accepted=True, rating=int(rating), comment=fb_comment.strip())
                st.session_state["citizen_my_flash"] = (
                    f"Complaint {detail['incident_id']} confirmed resolved and closed."
                )
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    with col_reopen:
        if st.button("Not resolved", key=f"citizen_fb_reopen_{ver}", width="stretch"):
            try:
                submit_feedback(user, detail["id"], accepted=False, rating=int(rating), comment=fb_comment.strip())
                st.session_state["citizen_my_flash"] = (
                    f"Complaint {detail['incident_id']} reopened and returned for follow-up."
                )
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))


def _render_live_citizen_summary(user: dict) -> None:
    """Auto-refreshing citizen KPI summary; complaint selector and forms remain outside."""
    try:
        fresh = get_complaints(user)
    except Exception:
        return
    total = len(fresh)
    pending = sum(1 for c in fresh if c.get("status") in ("Awaiting Assignment", "Submitted", "Pending", "In Progress"))
    resolved = sum(1 for c in fresh if c.get("status") in ("Resolved", "Closed"))
    col1, col2, col3 = st.columns(3)
    col1.metric("Total Submitted", total)
    col2.metric("Active / Open", pending)
    col3.metric("Resolved / Closed", resolved)
    st.caption("Status counts refresh automatically every 30 seconds.")


def _render_citizen_assistant_tab(user: dict) -> None:
    """Grounded Citizen Assistant Chatbot strictly scoped to the logged-in citizen's tickets."""
    st.markdown("### Citizen Grievance Assistant")
    st.caption(
        "Ask about your own Ticket IDs, live statuses, SLA deadlines, priority rules, "
        "or how to appeal/reopen a complaint. Only your own complaints are ever accessed."
    )
    hist_key = f"citizen_chat_history_{user.get('id')}"
    history = st.session_state.setdefault(hist_key, [])

    qcols = st.columns(3)
    quick_prompts = [
        ("My Complaint Status", "What is the status of my complaints?"),
        ("SLA & Escalation Info", "When are my open complaints due and how does escalation work?"),
        ("Appeal / Reopen Guide", "How do I appeal or reopen a complaint?"),
    ]
    for idx, (btn_label, prompt_text) in enumerate(quick_prompts):
        if qcols[idx].button(btn_label, key=f"citizen_chat_quick_{idx}"):
            res = answer_citizen_query(user, prompt_text)
            history.append({"role": "user", "text": prompt_text})
            history.append({"role": "assistant", "text": res["reply"]})

    with st.form("citizen_assistant_form", clear_on_submit=True):
        u_msg = st.text_input(
            "Ask a question",
            placeholder="e.g. What is the status of CIV-A1B2C3D4? or How do I appeal?",
            key="citizen_chat_input",
        )
        send_btn = st.form_submit_button("Ask Assistant", type="primary")
    if send_btn and u_msg.strip():
        res = answer_citizen_query(user, u_msg.strip())
        history.append({"role": "user", "text": u_msg.strip()})
        history.append({"role": "assistant", "text": res["reply"]})

    if history:
        if st.button("Clear Chat History", key="citizen_chat_clear"):
            st.session_state[hist_key] = []
            st.rerun()
        for msg in history[-12:]:
            with st.chat_message(msg["role"]):
                if msg["role"] == "user":
                    st.write(html.escape(msg["text"]))
                else:
                    st.markdown(msg["text"])


def render_citizen_page(user: dict) -> None:
    display_name = html.escape(str(user.get("full_name", user.get("username", "Citizen"))))
    render_html(
        f"""
        <h2 style="margin:0 0 4px;">Welcome, <span class="cgs-accent">{display_name}</span></h2>
        <p class="cgs-muted" style="margin:0 0 20px;">Citizen Portal - Submit and track your grievances</p>
        """
    )

    tab_submit, tab_my, tab_chat, tab_privacy = st.tabs(
        ["Submit Complaint", "My Complaints", "Citizen Assistant", "Privacy & Data Export"]
    )

    with tab_submit:
        if "citizen_last_ticket" in st.session_state:
            ticket = st.session_state.pop("citizen_last_ticket")
            est_part = (
                f" | Estimated Resolution (estimate only): {ticket['est_label']}"
                if ticket.get("est_label")
                else ""
            )
            st.success(
                f"Complaint submitted. Ticket ID: {ticket['incident_id']} | "
                f"Department: {ticket['department']} | "
                f"Detected Priority: {ticket['priority']}{est_part}."
                f"{ticket.get('ml_hint', '')}"
            )
            track_url = build_ticket_tracking_url(ticket["incident_id"])
            qr_col1, qr_col2 = st.columns([1, 4], vertical_alignment="center")
            with qr_col1:
                st.image(generate_ticket_qr_png(ticket["incident_id"]), width=130, caption="Scan to Track")
            with qr_col2:
                st.markdown(f"**Public Status Tracking Link:** `{track_url}`")
                st.download_button(
                    "Download Ticket QR (PNG)",
                    data=generate_ticket_qr_png(ticket["incident_id"]),
                    file_name=f"qr_{ticket['incident_id']}.png",
                    mime="image/png",
                    key=f"citizen_dl_qr_{ticket['incident_id']}",
                )

        active_depts = get_active_departments()
        selected_dept_id = st.session_state.get("citizen_selected_dept_id")
        selected_dept = next((d for d in active_depts if d["id"] == selected_dept_id), None)

        if selected_dept is None:
            if selected_dept_id is not None:
                st.session_state.pop("citizen_selected_dept_id", None)
            _render_department_selection(active_depts)
        else:
            _render_complaint_form(user, selected_dept)

    with tab_chat:
        _render_citizen_assistant_tab(user)

    with tab_privacy:
        st.markdown("### My Privacy & DPDP Act 2023 Tools")
        st.markdown(get_privacy_notice_markdown())
        st.markdown("---")
        st.markdown("#### Export My Personal Data")
        col_ex1, col_ex2 = st.columns(2)
        with col_ex1:
            json_pkg = export_own_data(user, "json")
            st.download_button(
                "Download My Data (JSON)",
                data=json_pkg["content"],
                file_name=json_pkg["filename"],
                mime="application/json",
                key=f"cit_export_json_{user['id']}",
            )
        with col_ex2:
            csv_pkg = export_own_data(user, "csv")
            st.download_button(
                "Download My Data (CSV)",
                data=csv_pkg["content"],
                file_name=csv_pkg["filename"],
                mime="text/csv",
                key=f"cit_export_csv_{user['id']}",
            )

        st.markdown("---")
        with st.expander("Delete / Anonymize My Account"):
            st.warning(
                "This permanently anonymizes your username, full name, phone, and email while retaining "
                "de-identified civic complaint statistics and audit records as required for governance."
            )
            del_reason = st.text_input("Reason (optional)", key=f"cit_anon_reason_{user['id']}")
            del_confirm = st.checkbox("I understand this action is permanent", key=f"cit_anon_confirm_{user['id']}")
            if st.button("Anonymize & Delete My Account", key=f"cit_anon_btn_{user['id']}"):
                if not del_confirm:
                    st.error("Confirm the checkbox before proceeding.")
                else:
                    try:
                        anonymize_own_account(user, del_reason.strip())
                        st.session_state.clear()
                        st.success("Your account has been anonymized and deactivated.")
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

    with tab_my:
        if "citizen_my_flash" in st.session_state:
            st.success(st.session_state.pop("citizen_my_flash"))

        st.markdown("### My Submitted Complaints")
        try:
            complaints = get_complaints(user)
        except PermissionError as exc:
            st.error(f"Permission denied: {exc}")
            return
        except Exception as exc:
            st.error(f"Could not load complaints: {exc}")
            return

        if not complaints:
            st.info("You have not submitted any complaints yet. Use the Submit Complaint tab to get started.")
            return

        _render_live_citizen_summary(user)

        st.markdown("---")
        st.dataframe(build_complaints_df(complaints), width="stretch", hide_index=True)

        st.markdown("---")
        st.markdown("### Complaint Detail and History")

        incident_ids = [c.get("incident_id") for c in complaints if c.get("incident_id")]
        select_key = "citizen_detail_select"
        if select_key in st.session_state and st.session_state[select_key] not in incident_ids:
            st.session_state[select_key] = incident_ids[0]

        selected_id = st.selectbox(
            "Select an Incident ID to view status, photos, and remarks",
            options=incident_ids,
            key=select_key,
        )

        if selected_id:
            matched = next((c for c in complaints if c.get("incident_id") == selected_id), None)
            if matched:
                try:
                    detail = get_complaint_detail(user, matched["id"])
                except PermissionError as exc:
                    st.error(f"Permission denied: {exc}")
                    return
                except Exception as exc:
                    st.error(f"Could not load complaint detail: {exc}")
                    return

                render_complaint_card(detail)
                with st.expander(f"QR Code & Public Tracking Link — #{detail['incident_id']}"):
                    q_url = build_ticket_tracking_url(detail["incident_id"])
                    qc1, qc2 = st.columns([1, 4], vertical_alignment="center")
                    with qc1:
                        st.image(generate_ticket_qr_png(detail["incident_id"]), width=120)
                    with qc2:
                        st.markdown(f"**Tracking URL:** `{q_url}`")
                        st.download_button(
                            "Download Ticket QR (PNG)",
                            data=generate_ticket_qr_png(detail["incident_id"]),
                            file_name=f"qr_{detail['incident_id']}.png",
                            mime="image/png",
                            key=f"citizen_my_qr_{detail['id']}",
                        )
                render_attachments(user, detail["id"], "citizen_my")

                remaining = MAX_IMAGES_PER_COMPLAINT - int(detail.get("photo_count", 0))
                if detail.get("status") not in ("Resolved", "Closed") and remaining > 0:
                    more_gen = st.session_state.get("citizen_more_upload_gen", 0)
                    with st.expander(f"Add more photos ({remaining} remaining)"):
                        more_files = st.file_uploader(
                            "Select additional photos (JPG/PNG/WebP, max 5 MB each)",
                            type=["jpg", "jpeg", "png", "webp"],
                            accept_multiple_files=True,
                            key=f"citizen_more_photos_{detail['id']}_{more_gen}",
                        )
                        st.caption("Privacy notice: EXIF and GPS location data are removed automatically.")
                        if st.button("Upload Photos", key=f"citizen_more_btn_{detail['id']}_{more_gen}"):
                            if not more_files:
                                st.error("Select at least one photo to upload.")
                            else:
                                try:
                                    add_images(user, detail["id"], more_files)
                                    st.session_state["citizen_more_upload_gen"] = more_gen + 1
                                    st.session_state["citizen_my_flash"] = "Photos attached successfully."
                                    st.rerun()
                                except (PermissionError, ValueError) as exc:
                                    st.error(str(exc))

                if detail.get("status") not in ("Resolved", "Closed", "Withdrawn"):
                    if detail.get("withdrawal_requested"):
                        st.warning(
                            f"Withdrawal requested: {detail.get('withdrawal_request_reason', '')} (Pending Admin review)."
                        )
                    else:
                        w_label = (
                            "Withdraw Complaint"
                            if detail.get("status") in ("Submitted", "Awaiting Assignment", "Pending") and detail.get("assigned_to") is None
                            else "Request Complaint Withdrawal (Requires Admin Approval)"
                        )
                        with st.expander(w_label):
                            w_reason = st.text_input(
                                "Reason for withdrawal (required, min 5 chars)",
                                key=f"citizen_withdraw_reason_{detail['id']}",
                            )
                            if st.button(w_label, key=f"citizen_withdraw_btn_{detail['id']}"):
                                try:
                                    res_w = withdraw_complaint(user, detail["id"], w_reason.strip())
                                    st.session_state["citizen_my_flash"] = (
                                        "Complaint withdrawn."
                                        if res_w.get("withdrawal_action") == "withdrawn"
                                        else "Withdrawal request submitted to Admin."
                                    )
                                    st.rerun()
                                except (PermissionError, ValueError) as exc:
                                    st.error(str(exc))

                _render_citizen_feedback_section(user, detail)
                if detail.get("status") == "Closed":
                    existing_ap = get_appeal_for_complaint(user, detail["id"])
                    if existing_ap is not None:
                        st.info(
                            f"Appeal Status: **{existing_ap['status']}**"
                            + (f" — Decision: {existing_ap['decision_note']}" if existing_ap.get("decision_note") else "")
                        )
                    else:
                        with st.expander("Appeal Closed Decision (One-Time Appeal to District Super Admin)"):
                            ap_reason = st.text_area(
                                "Appeal Reason (min 10 chars)",
                                key=f"citizen_appeal_reason_{detail['id']}",
                                placeholder="Explain why this Closed complaint requires review...",
                            )
                            if st.button("Submit Appeal", key=f"citizen_appeal_btn_{detail['id']}"):
                                try:
                                    submit_complaint_appeal(user, detail["id"], ap_reason.strip())
                                    st.session_state["citizen_my_flash"] = (
                                        f"Appeal submitted for #{detail['incident_id']}."
                                    )
                                    st.rerun()
                                except (PermissionError, ValueError) as exc:
                                    st.error(str(exc))
                st.markdown("#### Status History and Remarks")
                render_history(detail["id"], user)

