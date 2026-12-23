"""
app.py — Entry point for the Citizen Grievance System.
Authenticates users, enforces forced temporary-password resets, and routes by role.
Follows Streamlit's native Light / Dark / System theme.
"""

from datetime import datetime, timezone
import hashlib
import html
import importlib
import importlib.util
from pathlib import Path
import sys

import pandas as pd
import streamlit as st

# If Streamlit Cloud hot-reloads app.py inside an existing Python process after git pull,
# evict stale cached submodules before importing new symbols.
_PRE_DB = sys.modules.get("core.database")
_PRE_AUTH = sys.modules.get("core.auth")
_EXPECTED_SCHEMA_REV = None
if _PRE_DB is not None:
    _schema_spec = importlib.util.spec_from_file_location(
        "_cgs_schema_probe", Path(__file__).resolve().parent / "core" / "database" / "schema.py"
    )
    if _schema_spec and _schema_spec.loader:
        _schema_mod = importlib.util.module_from_spec(_schema_spec)
        _schema_spec.loader.exec_module(_schema_mod)
        _EXPECTED_SCHEMA_REV = getattr(_schema_mod, "_CGS_SCHEMA_REV", None)
if (_PRE_DB is not None and _EXPECTED_SCHEMA_REV is not None and getattr(_PRE_DB, "_CGS_SCHEMA_REV", None) != _EXPECTED_SCHEMA_REV) or (
    _PRE_AUTH is not None and not hasattr(_PRE_AUTH, "confirm_password_reset")
):
    for _mod_name in list(sys.modules):
        if _mod_name in ("core", "analytics", "geo", "ml", "nlp", "notifications", "ui") or _mod_name.startswith(
            ("core.", "analytics.", "geo.", "ml.", "nlp.", "notifications.", "ui.")
        ):
            sys.modules.pop(_mod_name, None)
    importlib.invalidate_caches()

from core.analytics_geo import get_public_transparency_summary
from core.auth import (
    authenticate_user,
    change_own_password,
    confirm_password_reset,
    is_session_expired,
    register,
    request_password_reset,
)
from core.config import get_secret_or_env, get_secret_or_env_bool
import core.database as _db
from core.health import get_health_status
from core.moderation import generate_captcha_challenge, is_captcha_enabled, verify_captcha_answer
from core.privacy import get_privacy_notice_markdown
from core.public_status import lookup_public_status
from core.utils import utc_now_str
from ui.shared import inject_shared_css, render_html, render_notification_center

# ── Page config (must be first Streamlit call) ───────────────────────────────
st.set_page_config(
    page_title="Citizen Grievance Portal",
    page_icon=None,
    layout="wide",
)

inject_shared_css()


@st.cache_resource
def _run_startup_bootstrap(db_url: str, seed_sig: str, reset_locks_sig: str) -> bool:
    """Create tables and idempotently reconcile seeded accounts once per DB and secrets hash."""
    del db_url, seed_sig, reset_locks_sig
    _db.bootstrap_app()
    return True


def _ensure_app_bootstrapped() -> None:
    """Run startup bootstrap on app launch, bypassing cache when RESET_LOGIN_LOCKS=true."""
    raw_seed = get_secret_or_env("SEED_PASSWORD", "").strip()
    seed_sig = hashlib.sha256(raw_seed.encode("utf-8")).hexdigest() if raw_seed else "missing"
    reset_locks_on = get_secret_or_env("RESET_LOGIN_LOCKS", "").strip().lower() == "true"
    if reset_locks_on:
        _db.bootstrap_app()
    else:
        _run_startup_bootstrap(_db.get_database_url(), seed_sig, "false")


_ensure_app_bootstrapped()

# ── Session state bootstrap (auth/data only — no theme state) ────────────────
if "user" not in st.session_state:
    st.session_state.user = None

if "default_pw_active" not in st.session_state:
    st.session_state.default_pw_active = _db.has_pending_seed_password_reset()


def _show_default_password_warning() -> None:
    if st.session_state.get("default_pw_active"):
        st.warning(
            "Seeded staff accounts require a password change on first login. "
            "Use the one-time passwords printed at startup or configured in .env."
        )


def _clear_app_session() -> None:
    """Clear authentication and view session keys without affecting Streamlit theme preferences."""
    st.session_state.clear()


def _render_public_transparency_section() -> None:
    """Render the unified district and ward transparency overview with < 5 suppression."""
    st.markdown("#### Public Transparency Overview")
    st.caption(
        "Aggregated civic grievance statistics by district and ward/area. "
        "Any group with fewer than 5 complaints is suppressed to protect privacy."
    )
    pub = get_public_transparency_summary()
    p1, p2, p3 = st.columns(3)
    p1.metric("Total Reported", pub["total_complaints"])
    p2.metric("Districts Shown", len(pub["visible_districts"]))
    p3.metric("Suppressed Groups (< 5)", pub["suppressed_groups_count"])

    if not pub["visible_districts"] and not pub["visible_areas"]:
        st.info(
            "Not enough complaints have been recorded yet to display district or ward breakdowns "
            "(groups with fewer than 5 complaints are hidden)."
        )
        return

    if pub["visible_districts"]:
        st.markdown("##### District Summary")
        st.dataframe(
            pd.DataFrame([
                {
                    "District": d["district"],
                    "Total": d["total"],
                    "Awaiting Assignment": d["awaiting_assignment"],
                    "In Progress": d["in_progress"],
                    "Resolved / Closed": d["resolved"],
                    "Resolution Rate (%)": d["resolution_rate_pct"],
                    "Avg Resolution (h)": d["avg_resolution_hours"],
                }
                for d in pub["visible_districts"]
            ]),
            width="stretch",
            hide_index=True,
        )

    if pub["visible_areas"]:
        st.markdown("##### Ward / Area Breakdown")
        st.dataframe(
            pd.DataFrame([
                {
                    "District": a["district"],
                    "Area / Ward": a["area"],
                    "Total": a["total"],
                    "In Progress": a["in_progress"],
                    "Resolved / Closed": a["resolved"],
                    "Resolution Rate (%)": a["resolution_rate_pct"],
                }
                for a in pub["visible_areas"]
            ]),
            width="stretch",
            hide_index=True,
        )


def render_secondary_page(view_name: str) -> None:
    """Render Public Transparency or Privacy Notice as a secondary route."""
    _, col_m, _ = st.columns([1, 2, 1])
    with col_m:
        render_html(
            """
            <div class="cgs-card cgs-hero-card">
                <h1 style="margin:6px 0 6px 0;">Citizen Grievance Portal</h1>
                <p class="cgs-muted" style="margin:0;">Role-Based Civic Complaint Management System</p>
            </div>
            """
        )
        if st.button("Back to Sign In", key="back_to_auth_btn"):
            st.query_params.pop("view", None)
            st.rerun()
        st.markdown("---")
        if view_name == "privacy":
            st.markdown(get_privacy_notice_markdown())
        else:
            _render_public_transparency_section()


def render_auth_page() -> None:
    _, col_m, _ = st.columns([1, 2, 1])
    with col_m:
        render_html(
            """
            <div class="cgs-card cgs-hero-card">
                <h1 style="margin:6px 0 6px 0;">Citizen Grievance Portal</h1>
                <p class="cgs-muted" style="margin:0;">Role-Based Civic Complaint Management System</p>
            </div>
            """
        )

        _show_default_password_warning()

        tab_login, tab_signup, tab_track = st.tabs([
            "Login",
            "Sign Up",
            "Track Ticket",
        ])

        with tab_login:
            if not get_secret_or_env("SEED_PASSWORD", "").strip():
                st.error("SEED_PASSWORD is not set in Secrets")

            pending_otp = st.session_state.get("pending_staff_otp")
            if pending_otp:
                st.info(
                    f"Verification code required for {pending_otp['role'].replace('_', ' ').upper()} "
                    f"({pending_otp['email']})."
                )
                dev_hint = st.session_state.get("staff_dev_otp_hint")
                if dev_hint:
                    st.caption(f"Console OTP (dev mode): `{dev_hint}`")
                with st.form("staff_login_otp_form"):
                    otp_code = st.text_input("Enter 6-Digit Email OTP", max_chars=8, key="staff_otp_code")
                    c_ok, c_cancel = st.columns(2)
                    with c_ok:
                        ok_otp = st.form_submit_button("Verify & Complete Login", type="primary")
                    with c_cancel:
                        cancel_otp = st.form_submit_button("Cancel")
                if cancel_otp:
                    st.session_state.pop("pending_staff_otp", None)
                    st.session_state.pop("staff_dev_otp_hint", None)
                    st.rerun()
                if ok_otp:
                    if not otp_code.strip():
                        st.error("Verification code required")
                    else:
                        from core.auth import create_persistent_session, verify_email_otp

                        try:
                            verify_email_otp(pending_otp["email"], "login_staff", otp_code.strip())
                            authed_user = pending_otp["user"]
                            authed_user["email_verified"] = True
                            st.session_state.pop("pending_staff_otp", None)
                            st.session_state.pop("staff_dev_otp_hint", None)
                            st.session_state.user = authed_user
                            st.session_state["last_activity_utc"] = utc_now_str()
                            tok = create_persistent_session(authed_user["id"], device_id=pending_otp.get("device_id", "web"))
                            st.session_state["session_token"] = tok
                            st.query_params["_sid"] = tok
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
            else:
                with st.form("login_form"):
                    username = st.text_input("Email or Username", key="login_username")
                    password = st.text_input("Password", type="password", key="login_password")
                    submitted = st.form_submit_button("Login", type="primary")

                if submitted:
                    if not username or not password:
                        st.error("Please enter both email/username and password.")
                    else:
                        user, login_err = authenticate_user(username.strip(), password)
                        if user:
                            from core.auth import create_persistent_session, requires_login_otp, send_email_otp

                            dev_id = st.session_state.setdefault("_client_device_id", "web-browser")
                            if requires_login_otp(user, device_id=dev_id):
                                if not (user.get("email") or "").strip():
                                    st.error(
                                        "Staff email OTP verification is required, but no official email is configured "
                                        "for this account. Please contact your administrator."
                                    )
                                else:
                                    try:
                                        otp_info = send_email_otp(user["email"], "login_staff", user_id=user["id"])
                                        st.session_state["pending_staff_otp"] = {
                                            "user": user,
                                            "email": user["email"],
                                            "role": user["role"],
                                            "device_id": dev_id,
                                        }
                                        if otp_info.get("dev_otp"):
                                            st.session_state["staff_dev_otp_hint"] = otp_info["dev_otp"]
                                        st.rerun()
                                    except ValueError as exc:
                                        st.error(str(exc))
                            else:
                                st.session_state.user = user
                                st.session_state["last_activity_utc"] = utc_now_str()
                                tok = create_persistent_session(user["id"], device_id=dev_id)
                                st.session_state["session_token"] = tok
                                st.query_params["_sid"] = tok
                                st.rerun()
                        else:
                            st.error(login_err or "Wrong email or password")

            with st.expander("Forgot Password? (One-Time Email Reset Code)"):
                with st.form("req_reset_form"):
                    r_id = st.text_input("Username or Registered Email", key="reset_req_id")
                    if st.form_submit_button("Send 10-Min Reset Code"):
                        try:
                            res = request_password_reset(r_id.strip(), return_details=True)
                            msg = res["message"] if isinstance(res, dict) else str(res)
                            if isinstance(res, dict) and res.get("dev_otp"):
                                msg += f" [Console OTP: {res['dev_otp']}]"
                            st.info(msg)
                        except ValueError as exc:
                            st.error(str(exc))
                with st.form("confirm_reset_form"):
                    c_id = st.text_input("Username or Email", key="reset_conf_id")
                    c_code = st.text_input("6-Digit One-Time Code", key="reset_conf_code")
                    c_pw = st.text_input("New Password (min 8 chars)", type="password", key="reset_conf_pw")
                    c_pw2 = st.text_input("Confirm New Password", type="password", key="reset_conf_pw2")
                    if st.form_submit_button("Reset Password"):
                        if c_pw != c_pw2:
                            st.error("New passwords do not match.")
                        else:
                            try:
                                confirm_password_reset(c_id.strip(), c_code.strip(), c_pw)
                                st.success("Password reset successfully. You can log in above.")
                            except ValueError as exc:
                                st.error(str(exc))

            # TEMPORARY DEBUG PANEL: remove before launch.
            if get_secret_or_env_bool("DEBUG_LOGIN", False):
                diag = _db.get_bootstrap_diag_snapshot()
                with st.expander("Login Diagnostics (Temporary Debug Panel — remove before launch)", expanded=True):
                    st.markdown(
                        f"- **bootstrap ran:** {'yes' if diag['bootstrap_ran'] else 'no'}\n"
                        f"- **SEED_PASSWORD detected:** {'yes' if diag['seed_password_detected'] else 'no'}\n"
                        f"- **RESET_LOGIN_LOCKS detected:** {'yes' if diag['reset_login_locks_detected'] else 'no'}\n"
                        f"- **database type:** `{html.escape(str(diag['database_type']))}`\n"
                        f"- **number of users:** `{diag['user_count']}`\n"
                        f"- **number of active lock rows:** `{diag['active_lock_rows']}`\n"
                        f"- **SMTP_MODE:** `{html.escape(str(diag['smtp_mode']))}`\n"
                        f"- **commit id:** `{html.escape(str(diag['commit_id']))}`"
                    )
                    st.table(diag["seeded_accounts"])

        with tab_signup:
            if "signup_flash" in st.session_state:
                st.success(st.session_state.pop("signup_flash"))

            signup_gen = st.session_state.get("signup_gen", 0)
            cap_on = is_captcha_enabled()
            if cap_on and f"signup_cap_{signup_gen}" not in st.session_state:
                st.session_state[f"signup_cap_{signup_gen}"] = generate_captcha_challenge()

            with st.form(f"signup_form_{signup_gen}", clear_on_submit=False):
                new_username = st.text_input("Username (3-20 chars, starts with a letter)", key=f"signup_username_{signup_gen}")
                new_fullname = st.text_input("Full Name", key=f"signup_fullname_{signup_gen}")
                new_email = st.text_input("Email Address (required)", key=f"signup_email_{signup_gen}")
                new_phone = st.text_input("Mobile Number (optional, 10-digit Indian mobile)", key=f"signup_phone_{signup_gen}")
                new_password = st.text_input("Password (8+ chars, upper, lower, digit/symbol)", type="password", key=f"signup_password_{signup_gen}")
                new_password2 = st.text_input("Confirm Password", type="password", key=f"signup_password2_{signup_gen}")
                cap_input = None
                if cap_on:
                    q_str, _ = st.session_state[f"signup_cap_{signup_gen}"]
                    cap_input = st.text_input(q_str, key=f"signup_cap_ans_{signup_gen}")
                reg_submitted = st.form_submit_button("Create Account", type="primary")

            if reg_submitted:
                if cap_on and not verify_captcha_answer(st.session_state[f"signup_cap_{signup_gen}"][1], cap_input):
                    st.error("Security arithmetic answer is incorrect. Please try again.")
                    st.session_state[f"signup_cap_{signup_gen}"] = generate_captcha_challenge()
                elif new_password != new_password2:
                    st.error("Passwords do not match.")
                else:
                    try:
                        from core.auth import send_email_otp

                        user = register(
                            new_username.strip(),
                            new_fullname.strip(),
                            new_password,
                            phone=new_phone.strip(),
                            email=new_email.strip(),
                            require_email=True,
                        )
                        otp_res = send_email_otp(user["email"], "signup", user_id=user["id"])
                        st.session_state["pending_signup_verify_email"] = user["email"]
                        warn_txt = " (Note: mobile matches another citizen account.)" if user.get("warning_duplicate_mobile") else ""
                        st.session_state["signup_flash"] = (
                            f"Account created for {user['full_name']}. Enter the 6-digit verification OTP sent to "
                            f"{user['email']} below.{warn_txt}"
                        )
                        if otp_res.get("dev_otp"):
                            st.session_state["signup_flash"] += f" [Console OTP: {otp_res['dev_otp']}]"
                        st.session_state["signup_gen"] = signup_gen + 1
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

            pending_email = st.session_state.get("pending_signup_verify_email")
            if pending_email:
                with st.form("verify_signup_otp_form"):
                    v_code = st.text_input(f"Verify Email OTP for {pending_email}", max_chars=8, key="signup_otp_verify_code")
                    if st.form_submit_button("Verify Email", type="primary"):
                        from core.auth import verify_email_otp

                        try:
                            verify_email_otp(pending_email, "signup", v_code.strip())
                            st.session_state.pop("pending_signup_verify_email", None)
                            st.success("Email verified! Switch to Login to sign in.")
                        except ValueError as exc:
                            st.error(str(exc))

        with tab_track:
            st.markdown("#### Track Ticket Status")
            st.caption(
                "Enter your Ticket ID and either the first 3 characters of your registered email "
                "or the last 4 digits of your registered mobile number."
            )
            qp_ticket = str(st.query_params.get("ticket", "") or "").strip()
            with st.form("public_ticket_lookup_form"):
                pt_id = st.text_input("Ticket ID", value=qp_ticket, placeholder="e.g. CIV-A1B2C3D4", key="pub_track_id")
                pt_last4 = st.text_input(
                    "First 3 characters of email OR last 4 digits of mobile",
                    max_chars=4,
                    key="pub_track_last4",
                )
                pt_go = st.form_submit_button("Check Ticket Status", type="primary")

            if pt_go:
                _fwd_ip = ""
                try:
                    _hdrs = getattr(getattr(st, "context", None), "headers", None)
                    if _hdrs:
                        _fwd_ip = (
                            str(_hdrs.get("x-forwarded-for") or _hdrs.get("x-real-ip") or "")
                            .split(",")[0]
                            .strip()
                        )
                except Exception:
                    _fwd_ip = ""
                if _fwd_ip:
                    client_key = "ip_" + hashlib.sha256(_fwd_ip.encode("utf-8")).hexdigest()[:16]
                else:
                    client_key = "tkt_" + hashlib.sha256(
                        f"{pt_id.strip().upper()}:{pt_last4.strip()[:2]}".encode("utf-8")
                    ).hexdigest()[:16]
                try:
                    info = lookup_public_status(pt_id.strip(), pt_last4.strip(), client_key=client_key)
                    st.success(f"Ticket #{info['incident_id']} — Status: {info['status']} ({info['department']})")
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Department", info["department"])
                    c2.metric("Priority", info["priority"])
                    c3.metric("District", info["district"] or "-")
                    st.write(
                        f"**Created:** {info['created_at']} UTC | **Updated:** {info['updated_at']} UTC"
                        + (f" | **SLA Due:** {info['due_at']} UTC" if info.get("due_at") else "")
                    )
                    if info.get("timeline"):
                        st.markdown("##### Public Status Timeline")
                        for ev in info["timeline"]:
                            st.write(f"- `{ev['timestamp']} UTC` — {ev['event']}")
                except ValueError as exc:
                    st.error(str(exc))

        st.markdown("---")
        f1, f2 = st.columns(2)
        with f1:
            if st.button("Public Transparency", key="footer_transparency_btn", width="stretch"):
                st.query_params["view"] = "transparency"
                st.rerun()
        with f2:
            if st.button("Privacy Notice", key="footer_privacy_btn", width="stretch"):
                st.query_params["view"] = "privacy"
                st.rerun()


def render_forced_password_change(user: dict) -> None:
    """Block dashboard access until a user with a temporary password updates it."""
    _, col_m, _ = st.columns([1, 2, 1])
    with col_m:
        render_html(
            """
            <div class="cgs-card">
                <h2 style="margin:0 0 6px 0;">Password Change Required</h2>
                <p class="cgs-muted" style="margin:0;">
                    Your password was reset by an administrator. Choose a new password to continue.
                </p>
            </div>
            """
        )
        with st.form("force_pw_change_form"):
            cur_pw = st.text_input("Temporary / Current Password", type="password", key="force_cur_pw")
            new_pw = st.text_input("New Password (min 8 chars)", type="password", key="force_new_pw")
            new_pw2 = st.text_input("Confirm New Password", type="password", key="force_new_pw2")
            save_pw = st.form_submit_button("Update Password", type="primary")

        if save_pw:
            if new_pw != new_pw2:
                st.error("New passwords do not match.")
            else:
                try:
                    updated_user = change_own_password(
                        user,
                        cur_pw,
                        new_pw,
                        current_session_token=st.session_state.get("session_token"),
                    )
                    st.session_state.user = updated_user
                    st.session_state.default_pw_active = _db.has_pending_seed_password_reset()
                    st.success("Password updated successfully.")
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))


def render_topbar(user: dict) -> None:
    role_badges = {
        "user":        "cgs-badge-primary",
        "employee":    "cgs-badge-purple",
        "admin":       "cgs-badge-warning",
        "super_admin": "cgs-badge-danger",
        "state_head":  "cgs-badge-danger",
    }
    badge_cls = role_badges.get(user["role"], "cgs-badge-neutral")
    safe_name = html.escape(str(user["full_name"]))
    safe_role = html.escape(user["role"].replace("_", " ").upper())

    col1, col2 = st.columns([6, 1], vertical_alignment="center")
    extra_scope = ""
    scope_txt = user.get("district") or user.get("district_name") or ""
    if user.get("mandal"):
        scope_txt = f"{user['mandal']} ({scope_txt})" if scope_txt else user["mandal"]
    if scope_txt:
        extra_scope += f" <span class='cgs-muted'>|</span> <span>{html.escape(str(scope_txt))}</span>"
    with col1:
        render_html(
            f"""<div class="cgs-top-bar">
                <div>
                  <span style="font-size:20px;font-weight:700;">Citizen Grievance Portal</span>
                  <span class="cgs-muted" style="margin:0 12px;">|</span>
                  <span>{safe_name}</span>
                  <span class="cgs-badge {badge_cls}" style="margin-left:10px;">{safe_role}</span>{extra_scope}
                </div>
            </div>"""
        )
    with col2:
        if st.button("Logout", key="logout_btn", width="stretch"):
            from core.auth import revoke_session_token

            revoke_session_token(st.session_state.get("session_token") or st.query_params.get("_sid"))
            st.query_params.pop("_sid", None)
            _clear_app_session()
            st.rerun()


def _render_setup_token_page(setup_token: str) -> None:
    """Render one-time password setup page for `?setup_token=` / `?invite_token=` links."""
    from core.auth import get_invite_token_info, redeem_invite_token

    _, col_m, _ = st.columns([1, 2, 1])
    with col_m:
        render_html(
            """
            <div class="cgs-card cgs-hero-card">
                <h1 style="margin:6px 0 6px 0;">Account Setup</h1>
                <p class="cgs-muted" style="margin:0;">Complete your one-time password setup to activate your account.</p>
            </div>
            """
        )
        info = get_invite_token_info(setup_token)
        if info is None:
            st.error("This setup link is invalid, expired, or has already been used.")
            if st.button("Back to Login", key="setup_back_to_login"):
                st.query_params.clear()
                st.rerun()
            return

        role_label = html.escape(str(info["role"]).replace("_", " ").upper())
        st.info(
            f"Setting up account for {info['full_name']} ({info['email']}) — Role: {role_label}. "
            f"Expires at {info['expires_at']} UTC."
        )
        with st.form("setup_token_form"):
            chosen_username = st.text_input(
                "Username",
                value=info["username"],
                key="setup_tok_username",
            )
            chosen_pw = st.text_input("New Password (min 8 chars)", type="password", key="setup_tok_pw1")
            chosen_pw2 = st.text_input("Confirm New Password", type="password", key="setup_tok_pw2")
            submitted = st.form_submit_button("Activate Account", type="primary")

        if submitted:
            if chosen_pw != chosen_pw2:
                st.error("Passwords do not match.")
            else:
                try:
                    redeem_invite_token(setup_token, chosen_pw, username=chosen_username)
                    st.query_params.clear()
                    st.success("Account activated! Please sign in with your username and new password.")
                except ValueError as exc:
                    st.error(str(exc))


def main() -> None:
    if str(st.query_params.get("health", "")).strip() == "1":
        st.json(get_health_status())
        return

    setup_token = str(
        st.query_params.get("setup_token", "") or st.query_params.get("invite_token", "") or ""
    ).strip()
    if setup_token and st.session_state.get("user") is None:
        _render_setup_token_page(setup_token)
        return

    user = st.session_state.get("user")
    if user is None:
        sid_qp = str(st.query_params.get("_sid", "") or "").strip()
        if sid_qp:
            from core.auth import restore_session_from_token

            restored = restore_session_from_token(sid_qp)
            if restored is not None:
                st.session_state.user = restored
                st.session_state["session_token"] = sid_qp
                st.session_state["last_activity_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                user = restored
            else:
                st.query_params.pop("_sid", None)

    if user is not None:
        last_act = st.session_state.get("last_activity_utc")
        if last_act is not None and is_session_expired(last_act):
            _clear_app_session()
            st.session_state["session_timeout_notice"] = (
                "Your session timed out after 30 minutes of inactivity. Please log in again."
            )
            st.rerun()
        st.session_state["last_activity_utc"] = datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    if "session_timeout_notice" in st.session_state:
        st.warning(st.session_state.pop("session_timeout_notice"))

    if user is None:
        view_qp = str(st.query_params.get("view", "") or "").strip().lower()
        if view_qp in ("transparency", "privacy"):
            render_secondary_page(view_qp)
        else:
            render_auth_page()
        return

    render_topbar(user)

    if user.get("must_change_password"):
        render_forced_password_change(user)
        return

    render_notification_center(user)

    role = user["role"]

    if role in ("employee", "admin", "super_admin", "state_head"):
        _show_default_password_warning()

    if role == "user":
        from ui.citizen import render_citizen_page
        render_citizen_page(user)

    elif role == "employee":
        from ui.employee import render_employee_page
        render_employee_page(user)

    elif role == "admin":
        from ui.admin import render_admin_page
        render_admin_page(user)

    elif role == "super_admin":
        from ui.super_admin import render_super_admin_page
        render_super_admin_page(user)

    elif role == "state_head":
        from ui.state_head import render_state_head_page
        render_state_head_page(user)

    else:
        st.error(f"Unknown role: {html.escape(str(role))}. Please contact support.")


if __name__ == "__main__":
    main()
