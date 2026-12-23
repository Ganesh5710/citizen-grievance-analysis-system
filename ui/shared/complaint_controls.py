"""Staff edit, assignment, location override, merge, transfer, and soft-delete controls."""


import streamlit as st

from core.clusters import get_cluster_info, merge_complaints, unmerge_complaint
from core.complaints import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    accept_task,
    add_internal_note,
    assign_task,
    claim_complaint,
    delete_complaint,
    get_complaints,
    get_department_employees,
    get_internal_notes,
    get_suggested_employee,
    pause_complaint_sla,
    resume_complaint_sla,
    review_withdrawal_request,
    suggest_employees_ranked,
    CANNED_REMARKS,
    transfer_complaint,
    update_complaint,
    update_complaint_location,
)
from core.departments import get_active_departments
from core.locations import (
    get_areas,
    get_districts,
    get_states,
)
from core.permissions import can
from geo.digipin import encode_digipin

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


def _render_edit_and_delete_controls(user: dict, detail: dict, key_prefix: str) -> None:
    """Render claim, assign/reassign, status/field edit, and delete controls gated by can()."""
    flash_key = f"{key_prefix}_flash_msg"
    is_closed_or_resolved = detail.get("status") in ("Resolved", "Closed")

    # Claim button (legacy district-less employee queue) OR Accept Task (assigned employee)
    if can(user, "accept_task") and detail.get("assigned_to") == user.get("id") and detail.get("status") == "Assigned" and not detail.get("accepted_at"):
        if st.button(
            f"Accept Assigned Task #{detail['incident_id']}",
            key=f"{key_prefix}_accept_btn_{detail['id']}",
            type="primary",
        ):
            try:
                accept_task(user, detail["id"])
                st.session_state[flash_key] = f"Accepted task {detail['incident_id']} (In Progress)."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    if (
        can(user, "claim_complaint")
        and detail.get("assigned_to") is None
        and detail.get("district_allow_self_claim")
        and not is_closed_or_resolved
    ):
        if st.button(
            f"Claim Complaint #{detail['incident_id']}",
            key=f"{key_prefix}_claim_btn_{detail['id']}",
            type="primary",
        ):
            try:
                claim_complaint(user, detail["id"])
                st.session_state[flash_key] = f"Claimed complaint {detail['incident_id']}."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    # Hierarchical Assignment / Reassignment form (Admin within jurisdiction & Super Admin)
    if can(user, "assign_task"):
        st.markdown("---")
        st.markdown(f"### Assign Complaint #{detail['incident_id']}")
        dept_emps = get_department_employees(
            user,
            detail["department_id"],
            district_id=detail.get("district_id"),
            mandal_id=detail.get("mandal_id"),
        )
        suggested_emp = get_suggested_employee(user, detail["id"])
        ranked_emps = suggest_employees_ranked(user, detail["id"])
        if suggested_emp and detail.get("assigned_to") is None:
            st.info(
                f"Suggested Employee (matching department & jurisdiction, fewest open tasks): "
                f"**{suggested_emp['username']}** ({suggested_emp['full_name']}, "
                f"{suggested_emp['open_count']} open)"
            )
        elif ranked_emps and detail.get("assigned_to") is None and ranked_emps[0].get("cross_village"):
            top_x = ranked_emps[0]
            st.info(
                f"Cross-Village Suggestion (inside mandal, lowest load): **{top_x['username']}** "
                f"({top_x['villages']}, {top_x['active_load']} open)"
            )

        emp_options: list[int | None] = [None, *[e["id"] for e in dept_emps]]
        emp_labels: dict[int | None, str] = {None: "Unassigned / Awaiting Assignment"}
        for e in dept_emps:
            sugg_tag = " [Suggested]" if suggested_emp and e["id"] == suggested_emp["id"] else ""
            emp_labels[e["id"]] = f"{e['username']} ({e['full_name']}) - {e['open_count']} open{sugg_tag}"

        cur_emp_id = detail.get("assigned_to")
        if cur_emp_id is None and suggested_emp is not None:
            default_emp_id = suggested_emp["id"]
        else:
            default_emp_id = cur_emp_id
        if cur_emp_id not in emp_options and cur_emp_id is not None:
            emp_options.append(cur_emp_id)
            emp_labels[cur_emp_id] = f"{detail.get('assigned_username', 'Employee')} (Inactive / Other)"

        ver_assign = f"{detail['id']}_{detail['assigned_to']}_{detail['department_id']}_{detail['updated_at']}"
        with st.form(key=f"{key_prefix}_assign_form_{ver_assign}"):
            col_a1, col_a2 = st.columns(2)
            with col_a1:
                chosen_emp_id = st.selectbox(
                    "Assignee (matching department & jurisdiction)",
                    options=emp_options,
                    index=emp_options.index(default_emp_id) if default_emp_id in emp_options else 0,
                    format_func=lambda eid: emp_labels[eid],
                    key=f"{key_prefix}_assignee_{ver_assign}",
                )
                custom_due = st.text_input(
                    "Due At (UTC YYYY-MM-DD HH:MM:SS, optional)",
                    value=str(detail.get("due_at") or ""),
                    key=f"{key_prefix}_assign_due_{ver_assign}",
                )
            with col_a2:
                assign_instr = st.text_input(
                    "Task Instructions for Employee (optional)",
                    value=str(detail.get("assignment_instructions") or ""),
                    key=f"{key_prefix}_assign_instr_{ver_assign}",
                    placeholder="Steps or field inspection notes...",
                )
                assign_remark = st.text_input(
                    "Assignment / Reassignment Reason",
                    key=f"{key_prefix}_assign_note_{ver_assign}",
                    placeholder="Reason for assignment or reassignment...",
                )
            if st.form_submit_button("Assign / Reassign Task", type="primary"):
                try:
                    assign_task(
                        user,
                        detail["id"],
                        chosen_emp_id,
                        due_at=custom_due.strip() or None,
                        instructions=assign_instr.strip(),
                        reason=assign_remark.strip(),
                    )
                    st.session_state[flash_key] = f"Assignment updated for {detail['incident_id']}."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

    # Status / Remark / After-Photo / Field Edit form
    if can(user, "update_task_status"):
        st.markdown("---")
        st.markdown(f"### Update Complaint #{detail['incident_id']}")

        if user.get("role") == "employee" and detail.get("assigned_to") != user.get("id"):
            st.info(
                "This complaint is not assigned to you. Ask your District Admin to assign it to you."
            )
        else:
            can_edit_fields = can(user, "edit_complaint_fields")
            is_admin_actor = user.get("role") in ("admin", "super_admin")
            version_suffix = f"{detail['id']}_{detail['updated_at']}"

            current_status = detail.get("status", "Pending")
            status_idx = STATUS_OPTIONS.index(current_status) if current_status in STATUS_OPTIONS else 0

            if can_edit_fields:
                active_depts = get_active_departments()
                dept_options: list[dict] = list(active_depts)
                if not any(d["id"] == detail["department_id"] for d in dept_options):
                    dept_options.append({
                        "id":   detail["department_id"],
                        "name": f"{detail['department']} (Inactive)",
                    })
                dept_labels = {d["id"]: d["name"] for d in dept_options}
                dept_ids = [d["id"] for d in dept_options]
                dept_idx = dept_ids.index(detail["department_id"]) if detail["department_id"] in dept_ids else 0

                current_prio = detail.get("priority", "Medium")
                prio_idx = PRIORITY_OPTIONS.index(current_prio) if current_prio in PRIORITY_OPTIONS else 1

            with st.form(key=f"{key_prefix}_edit_form_{version_suffix}"):
                new_status = st.selectbox(
                    "Status",
                    options=STATUS_OPTIONS,
                    index=status_idx,
                    key=f"{key_prefix}_status_{version_suffix}",
                )

                selected_dept_id = None
                selected_priority = None
                if can_edit_fields:
                    col_dept, col_prio = st.columns(2)
                    with col_dept:
                        selected_dept_id = st.selectbox(
                            "Department (returns district task to Awaiting Assignment on change)",
                            options=dept_ids,
                            index=dept_idx,
                            format_func=lambda did: dept_labels[did],
                            key=f"{key_prefix}_dept_{version_suffix}",
                        )
                    with col_prio:
                        selected_priority = st.selectbox(
                            "Priority (recalculates SLA due date)",
                            options=PRIORITY_OPTIONS,
                            index=prio_idx,
                            key=f"{key_prefix}_prio_{version_suffix}",
                        )

                override_reason = ""
                if is_admin_actor:
                    override_reason = st.text_input(
                        "Mandatory Override Reason (required if overriding status)",
                        key=f"{key_prefix}_override_reason_{version_suffix}",
                        placeholder="Required reason for admin status override...",
                    )

                remark_tpl = st.selectbox(
                    "Quick Remark Template (optional)",
                    options=["Custom remark", *CANNED_REMARKS],
                    key=f"{key_prefix}_tpl_{version_suffix}",
                )
                remark = st.text_area(
                    "Remark (closing remark of at least 10 chars required when resolving)",
                    value="" if remark_tpl == "Custom remark" else remark_tpl,
                    placeholder="Add progress notes or closing resolution details...",
                    key=f"{key_prefix}_remark_{version_suffix}",
                )

                after_uploads = None
                if user.get("role") == "employee":
                    after_uploads = st.file_uploader(
                        "Attach 'After' Repair Photos (optional, JPG/PNG/WebP)",
                        type=["jpg", "jpeg", "png", "webp"],
                        accept_multiple_files=True,
                        key=f"{key_prefix}_after_photos_{version_suffix}",
                    )

                save_btn = st.form_submit_button("Save Update", type="primary")

            if save_btn:
                try:
                    update_complaint(
                        user,
                        detail["id"],
                        new_status=new_status,
                        remark=remark.strip(),
                        department_id=selected_dept_id if can_edit_fields else None,
                        priority=selected_priority if can_edit_fields else None,
                        override_reason=override_reason.strip(),
                        after_files=after_uploads or None,
                    )
                    st.session_state[flash_key] = f"Complaint {detail['incident_id']} updated."
                    st.rerun()
                except PermissionError as exc:
                    st.error(f"Permission denied: {exc}")
                except ValueError as exc:
                    st.error(f"Validation error: {exc}")
                except Exception as exc:
                    st.error(f"Unexpected error: {exc}")

            if can(user, "pause_sla") and detail.get("status") not in ("Resolved", "Closed", "Withdrawn"):
                with st.expander(
                    "SLA Timer Control (Pause / Resume)"
                    + (" — CURRENTLY PAUSED" if detail.get("status") == "Paused" else "")
                ):
                    if detail.get("status") == "Paused":
                        st.info(
                            f"SLA paused since {detail.get('sla_paused_at')} UTC "
                            f"(prior paused time: {round((detail.get('total_paused_seconds') or 0) / 3600.0, 2)}h)."
                        )
                        res_note = st.text_input(
                            "Resume Note (optional)",
                            value="Resumed after field dependency cleared",
                            key=f"{key_prefix}_sla_res_note_{version_suffix}",
                        )
                        if st.button("Resume SLA Timer", key=f"{key_prefix}_sla_resume_btn_{version_suffix}"):
                            try:
                                resume_complaint_sla(user, detail["id"], res_note.strip())
                                st.session_state[flash_key] = f"Resumed SLA timer for {detail['incident_id']}."
                                st.rerun()
                            except (PermissionError, ValueError) as exc:
                                st.error(str(exc))
                    else:
                        pause_rsn = st.text_input(
                            "Mandatory Pause Reason (min 5 chars)",
                            key=f"{key_prefix}_sla_pause_rsn_{version_suffix}",
                            placeholder="e.g. Awaiting municipal electrical shutoff permit",
                        )
                        if st.button("Pause SLA Timer", key=f"{key_prefix}_sla_pause_btn_{version_suffix}"):
                            try:
                                pause_complaint_sla(user, detail["id"], pause_rsn.strip())
                                st.session_state[flash_key] = f"Paused SLA timer for {detail['incident_id']}."
                                st.rerun()
                            except (PermissionError, ValueError) as exc:
                                st.error(str(exc))

    # Incident Cluster Merge / Unmerge (Admin in jurisdiction & Super Admin)
    if can(user, "merge_complaints"):
        st.markdown("---")
        with st.expander(f"Incident Cluster & Duplicate Merge (#{detail['incident_id']})"):
            cinfo = get_cluster_info(detail["id"])
            st.caption(
                f"Cluster report count: {cinfo['report_count']} "
                f"(Linked members: {len(cinfo['members'])}, Citizen supports: {cinfo['support_count']})"
            )
            if len(cinfo["members"]) > 1:
                st.write(
                    "Linked members: " + ", ".join(f"#{m['incident_id']} ({m['status']})" for m in cinfo["members"])
                )
            same_scope = [
                c for c in get_complaints(user)
                if c["id"] != detail["id"]
                and c["department_id"] == detail["department_id"]
                and c.get("status") not in ("Resolved", "Closed")
            ]
            version_cl = f"{detail['id']}_{detail['updated_at']}_{detail.get('incident_group_id')}"
            if same_scope:
                cand_opts = [c["id"] for c in same_scope]
                cand_lbls = {
                    c["id"]: f"#{c['incident_id']} ({c['status']}, {c['district_name'] or '-'}) - {c['text'][:60]}"
                    for c in same_scope
                }
                dup_cid = st.selectbox(
                    "Select Duplicate Complaint to Merge INTO This Primary Complaint",
                    options=cand_opts,
                    format_func=lambda cid: cand_lbls[cid],
                    key=f"{key_prefix}_merge_sel_{version_cl}",
                )
                merge_reason = st.text_input(
                    "Merge Reason (required, min 5 chars)",
                    key=f"{key_prefix}_merge_reason_{version_cl}",
                    placeholder="e.g. Same broken water valve within 100m",
                )
                if st.button("Merge Duplicate Into This Primary", key=f"{key_prefix}_merge_btn_{version_cl}"):
                    try:
                        res_m = merge_complaints(user, detail["id"], dup_cid, merge_reason.strip())
                        st.session_state[flash_key] = (
                            f"Merged into cluster #G{res_m['group_id']} (Total reports: {res_m['report_count']})."
                        )
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))
            else:
                st.caption("No other open same-department complaints available in scope to merge.")

            if detail.get("incident_group_id") is not None:
                unm_reason = st.text_input(
                    "Unmerge Reason (required, min 5 chars)",
                    key=f"{key_prefix}_unmerge_reason_{version_cl}",
                    placeholder="e.g. Distinct feeder line issue",
                )
                if st.button("Unmerge This Complaint from Cluster", key=f"{key_prefix}_unmerge_btn_{version_cl}"):
                    try:
                        unmerge_complaint(user, detail["id"], unm_reason.strip())
                        st.session_state[flash_key] = f"Unmerged #{detail['incident_id']} from cluster."
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

    # Transfer Department & Withdrawal Request Review (Admin / Super Admin)
    if can(user, "transfer_complaint"):
        if detail.get("withdrawal_requested"):
            st.markdown("---")
            with st.expander(f"Withdrawal Request Pending — #{detail['incident_id']}", expanded=True):
                st.write(f"**Citizen Reason:** {detail.get('withdrawal_request_reason') or 'Not specified'}")
                w_rev_note = st.text_input(
                    "Decision note (optional)",
                    key=f"{key_prefix}_w_rev_note_{detail['id']}_{detail['updated_at']}",
                )
                wc1, wc2 = st.columns(2)
                if wc1.button("Approve Withdrawal", key=f"{key_prefix}_w_app_{detail['id']}_{detail['updated_at']}"):
                    try:
                        review_withdrawal_request(user, detail["id"], True, w_rev_note.strip())
                        st.session_state[flash_key] = f"Complaint #{detail['incident_id']} marked Withdrawn."
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))
                if wc2.button("Reject Withdrawal", key=f"{key_prefix}_w_rej_{detail['id']}_{detail['updated_at']}"):
                    try:
                        review_withdrawal_request(user, detail["id"], False, w_rev_note.strip())
                        st.session_state[flash_key] = "Withdrawal request rejected."
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

        if detail["status"] not in ("Resolved", "Closed", "Withdrawn"):
            st.markdown("---")
            with st.expander(f"Transfer Department — #{detail['incident_id']}"):
                other_depts = [d for d in get_active_departments() if int(d["id"]) != int(detail["department_id"])]
                if other_depts:
                    t_dept_names = [d["name"] for d in other_depts]
                    t_dept_choice = st.selectbox(
                        "Target Department",
                        options=t_dept_names,
                        key=f"{key_prefix}_t_dept_{detail['id']}_{detail['updated_at']}",
                    )
                    t_reason = st.text_input(
                        "Transfer Reason (mandatory, min 5 chars)",
                        key=f"{key_prefix}_t_reason_{detail['id']}_{detail['updated_at']}",
                        placeholder="e.g. Issue pertains to municipal drainage rather than water supply",
                    )
                    if st.button("Transfer Complaint", key=f"{key_prefix}_t_btn_{detail['id']}_{detail['updated_at']}"):
                        target_obj = next(d for d in other_depts if d["name"] == t_dept_choice)
                        try:
                            transfer_complaint(user, detail["id"], target_obj["id"], t_reason.strip())
                            st.session_state[flash_key] = (
                                f"Transferred #{detail['incident_id']} to {target_obj['name']} and notified citizen."
                            )
                            st.rerun()
                        except (PermissionError, ValueError) as exc:
                            st.error(str(exc))
                else:
                    st.caption("No other active departments available for transfer.")

    # Internal Staff Notes (Never exposed to citizens)
    if can(user, "add_internal_note"):
        st.markdown("---")
        with st.expander(f"Internal Staff Notes (Hidden from Citizens) — #{detail['incident_id']}"):
            notes = get_internal_notes(user, detail["id"])
            if notes:
                for n in notes:
                    st.markdown(
                        f"**{n['author_username']}** (`{n['author_role']}` · {n['created_at']}): {n['note']}"
                    )
            else:
                st.caption("No internal staff notes recorded yet.")
            new_note = st.text_area(
                "Add Internal Note (staff only)",
                key=f"{key_prefix}_internal_note_{detail['id']}_{len(notes)}_{detail['updated_at']}",
                height=70,
            )
            if st.button("Save Internal Note", key=f"{key_prefix}_internal_note_btn_{detail['id']}_{detail['updated_at']}"):
                try:
                    add_internal_note(user, detail["id"], new_note.strip())
                    st.session_state[flash_key] = "Internal staff note saved."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

    # Correct Wrongly Chosen District / Area (Admin & Super Admin)
    if can(user, "edit_complaint_fields") and detail["status"] not in ("Resolved", "Closed", "Withdrawn"):
        st.markdown("---")
        with st.expander(f"Correct Address / Jurisdiction — #{detail['incident_id']}"):
            st.caption(
                "Correcting the district automatically re-routes the complaint to the new district Admin and resets assignment."
            )
            fix_ver = f"{detail['id']}_{detail['updated_at']}"
            all_st_rows = get_states(active_only=True)
            if all_st_rows:
                st_opts = [s["id"] for s in all_st_rows]
                st_lbls = {s["id"]: s["name"] for s in all_st_rows}
                cur_sid = detail.get("state_id") if detail.get("state_id") in st_opts else st_opts[0]
                fix_sid = st.selectbox(
                    "Corrected State",
                    options=st_opts,
                    index=st_opts.index(cur_sid),
                    format_func=lambda x: st_lbls[x],
                    key=f"{key_prefix}_fix_st_{fix_ver}",
                )
            else:
                fix_sid = detail.get("state_id")
            fix_dists = get_districts(fix_sid, active_only=True)
            fix_did = None
            if fix_dists:
                fd_opts = [d["id"] for d in fix_dists]
                fd_lbls = {d["id"]: d["name"] for d in fix_dists}
                cur_did = detail.get("district_id") if detail.get("district_id") in fd_opts else fd_opts[0]
                fix_did = st.selectbox(
                    "Corrected District",
                    options=fd_opts,
                    index=fd_opts.index(cur_did),
                    format_func=lambda x: fd_lbls[x],
                    key=f"{key_prefix}_fix_dist_{fix_ver}_{fix_sid}",
                )
            fix_areas = get_areas(fix_did, active_only=True) if fix_did is not None else []
            fix_aid = None
            if fix_areas:
                fa_opts = [None, *[a["id"] for a in fix_areas]]
                fa_lbls = {
                    None: "-- Keep District Only --",
                    **{a["id"]: (f"{a['name']} ({a['pincode']})" if a.get("pincode") else a["name"]) for a in fix_areas},
                }
                cur_aid = detail.get("area_id") if detail.get("area_id") in fa_opts else None
                fix_aid = st.selectbox(
                    "Corrected Area / Locality",
                    options=fa_opts,
                    index=fa_opts.index(cur_aid),
                    format_func=lambda x: fa_lbls[x],
                    key=f"{key_prefix}_fix_area_{fix_ver}_{fix_did}",
                )
            fix_reason = st.text_input(
                "Reason for location correction (required, min 5 chars)",
                key=f"{key_prefix}_fix_loc_reason_{fix_ver}",
                placeholder="e.g. Citizen selected neighboring district by mistake",
            )
            if st.button("Apply Location Correction", key=f"{key_prefix}_fix_loc_btn_{fix_ver}"):
                try:
                    update_complaint_location(
                        user,
                        detail["id"],
                        reason=fix_reason.strip(),
                        state_id=fix_sid,
                        district_id=fix_did,
                        area_id=fix_aid,
                    )
                    st.session_state[flash_key] = f"Location updated for #{detail['incident_id']}."
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

    # Staff-only coordinate -> DIGIPIN utility (never shown to citizens)
    if user.get("role") in ("employee", "admin", "super_admin"):
        with st.expander("Convert Coordinates to DIGIPIN (Staff Tool)"):
            sc1, sc2 = st.columns(2)
            conv_lat = sc1.number_input(
                "Latitude",
                value=float(detail.get("latitude") or 16.3067),
                format="%.6f",
                key=f"{key_prefix}_dp_lat_{detail['id']}",
            )
            conv_lon = sc2.number_input(
                "Longitude",
                value=float(detail.get("longitude") or 80.4365),
                format="%.6f",
                key=f"{key_prefix}_dp_lon_{detail['id']}",
            )
            if st.button("Convert to DIGIPIN", key=f"{key_prefix}_dp_conv_btn_{detail['id']}"):
                try:
                    st.success(f"DIGIPIN: `{encode_digipin(conv_lat, conv_lon, hyphenated=True)}`")
                except ValueError as exc:
                    st.error(str(exc))

    # Soft delete (Super Admin only)
    if can(user, "delete_complaint"):
        st.markdown("---")
        with st.expander(f"Delete Complaint #{detail['incident_id']}"):
            st.warning(
                "Deleting removes this complaint from active dashboards while preserving its audit log."
            )
            version_suffix = f"{detail['id']}_{detail['updated_at']}"
            reason = st.text_input(
                "Reason for deletion (optional)",
                key=f"{key_prefix}_del_reason_{version_suffix}",
                placeholder="e.g. Duplicate submission",
            )
            confirmed = st.checkbox(
                f"Confirm deletion of {detail['incident_id']}",
                key=f"{key_prefix}_del_confirm_{version_suffix}",
            )
            if st.button("Delete Complaint", key=f"{key_prefix}_del_btn_{version_suffix}"):
                if not confirmed:
                    st.error("Please tick the confirmation checkbox before deleting.")
                else:
                    try:
                        delete_complaint(user, detail["id"], reason.strip())
                        st.session_state[flash_key] = f"Complaint {detail['incident_id']} deleted."
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

