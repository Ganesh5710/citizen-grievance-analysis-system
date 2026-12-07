"""User management, subordinate onboarding, departments, and SLA policy controls."""


import pandas as pd
import streamlit as st

from core.auth import (
    get_all_users,
    invite_staff_member,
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
    get_districts,
    get_jurisdiction_units,
    get_mandals,
    get_towns_villages,
)
from core.permissions import ALLOWED_CHILD_ROLE
from core.moderation import lift_spam_block
from core.sla import VALID_PRIORITIES, get_sla_policies, update_sla_policy

ALL_ROLES = ["user", "employee", "admin", "super_admin", "state_head"]


def render_invite_subordinate_panel(user: dict, *, key_prefix: str = "sa") -> None:
    """
    Shared 1-tier downward staff invite UI:
      - state_head  -> invites District Super Admin
      - super_admin -> invites Mandal / Urban Admin (within own district)
      - admin       -> invites Employee (within own mandal & 1+ villages/towns)
    """
    child_role = ALLOWED_CHILD_ROLE.get(user.get("role", ""))
    if not child_role:
        return

    flash_key = f"{key_prefix}_inv_flash"
    link_key = f"{key_prefix}_inv_link"
    if flash_key in st.session_state:
        st.success(st.session_state.pop(flash_key))
    if link_key in st.session_state:
        info = st.session_state.pop(link_key)
        st.info(
            f"Invite created for {info['email']} ({info['role']}), expires {info['expires_at']} UTC."
        )
        if info.get("setup_url"):
            st.code(info["setup_url"], language="text")

    role_title = child_role.replace("_", " ").title()
    st.markdown(f"### Invite {role_title}")
    gen = st.session_state.get(f"{key_prefix}_inv_gen", 0)

    all_districts = get_districts(active_only=True)
    dist_map = {d["id"]: d["name"] for d in all_districts}
    active_depts = get_active_departments()
    dept_map = {d["id"]: d["name"] for d in active_depts}

    inv_dist_id = user.get("district_id")
    inv_mandal_id = user.get("mandal_id")
    inv_urban_id = None
    inv_dept_id = None
    inv_tv_ids: list[int] = []

    col_j1, col_j2 = st.columns(2)
    if child_role == "super_admin":
        with col_j1:
            if dist_map:
                inv_dist_id = st.selectbox(
                    "Assign District",
                    options=list(dist_map.keys()),
                    format_func=lambda did: dist_map[did],
                    key=f"{key_prefix}_inv_dist_{gen}",
                )
            else:
                st.warning("Load districts first before inviting a District Super Admin.")
    elif child_role == "admin":
        with col_j1:
            if inv_dist_id is None and dist_map:
                inv_dist_id = st.selectbox(
                    "District Scope",
                    options=list(dist_map.keys()),
                    format_func=lambda did: dist_map[did],
                    key=f"{key_prefix}_inv_dist_{gen}",
                )
            elif inv_dist_id is not None:
                st.text_input(
                    "District Scope",
                    value=dist_map.get(inv_dist_id, f"District #{inv_dist_id}"),
                    disabled=True,
                    key=f"{key_prefix}_inv_dist_ro_{gen}",
                )
        with col_j2:
            if inv_dist_id is not None:
                mandals = get_mandals(inv_dist_id, active_only=True)
                urbans = get_jurisdiction_units(unit_type="urban_body", district_id=inv_dist_id)
                unit_opts: list[tuple[str, int, str]] = [
                    ("mandal", m["id"], f"Mandal: {m['name']}") for m in mandals
                ] + [
                    ("urban_body", u["id"], f"Urban Body: {u['name']}") for u in urbans
                ]
                if unit_opts:
                    sel_unit = st.selectbox(
                        "Mandal / Urban Body Unit",
                        options=unit_opts,
                        format_func=lambda tup: tup[2],
                        key=f"{key_prefix}_inv_unit_{gen}",
                    )
                    if sel_unit[0] == "mandal":
                        inv_mandal_id = sel_unit[1]
                    else:
                        inv_urban_id = sel_unit[1]
                else:
                    st.caption("No mandals or urban bodies found for this district.")
    elif child_role == "employee":
        with col_j1:
            if dept_map:
                inv_dept_id = st.selectbox(
                    "Department",
                    options=list(dept_map.keys()),
                    format_func=lambda did: dept_map[did],
                    key=f"{key_prefix}_inv_dept_{gen}",
                )
        with col_j2:
            if inv_mandal_id is not None:
                tv_rows = get_towns_villages(mandal_id=inv_mandal_id, active_only=True)
                if tv_rows:
                    tv_map = {t["id"]: t["name"] for t in tv_rows}
                    inv_tv_ids = st.multiselect(
                        "Assign Village(s) / Town(s) (min 1)",
                        options=list(tv_map.keys()),
                        format_func=lambda tid: tv_map[tid],
                        key=f"{key_prefix}_inv_tvs_{gen}",
                    )
                else:
                    st.caption("Mandal-level assignment (no sub-villages loaded).")

    with st.form(key=f"{key_prefix}_invite_form_{gen}", clear_on_submit=False):
        c1, c2 = st.columns(2)
        with c1:
            inv_name = st.text_input("Full Name", key=f"{key_prefix}_inv_name_{gen}", placeholder="e.g. Ravi Kumar")
            inv_email = st.text_input("Official Email", key=f"{key_prefix}_inv_email_{gen}", placeholder="name@ap.gov.in")
        with c2:
            inv_emp_id = st.text_input("Employee ID", key=f"{key_prefix}_inv_empid_{gen}", placeholder="e.g. AP-EMP-1024")
            inv_phone = st.text_input("Mobile Number (optional)", key=f"{key_prefix}_inv_phone_{gen}", placeholder="+919876543210")

        submit_inv = st.form_submit_button(f"Send 48h {role_title} Invite", type="primary")

    if submit_inv:
        try:
            res = invite_staff_member(
                user,
                email=inv_email.strip(),
                full_name=inv_name.strip(),
                phone=inv_phone.strip(),
                employee_id=inv_emp_id.strip(),
                role=child_role,
                department_id=inv_dept_id,
                district_id=inv_dist_id,
                mandal_id=inv_mandal_id,
                urban_body_unit_id=inv_urban_id,
                town_village_ids=inv_tv_ids or None,
            )
            st.session_state[flash_key] = f"Sent 48-hour setup invite to {res['email']} ({res['role']})."
            st.session_state[link_key] = res
            st.session_state[f"{key_prefix}_inv_gen"] = gen + 1
            st.rerun()
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))


def _render_user_management(user: dict, *, key_prefix: str = "sa") -> None:
    """Hierarchical subordinate user lifecycle panel (1 tier below actor)."""
    flash_key = f"{key_prefix}_user_flash"
    pw_key = f"{key_prefix}_temp_pw_notice"
    if flash_key in st.session_state:
        st.success(st.session_state.pop(flash_key))
    if pw_key in st.session_state:
        notice = st.session_state.pop(pw_key)
        st.info(
            f"Temporary password generated for {notice['username']} "
            "(user will be forced to change it on next login):"
        )
        st.code(notice["password"], language="text")

    render_invite_subordinate_panel(user, key_prefix=key_prefix)

    st.markdown("---")
    st.markdown("### Subordinate Accounts")

    try:
        all_users = get_all_users(user)
    except PermissionError as exc:
        st.error(f"Permission denied: {exc}")
        return
    except Exception as exc:
        st.error(f"Could not load users: {exc}")
        return

    if not all_users:
        st.info("No subordinate accounts registered in your scope yet.")
        return

    def _fmt_user_jur(u: dict) -> str:
        units = u.get("jurisdiction_units") or []
        if units:
            return ", ".join(f"{un.get('unit_name') or un.get('name', '')} ({un['unit_type']})" for un in units)
        if u.get("district"):
            return f"{u['district']}" + (f" / {u['mandal']}" if u.get("mandal") else "")
        return u.get("jurisdictions") or "-"

    rows = [
        {
            "ID":           u["id"],
            "Username":     u["username"],
            "Full Name":    u["full_name"],
            "Employee ID":  u.get("employee_id") or "-",
            "Role":         u["role"],
            "Department":   u["department"] or "-",
            "Jurisdiction": _fmt_user_jur(u),
            "Status":       "Active" if u["is_active"] else "Inactive",
            "Email Verified": "Yes" if u["email_verified"] else "Pending Setup",
            "Created At":   u.get("created_at") or "",
        }
        for u in all_users
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    st.caption(f"{len(all_users)} account(s) visible in your scope")

    child_role = ALLOWED_CHILD_ROLE.get(user.get("role", ""))
    manageable = [
        u for u in all_users
        if u["id"] != user.get("id") and (u["role"] == child_role or user.get("role") == "state_head")
    ]
    if not manageable:
        return

    st.markdown("---")
    st.markdown("### Manage Selected Subordinate")

    user_ids = [u["id"] for u in manageable]
    user_labels = {
        u["id"]: f"{u['username']} ({u['full_name']}) - {u['role']} [{'Active' if u['is_active'] else 'Inactive'}]"
        for u in manageable
    }

    select_key = f"{key_prefix}_manage_user_select"
    if select_key in st.session_state and st.session_state[select_key] not in user_ids:
        st.session_state[select_key] = user_ids[0]

    target_id = st.selectbox(
        "Select Account",
        options=user_ids,
        format_func=lambda uid: user_labels[uid],
        key=select_key,
    )
    target = next(u for u in manageable if u["id"] == target_id)
    target_ver = f"{key_prefix}_{target_id}_{target['role']}_{target.get('department_id')}_{target.get('district_id')}_{target['is_active']}"

    col_status, col_reset = st.columns(2, vertical_alignment="bottom")
    with col_status:
        action_label = "Deactivate Account" if target["is_active"] else "Reactivate Account"
        if st.button(action_label, key=f"{key_prefix}_toggle_active_btn_{target_ver}", width="stretch"):
            try:
                set_user_active(user, target_id, not target["is_active"])
                new_state = "reactivated" if not target["is_active"] else "deactivated"
                st.session_state[flash_key] = f"User {target['username']} {new_state}."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    with col_reset:
        if target["role"] == child_role and st.button(
            "Reset Password", key=f"{key_prefix}_reset_pw_btn_{target_ver}", width="stretch"
        ):
            try:
                temp_pw = reset_user_password(user, target_id)
                st.session_state[pw_key] = {
                    "username": target["username"],
                    "password": temp_pw,
                }
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

    if target["role"] == "employee" and user.get("role") == "admin":
        all_depts = get_active_departments()
        dept_opts = [d["id"] for d in all_depts]
        dept_lbls = {d["id"]: d["name"] for d in all_depts}
        if dept_opts:
            cur_did = target.get("department_id")
            idx = dept_opts.index(cur_did) if cur_did in dept_opts else 0
            c_d1, c_d2 = st.columns([2, 1], vertical_alignment="bottom")
            with c_d1:
                upd_did = st.selectbox(
                    "Department",
                    options=dept_opts,
                    index=idx,
                    format_func=lambda did: dept_lbls[did],
                    key=f"{key_prefix}_emp_dept_{target_ver}",
                )
            with c_d2:
                if st.button("Update Department", key=f"{key_prefix}_upd_emp_dept_{target_ver}"):
                    try:
                        set_user_department(user, target_id, upd_did)
                        st.session_state[flash_key] = f"Updated department for {target['username']}."
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

    if user.get("role") in ("super_admin", "state_head") and (
        target.get("spam_blocked_until") or target.get("confirmed_spam_count", 0) > 0
    ):
        st.markdown("#### Spam Block & Moderation Controls")
        st.warning(
            f"Confirmed spam count: {target.get('confirmed_spam_count', 0)} | "
            f"Blocked until (UTC): {target.get('spam_blocked_until') or 'Not blocked'}"
        )
        lift_reason = st.text_input(
            "Reason for lifting spam block (required, min 5 chars)",
            key=f"{key_prefix}_lift_reason_{target_ver}",
            placeholder="e.g. Citizen verified genuine issue after warning",
        )
        if st.button("Lift Spam Block", key=f"{key_prefix}_lift_spam_btn_{target_ver}"):
            try:
                lift_spam_block(user, target_id, lift_reason.strip())
                st.session_state[flash_key] = f"Lifted spam block for {target['username']}."
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))


def _render_department_management(user: dict) -> None:
    """Super Admin CRUD for departments (never hard-deletes departments)."""
    if "sa_dept_flash" in st.session_state:
        st.success(st.session_state.pop("sa_dept_flash"))

    st.markdown("### Add Department")

    dept_form_gen = st.session_state.get("sa_dept_form_gen", 0)
    with st.form(key=f"sa_create_dept_form_{dept_form_gen}", clear_on_submit=False):
        dept_name = st.text_input(
            "Department Name",
            key=f"sa_new_dept_name_{dept_form_gen}",
            placeholder="e.g. Parks and Recreation",
        )
        dept_desc = st.text_input(
            "Short Description",
            key=f"sa_new_dept_desc_{dept_form_gen}",
            placeholder="e.g. Public parks, trees, playgrounds, and lighting",
        )
        add_btn = st.form_submit_button("Add Department", type="primary")

    if add_btn:
        try:
            created = create_department(user, dept_name.strip(), dept_desc.strip())
            st.session_state["sa_dept_flash"] = f"Department '{created['name']}' added."
            st.session_state["sa_dept_form_gen"] = dept_form_gen + 1
            st.rerun()
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))

    st.markdown("---")
    st.markdown("### Existing Departments")

    try:
        depts = get_all_departments(user)
    except (PermissionError, ValueError) as exc:
        st.error(str(exc))
        return

    dept_rows = [
        {
            "ID":          d["id"],
            "Name":        d["name"],
            "Description": d["description"],
            "Status":      "Active" if d["is_active"] else "Inactive",
            "Created At":  d["created_at"],
        }
        for d in depts
    ]
    st.dataframe(pd.DataFrame(dept_rows), width="stretch", hide_index=True)

    if not depts:
        return

    st.markdown("---")
    st.markdown("### Edit Selected Department")

    dept_ids = [d["id"] for d in depts]
    dept_labels = {
        d["id"]: f"{d['name']} ({'Active' if d['is_active'] else 'Inactive'})"
        for d in depts
    }
    select_key = "sa_manage_dept_select"
    if select_key in st.session_state and st.session_state[select_key] not in dept_ids:
        st.session_state[select_key] = dept_ids[0]

    selected_did = st.selectbox(
        "Select Department",
        options=dept_ids,
        format_func=lambda did: dept_labels[did],
        key=select_key,
    )
    selected_dept = next(d for d in depts if d["id"] == selected_did)
    ver = f"{selected_did}_{selected_dept['name']}_{selected_dept['is_active']}"

    with st.form(key=f"sa_rename_dept_form_{ver}"):
        edit_name = st.text_input(
            "Department Name",
            value=selected_dept["name"],
            key=f"sa_edit_dept_name_{ver}",
        )
        edit_desc = st.text_input(
            "Short Description",
            value=selected_dept["description"],
            key=f"sa_edit_dept_desc_{ver}",
        )
        rename_btn = st.form_submit_button("Save Department Changes", type="primary")

    if rename_btn:
        try:
            updated = rename_department(user, selected_did, edit_name.strip(), edit_desc.strip())
            st.session_state["sa_dept_flash"] = f"Department '{updated['name']}' updated."
            st.rerun()
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))

    toggle_label = "Deactivate Department" if selected_dept["is_active"] else "Reactivate Department"
    if st.button(toggle_label, key=f"sa_toggle_dept_{ver}"):
        try:
            set_department_active(user, selected_did, not selected_dept["is_active"])
            state = "reactivated" if not selected_dept["is_active"] else "deactivated"
            st.session_state["sa_dept_flash"] = f"Department '{selected_dept['name']}' {state}."
            st.rerun()
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))


def _render_sla_settings(user: dict, *, read_only: bool = False) -> None:
    """SLA target hours view (editable only by State Head; read-only for District Super Admin)."""
    if "sa_sla_flash" in st.session_state:
        st.success(st.session_state.pop("sa_sla_flash"))

    st.markdown("### SLA Policies (Target Resolution Hours)")
    try:
        policies = get_sla_policies(user)
        depts = get_all_departments(user)
    except (PermissionError, ValueError) as exc:
        st.error(str(exc))
        return

    policy_df = pd.DataFrame([
        {
            "Department":   p["department"] if p["department_is_active"] else f"{p['department']} (Inactive)",
            "Priority":     p["priority"],
            "Target Hours": p["target_hours"],
            "Updated At":   p["updated_at"],
        }
        for p in policies
    ])
    st.dataframe(policy_df, width="stretch", hide_index=True)

    if read_only or not depts:
        if read_only:
            st.caption("Read-only view. Statewide SLA targets are managed by the State Head.")
        return

    st.markdown("---")
    st.markdown("### Update SLA Target")
    dept_ids = [d["id"] for d in depts]
    dept_labels = {
        d["id"]: (d["name"] if d["is_active"] else f"{d['name']} (Inactive)")
        for d in depts
    }

    with st.form(key="sa_sla_update_form"):
        col1, col2, col3 = st.columns(3)
        with col1:
            sel_dept = st.selectbox(
                "Department",
                options=dept_ids,
                format_func=lambda did: dept_labels[did],
                key="sa_sla_dept",
            )
        with col2:
            sel_prio = st.selectbox(
                "Priority",
                options=list(VALID_PRIORITIES),
                key="sa_sla_prio",
            )
        cur_match = next(
            (p for p in policies if p["department_id"] == sel_dept and p["priority"] == sel_prio),
            None,
        )
        default_hrs = cur_match["target_hours"] if cur_match else 48
        with col3:
            target_hours = st.number_input(
                "Target Hours",
                min_value=1,
                max_value=8760,
                value=int(default_hrs),
                step=1,
                key="sa_sla_hours",
            )
        if st.form_submit_button("Save SLA Policy", type="primary"):
            try:
                updated = update_sla_policy(user, sel_dept, sel_prio, int(target_hours))
                st.session_state["sa_sla_flash"] = (
                    f"SLA updated: {updated['department']} / {updated['priority']} -> {updated['target_hours']} hours."
                )
                st.rerun()
            except (PermissionError, ValueError) as exc:
                st.error(str(exc))

