"""Citizen complaint two-step department & cascading address submission form."""

import html

import streamlit as st

from analytics.resolution_predictor import predict_resolution_hours
from core.clusters import find_similar_open_complaints, support_complaint
from core.complaints import (
    get_complaints,
    submit_complaint,
)
from core.images import MAX_IMAGES_PER_COMPLAINT
from core.locations import (
    build_formatted_address,
    get_areas,
    get_default_country,
    get_default_state,
    get_districts,
    get_states,
    get_towns_villages,
    lookup_pincode,
)
from core.moderation import generate_captcha_challenge, is_captcha_enabled, verify_captcha_answer
from ml.classifier import predict_complaint
from ui.shared import (
    render_html,
)


def _render_department_selection(active_depts: list[dict]) -> None:
    """Step 1: Responsive card grid of active departments."""
    st.markdown("### Step 1: Select a Department")
    st.caption("Choose the department relevant to your grievance.")

    if not active_depts:
        st.warning("No active departments are currently available. Please try again later.")
        return

    cols_per_row = 3
    for start in range(0, len(active_depts), cols_per_row):
        row_depts = active_depts[start : start + cols_per_row]
        cols = st.columns(cols_per_row)
        for col, dept in zip(cols, row_depts):
            with col:
                name_esc = html.escape(dept["name"])
                desc_esc = html.escape(dept["description"])
                render_html(
                    f"""
                    <div class="cgs-card cgs-dept-card">
                        <div>
                            <h4 style="margin:0 0 8px 0;">{name_esc}</h4>
                            <p class="cgs-muted" style="font-size:14px;margin:0;">{desc_esc}</p>
                        </div>
                    </div>
                    """
                )
                if st.button(
                    "Raise Complaint",
                    key=f"citizen_choose_dept_{dept['id']}",
                    type="primary",
                    width="stretch",
                ):
                    st.session_state["citizen_selected_dept_id"] = dept["id"]
                    st.rerun()


def _render_complaint_form(user: dict, dept: dict) -> None:
    """Step 2: Simplified Address Form (Pincode > State > District > Town/Village > Area/Locality) & photos."""
    col_hdr, col_btn = st.columns([4, 1], vertical_alignment="center")
    with col_hdr:
        st.markdown(f"### Step 2: File Complaint - {dept['name']}")
        st.caption(dept["description"])
    with col_btn:
        if st.button("Change department", key="citizen_change_dept_btn", width="stretch"):
            st.session_state.pop("citizen_selected_dept_id", None)
            st.rerun()

    form_gen = st.session_state.get("citizen_form_gen", 0)

    # Interactive address cascade (lives OUTSIDE st.form so cascading & pincode callbacks rerun immediately)
    st.markdown("#### Address Details")
    st.caption("Your address is visible only to you and the staff handling your complaint.")

    pin_key = f"cit_addr_pin_{form_gen}"
    state_key = f"cit_addr_state_{form_gen}"
    dist_key = f"cit_addr_dist_{form_gen}"
    tv_key = f"cit_addr_tv_{form_gen}"
    area_key = f"cit_addr_area_{form_gen}"
    conflict_key = f"cit_addr_pin_conflict_{form_gen}"
    edited_key = f"cit_addr_edited_{form_gen}"

    default_country = get_default_country()
    sel_country_id: int | None = int(default_country["id"]) if default_country and default_country.get("id") is not None else 1

    def _mark_edited(level: str) -> None:
        cur = set(st.session_state.get(edited_key) or ())
        cur.add(level)
        st.session_state[edited_key] = cur

    def _clear_children(from_level: str) -> None:
        edited = set(st.session_state.get(edited_key) or ())
        if from_level == "state":
            for k in (dist_key, tv_key, area_key):
                st.session_state[k] = None
            edited.difference_update({"district", "tv", "area"})
        elif from_level == "district":
            for k in (tv_key, area_key):
                st.session_state[k] = None
            edited.difference_update({"tv", "area"})
        elif from_level == "tv":
            st.session_state[area_key] = None
            edited.discard("area")
        st.session_state[edited_key] = edited
        st.session_state.pop(conflict_key, None)

    def _on_state_change() -> None:
        _mark_edited("state")
        _clear_children("state")
        st.session_state[pin_key] = ""

    def _on_dist_change() -> None:
        _mark_edited("district")
        _clear_children("district")
        st.session_state[pin_key] = ""

    def _on_tv_change() -> None:
        _mark_edited("tv")
        _clear_children("tv")
        st.session_state[pin_key] = ""

    def _pincode_disagrees(pin_info: dict) -> bool:
        edited = set(st.session_state.get(edited_key) or ())
        cur_state = st.session_state.get(state_key)
        if "state" in edited and cur_state is not None and int(cur_state) != int(pin_info["state_id"]):
            return True
        cur_dist = st.session_state.get(dist_key)
        if cur_dist is not None and int(cur_dist) != int(pin_info["district_id"]):
            return True
        pin_areas = pin_info.get("areas") or []
        cur_tv = st.session_state.get(tv_key)
        if cur_tv is not None:
            tv_ids_in_pin = {
                int(a["town_village_id"]) for a in pin_areas if a.get("town_village_id") is not None
            }
            if tv_ids_in_pin and int(cur_tv) not in tv_ids_in_pin:
                return True
        cur_area = st.session_state.get(area_key)
        if cur_area is not None and int(cur_area) not in {int(a["area_id"]) for a in pin_areas}:
            return True
        return False

    def _apply_pincode_info(pin_info: dict, *, preserve_edited: bool = True) -> None:
        edited = set(st.session_state.get(edited_key) or ()) if preserve_edited else set()
        if not preserve_edited:
            st.session_state[edited_key] = set()

        if "state" not in edited or st.session_state.get(state_key) is None:
            st.session_state[state_key] = pin_info["state_id"]
        if "district" not in edited or st.session_state.get(dist_key) is None:
            st.session_state[dist_key] = pin_info["district_id"]

        pin_areas = pin_info.get("areas") or []
        if "tv" not in edited or st.session_state.get(tv_key) is None:
            tv_candidates = sorted(
                {int(a["town_village_id"]) for a in pin_areas if a.get("town_village_id") is not None}
            )
            st.session_state[tv_key] = tv_candidates[0] if len(tv_candidates) == 1 else None

        chosen_tv = st.session_state.get(tv_key)
        if "area" not in edited or st.session_state.get(area_key) is None:
            matching_areas = (
                [a for a in pin_areas if a.get("town_village_id") == chosen_tv]
                if chosen_tv is not None
                else pin_areas
            )
            if len(matching_areas) == 1:
                st.session_state[area_key] = matching_areas[0]["area_id"]
            elif len(pin_areas) == 1:
                st.session_state[area_key] = pin_areas[0]["area_id"]
            else:
                st.session_state[area_key] = None
        st.session_state.pop(conflict_key, None)

    def _on_pincode_change() -> None:
        raw_p = str(st.session_state.get(pin_key) or "").strip()
        st.session_state.pop(conflict_key, None)
        if len(raw_p) == 6 and raw_p.isdigit():
            pin_info = lookup_pincode(raw_p)
            if pin_info is not None:
                if _pincode_disagrees(pin_info):
                    st.session_state[conflict_key] = pin_info
                else:
                    _apply_pincode_info(pin_info, preserve_edited=True)

    sel_state_id: int | None = None
    sel_district_id: int | None = None
    sel_mandal_id: int | None = None
    sel_tv_id: int | None = None
    sel_area_id: int | None = None
    sel_pincode: str = ""
    area_required: bool = False
    village_missing_mandal: bool = False
    area_name_lbl = ""
    tv_name_lbl = ""
    dist_name_lbl = ""
    state_name_lbl = ""
    pin_lookup_info: dict | None = None

    # 1. Pincode (6 digits, optional, auto-fills the rest)
    p_col1, p_col2 = st.columns([1, 2], vertical_alignment="bottom")
    with p_col1:
        entered_pin = st.text_input(
            "Pincode (6 digits, optional — auto-fills address)",
            max_chars=6,
            placeholder="e.g. 522002",
            key=pin_key,
            on_change=_on_pincode_change,
        ).strip()
    with p_col2:
        if entered_pin:
            if not (len(entered_pin) == 6 and entered_pin.isdigit()):
                st.error("Pincode must be exactly 6 digits.")
            else:
                pin_lookup_info = lookup_pincode(entered_pin)
                if pin_lookup_info is None:
                    st.error(f"Pincode '{entered_pin}' was not found in the official India Post directory.")
                elif len(pin_lookup_info["areas"]) > 1 and st.session_state.get(area_key) is None:
                    st.info(
                        f"Pincode {entered_pin} covers {len(pin_lookup_info['areas'])} areas in "
                        f"{pin_lookup_info['district_name']}. Please select your Town / Village and Area below."
                    )
                else:
                    st.caption(
                        f"Pincode matched: {pin_lookup_info['district_name']}, {pin_lookup_info['state_name']}"
                    )

    conflict_info = st.session_state.get(conflict_key)
    if conflict_info:
        st.warning(
            f"Pincode {conflict_info['pincode']} belongs to {conflict_info['district_name']}, "
            f"{conflict_info['state_name']}, which disagrees with your selected location."
        )
        if st.button(
            f"Use Pincode Location ({conflict_info['district_name']}, {conflict_info['state_name']})",
            key=f"cit_apply_pin_conflict_{form_gen}",
            type="primary",
        ):
            _apply_pincode_info(conflict_info, preserve_edited=False)
            st.rerun()

    # 2. State (default Andhra Pradesh) & 3. District (required)
    states = get_states(country_id=sel_country_id, active_only=True)
    if not states:
        states = get_states(active_only=True)
    default_state = get_default_state(country_id=sel_country_id)

    if states:
        s_ids = [s["id"] for s in states]
        s_lbls = {s["id"]: s["name"] for s in states}
        if state_key not in st.session_state or st.session_state.get(state_key) not in s_ids:
            st.session_state[state_key] = default_state["id"] if (default_state and default_state["id"] in s_ids) else s_ids[0]

        r1c1, r1c2 = st.columns(2)
        with r1c1:
            sel_state_id = st.selectbox(
                "State",
                options=s_ids,
                format_func=lambda sid: s_lbls.get(sid, str(sid)),
                key=state_key,
                on_change=_on_state_change,
            )
            state_name_lbl = s_lbls.get(sel_state_id, "")

        districts = get_districts(sel_state_id, active_only=True) if sel_state_id is not None else []
        with r1c2:
            if districts:
                d_ids = [None, *[d["id"] for d in districts]]
                d_lbls = {None: "-- Select District --", **{d["id"]: d["name"] for d in districts}}
                d_map = {d["id"]: d for d in districts}
                if st.session_state.get(dist_key) not in d_ids:
                    st.session_state[dist_key] = None
                sel_district_id = st.selectbox(
                    "District *",
                    options=d_ids,
                    format_func=lambda did: d_lbls.get(did, str(did)),
                    key=dist_key,
                    on_change=_on_dist_change,
                )
                if sel_district_id is not None:
                    dist_name_lbl = d_map[sel_district_id]["name"]
            else:
                st.caption("No districts available for the selected State.")

        # 4. Town / Village (required) & 5. Area / Locality (required if areas exist, else optional)
        if sel_district_id is not None:
            r2c1, r2c2 = st.columns(2)
            tvs = get_towns_villages(sel_district_id, active_only=True)
            with r2c1:
                if tvs:
                    tv_ids = [None, *[t["id"] for t in tvs]]
                    tv_lbls = {None: "-- Select Town / Village --", **{t["id"]: t["name"] for t in tvs}}
                    tv_map = {t["id"]: t for t in tvs}
                    if st.session_state.get(tv_key) not in tv_ids:
                        st.session_state[tv_key] = None
                    sel_tv_id = st.selectbox(
                        "Town / Village *",
                        options=tv_ids,
                        format_func=lambda tid: tv_lbls.get(tid, str(tid)),
                        key=tv_key,
                        on_change=_on_tv_change,
                    )
                    if sel_tv_id is not None and sel_tv_id in tv_map:
                        tv_obj = tv_map[sel_tv_id]
                        tv_name_lbl = tv_obj["name"]
                        sel_mandal_id = tv_obj.get("mandal_id")
                        if sel_mandal_id is None:
                            village_missing_mandal = True
                            st.error(
                                f"Town / Village '{tv_name_lbl}' has no mapped mandal and cannot be used for routing. "
                                "Please select another town or village."
                            )
                else:
                    st.error("No towns or villages are configured for this District.")

            pin_areas: list[dict] = []
            if pin_lookup_info is not None and int(pin_lookup_info["district_id"]) == int(sel_district_id):
                pin_areas = [
                    {
                        "id": a["area_id"],
                        "name": a["area_name"],
                        "pincode": pin_lookup_info["pincode"],
                        "mandal_id": a.get("mandal_id"),
                        "town_village_id": a.get("town_village_id"),
                    }
                    for a in pin_lookup_info["areas"]
                ]

            tv_areas = (
                get_areas(sel_district_id, mandal_id=sel_mandal_id, town_village_id=sel_tv_id, active_only=True)
                if sel_tv_id is not None
                else []
            )
            if pin_areas:
                if sel_tv_id is not None:
                    matching_pin = [a for a in pin_areas if a.get("town_village_id") == sel_tv_id]
                    areas = matching_pin if matching_pin else pin_areas
                else:
                    areas = pin_areas
            else:
                areas = tv_areas

            with r2c2:
                if areas:
                    area_required = True
                    a_ids = [None, *[a["id"] for a in areas]]
                    a_lbls = {
                        None: "-- Select Area / Locality --",
                        **{
                            a["id"]: f"{a['name']} ({a['pincode']})" if a.get("pincode") else a["name"]
                            for a in areas
                        },
                    }
                    a_map = {a["id"]: a for a in areas}
                    if st.session_state.get(area_key) not in a_ids:
                        st.session_state[area_key] = None

                    def _on_area_change() -> None:
                        _mark_edited("area")
                        chosen_aid = st.session_state.get(area_key)
                        if chosen_aid in a_map:
                            a_pin = str(a_map[chosen_aid].get("pincode") or "").strip()
                            if a_pin and not st.session_state.get(pin_key):
                                st.session_state[pin_key] = a_pin

                    sel_area_id = st.selectbox(
                        "Area / Locality *",
                        options=a_ids,
                        format_func=lambda aid: a_lbls.get(aid, str(aid)),
                        key=area_key,
                        on_change=_on_area_change,
                    )
                    if sel_area_id is not None and sel_area_id in a_map:
                        ca = a_map[sel_area_id]
                        area_name_lbl = ca["name"]
                        sel_pincode = entered_pin or str(ca.get("pincode") or "").strip() or sel_pincode
                elif sel_tv_id is not None:
                    st.caption("Area / Locality: Optional (no areas listed for this town/village).")
    else:
        st.caption("Location directory not yet loaded.")

    if len(entered_pin) == 6 and entered_pin.isdigit():
        sel_pincode = entered_pin

    formatted_preview = build_formatted_address(
        area_name=area_name_lbl,
        town_village_name=tv_name_lbl,
        district_name=dist_name_lbl,
        state_name=state_name_lbl,
        pincode=sel_pincode,
    )
    if formatted_preview:
        st.info(f"**Address Summary (Review before submitting):** {formatted_preview}")

    st.markdown("#### Complaint Details")
    cap_on = is_captcha_enabled()
    if cap_on and f"cit_cap_{form_gen}" not in st.session_state:
        st.session_state[f"cit_cap_{form_gen}"] = generate_captcha_challenge()

    complaint_text = st.text_area(
        "Complaint Description (required, min 10 characters)",
        placeholder="Describe the issue clearly...",
        height=140,
        key=f"citizen_complaint_desc_{form_gen}",
    )
    uploaded_files = st.file_uploader(
        "Attach photos (optional, max 3 images, JPG/PNG/WebP, max 5 MB each)",
        type=["jpg", "jpeg", "png", "webp"],
        accept_multiple_files=True,
        key=f"citizen_upload_{form_gen}",
    )
    cap_ans = None
    if cap_on:
        cap_q, _ = st.session_state[f"cit_cap_{form_gen}"]
        cap_ans = st.text_input(cap_q, key=f"citizen_cap_ans_{form_gen}")
    st.caption("Privacy notice: EXIF and GPS location data are automatically removed from uploaded photos.")

    col_sub, col_chk = st.columns([2, 1])
    with col_sub:
        submitted = st.button("Submit Complaint", key=f"citizen_submit_btn_{form_gen}", type="primary")
    with col_chk:
        preview_clicked = st.button("Preview AI Hint", key=f"citizen_preview_ai_btn_{form_gen}")

    if preview_clicked:
        if len(complaint_text.strip()) < 10:
            st.warning("Enter at least 10 characters in the description to preview the AI suggestion.")
        else:
            pred = predict_complaint(complaint_text.strip(), department_hint=dept["name"])
            sugg_dept = pred.get("department", dept["name"])
            conf_pct = round(float(pred.get("confidence", 0.0)) * 100)
            sugg_prio = pred.get("priority", "Medium")
            if sugg_dept.lower() != dept["name"].lower():
                st.info(
                    f"Non-blocking AI hint: This description looks similar to '{sugg_dept}' "
                    f"({conf_pct}% confidence, estimated priority: {sugg_prio}). "
                    "You can keep your selected department or click 'Change department' above."
                )
            else:
                st.success(
                    f"AI matches '{dept['name']}' ({conf_pct}% confidence, estimated priority: {sugg_prio})."
                )

    if uploaded_files:
        st.caption("Photo preview:")
        preview_cols = st.columns(min(len(uploaded_files), 3))
        for pcol, fobj in zip(preview_cols, uploaded_files[:MAX_IMAGES_PER_COMPLAINT]):
            with pcol:
                try:
                    st.image(fobj.getvalue(), caption=fobj.name, width="stretch")
                except Exception:
                    st.caption(f"Preview unavailable: {fobj.name}")

    if submitted:
        if cap_on and not verify_captcha_answer(st.session_state[f"cit_cap_{form_gen}"][1], cap_ans):
            st.error("Security arithmetic check failed. Please enter the correct answer.")
            st.session_state[f"cit_cap_{form_gen}"] = generate_captcha_challenge()
            return
        text_stripped = complaint_text.strip()

        if len(text_stripped) < 10:
            st.error("Please describe your complaint in at least 10 characters.")
            return
        if states and sel_district_id is None:
            st.error("Please select a District.")
            return
        if states and sel_tv_id is None:
            st.error("Please select a Town / Village.")
            return
        if village_missing_mandal or (sel_tv_id is not None and sel_mandal_id is None):
            st.error(
                "The selected Town / Village has no mapped mandal and cannot be saved. "
                "Please choose another town or village."
            )
            return
        if area_required and sel_area_id is None:
            st.error("Please select an Area / Locality.")
            return
        if entered_pin and not (len(entered_pin) == 6 and entered_pin.isdigit()):
            st.error("Pincode must be exactly 6 digits.")
            return
        if uploaded_files and len(uploaded_files) > MAX_IMAGES_PER_COMPLAINT:
            st.error(f"You can attach at most {MAX_IMAGES_PER_COMPLAINT} photos per complaint.")
            return

        try:
            sim_res = find_similar_open_complaints(
                dept["id"],
                text_stripped,
                pincode=sel_pincode or None,
                state_id=sel_state_id,
                district_id=sel_district_id,
                mandal_id=sel_mandal_id,
                town_village_id=sel_tv_id,
                area_id=sel_area_id,
            )
            matches = sim_res.get("matches", [])
            if matches:
                st.session_state["citizen_dup_check"] = {
                    "dept_id": dept["id"],
                    "dept_name": dept["name"],
                    "text": text_stripped,
                    "files": [
                        (f.name, f.getvalue()) for f in (uploaded_files or [])
                    ],
                    "pincode": sel_pincode or None,
                    "country_id": sel_country_id,
                    "state_id": sel_state_id,
                    "district_id": sel_district_id,
                    "mandal_id": sel_mandal_id,
                    "town_village_id": sel_tv_id,
                    "area_id": sel_area_id,
                    "matches": matches,
                    "method": sim_res.get("method", "tfidf_fallback"),
                    "matched_by": sim_res.get("matched_by", "area"),
                }
                st.rerun()

            incident_id = submit_complaint(
                user,
                dept["id"],
                text_stripped,
                files=uploaded_files or None,
                pincode=sel_pincode or None,
                country_id=sel_country_id,
                state_id=sel_state_id,
                district_id=sel_district_id,
                mandal_id=sel_mandal_id,
                town_village_id=sel_tv_id,
                area_id=sel_area_id,
                require_village=bool(states),
            )
            saved = next(
                (c for c in get_complaints(user) if c["incident_id"] == incident_id),
                None,
            )
            priority_text = saved["priority"] if saved else "Assigned"
            ml_hint = ""
            if saved and saved.get("ml_suggested_department") and (
                saved["ml_suggested_department"].lower() != dept["name"].lower()
            ):
                conf_pct = round(float(saved.get("ml_confidence") or 0.0) * 100)
                ml_hint = (
                    f" Note: AI suggested '{saved['ml_suggested_department']}' ({conf_pct}% confidence); "
                    "an administrator may review category routing if needed."
                )
            est_info = predict_resolution_hours(
                dept["name"],
                priority_text,
                district_name=saved.get("district_name", "") if saved else "",
                created_at=saved.get("created_at") if saved else None,
                text=text_stripped,
            )
            st.session_state["citizen_last_ticket"] = {
                "incident_id": incident_id,
                "department":  dept["name"],
                "priority":    priority_text,
                "ml_hint":     ml_hint,
                "est_label":   est_info.get("label", ""),
            }
            st.session_state.pop("citizen_selected_dept_id", None)
            st.session_state["citizen_form_gen"] = form_gen + 1
            st.rerun()
        except PermissionError as exc:
            st.error(f"Permission denied: {exc}")
        except ValueError as exc:
            st.error(f"Validation error: {exc}")
        except Exception as exc:
            st.error(f"Unexpected error: {exc}")

    dup_ctx = st.session_state.get("citizen_dup_check")
    if dup_ctx and dup_ctx.get("dept_id") == dept["id"]:
        n_sim = len(dup_ctx["matches"])
        matched_lbl = str(dup_ctx.get("matched_by") or "area").replace("_", " ")
        st.warning(
            f"{n_sim} similar open complaint(s) nearby (matched by {matched_lbl}; detector: {dup_ctx['method']}). "
            "You can support an existing issue instead of filing a duplicate, or continue anyway."
        )
        for m in dup_ctx["matches"][:5]:
            mc1, mc2 = st.columns([4, 1], vertical_alignment="center")
            with mc1:
                m_loc_lbl = str(m.get("match_level") or matched_lbl).replace("_", " ")
                st.markdown(
                    f"**#{m['incident_id']}** ({m['status']}, Priority: {m['priority']}, "
                    f"match: {m_loc_lbl}, sim {int(m['similarity'] * 100)}%, "
                    f"Reports: {m['report_count']})  \n{m['text_preview']}"
                )
            with mc2:
                can_sup = int(m["user_id"]) != int(user["id"])
                if st.button(
                    "Support Existing",
                    key=f"citizen_sup_btn_{m['complaint_id']}_{form_gen}",
                    disabled=not can_sup,
                    width="stretch",
                ):
                    try:
                        sup_res = support_complaint(user, m["complaint_id"])
                        st.session_state.pop("citizen_dup_check", None)
                        st.session_state["citizen_last_ticket"] = {
                            "incident_id": m["incident_id"],
                            "department": dept["name"],
                            "priority": m["priority"],
                            "ml_hint": f" Supported existing cluster (total reports: {sup_res.get('report_count', 1)}).",
                        }
                        st.session_state.pop("citizen_selected_dept_id", None)
                        st.session_state["citizen_form_gen"] = form_gen + 1
                        st.rerun()
                    except (PermissionError, ValueError) as exc:
                        st.error(str(exc))

        cc1, cc2 = st.columns(2)
        with cc1:
            if st.button("Continue Submitting as New Complaint", key=f"citizen_force_new_{form_gen}", type="primary"):
                try:
                    incident_id = submit_complaint(
                        user,
                        dup_ctx["dept_id"],
                        dup_ctx["text"],
                        files=dup_ctx["files"] or None,
                        pincode=dup_ctx["pincode"],
                        country_id=dup_ctx.get("country_id"),
                        state_id=dup_ctx["state_id"],
                        district_id=dup_ctx["district_id"],
                        mandal_id=dup_ctx["mandal_id"],
                        town_village_id=dup_ctx.get("town_village_id"),
                        area_id=dup_ctx["area_id"],
                        require_village=bool(states),
                    )
                    st.session_state.pop("citizen_dup_check", None)
                    st.session_state["citizen_last_ticket"] = {
                        "incident_id": incident_id,
                        "department": dept["name"],
                        "priority": "Awaiting Assignment",
                        "ml_hint": "",
                    }
                    st.session_state.pop("citizen_selected_dept_id", None)
                    st.session_state["citizen_form_gen"] = form_gen + 1
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))
        with cc2:
            if st.button("Cancel / Edit Description", key=f"citizen_cancel_dup_{form_gen}"):
                st.session_state.pop("citizen_dup_check", None)
                st.rerun()

