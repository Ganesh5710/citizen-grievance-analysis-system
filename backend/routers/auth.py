"""
Authentication, registration, Email OTP, password reset, invite redemption, and preference routes.
"""

from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from backend.deps import (
    clear_session_cookie,
    ensure_locations_bootstrapped,
    extract_session_token,
    get_current_user,
    get_optional_user,
    sanitize_user,
    set_session_cookie,
)
from core.auth import (
    authenticate_user,
    change_own_password,
    confirm_password_reset,
    create_persistent_session,
    get_invite_token_info,
    redeem_invite_token,
    register,
    request_password_reset,
    requires_login_otp,
    revoke_session_token,
    send_email_otp,
    update_own_preferences,
    verify_email_otp,
)
from core.auth.helpers import _USER_SELECT, _hydrate_user_in_conn
from core.config import get_secret_or_env
import core.database as _db
from core.moderation import generate_captcha_challenge, is_captcha_enabled

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _get_signing_key() -> bytes:
    """Return a cross-worker HMAC signing key from config/secrets or persisted DB row."""
    configured = get_secret_or_env("CGS_AUTH_SECRET", "").strip()
    if configured:
        return hashlib.sha256(configured.encode("utf-8")).digest()
    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT window_start FROM password_reset_rate_limits WHERE identifier = '__cgs_hmac_secret__'"
        ).fetchone()
        if row is not None and row["window_start"]:
            return hashlib.sha256(str(row["window_start"]).encode("utf-8")).digest()
        secret_val = secrets.token_hex(32)
        conn.execute(
            """
            INSERT INTO password_reset_rate_limits (identifier, attempt_count, window_start)
            VALUES ('__cgs_hmac_secret__', 0, ?)
            ON CONFLICT(identifier) DO NOTHING
            """,
            (secret_val,),
        )
        row2 = conn.execute(
            "SELECT window_start FROM password_reset_rate_limits WHERE identifier = '__cgs_hmac_secret__'"
        ).fetchone()
        final_val = str(row2["window_start"]) if row2 is not None else secret_val
        return hashlib.sha256(final_val.encode("utf-8")).digest()


def _sign_token_payload(payload: dict[str, Any], *, ttl_seconds: int = 600) -> str:
    data = {**payload, "exp": int(time.time()) + int(ttl_seconds)}
    raw_b = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw_b).decode("ascii").rstrip("=")
    sig = hmac.new(_get_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_signed_token(token: str | None) -> dict[str, Any] | None:
    if not isinstance(token, str) or "." not in token:
        return None
    b64, sig = token.strip().split(".", 1)
    expected = hmac.new(_get_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(data, dict) or int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=150)
    password: str = Field(..., min_length=1, max_length=256)
    device_id: str = "web-browser"


class StaffOtpVerifyRequest(BaseModel):
    challenge_token: str = Field(..., min_length=10)
    otp_code: str = Field(..., min_length=4, max_length=12)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=80)
    full_name: str = Field(..., min_length=2, max_length=150)
    email: str = Field(..., min_length=3, max_length=180)
    phone: str = ""
    password: str = Field(..., min_length=8, max_length=256)
    captcha_token: str | None = None
    captcha_answer: str | None = None


class VerifySignupOtpRequest(BaseModel):
    email: str
    otp_code: str


class PasswordResetRequest(BaseModel):
    identifier: str = Field(..., min_length=1, max_length=180)


class PasswordResetConfirmRequest(BaseModel):
    identifier: str = Field(..., min_length=1, max_length=180)
    code: str = Field(..., min_length=4, max_length=12)
    new_password: str = Field(..., min_length=8, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


class PreferencesUpdateRequest(BaseModel):
    preferred_language: str | None = None
    phone: str | None = None
    email: str | None = None
    email_notifications: bool | None = None
    in_app_notifications: bool | None = None


class RedeemInviteRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=80)
    new_password: str = Field(..., min_length=8, max_length=256)


@router.get("/me")
def auth_me(user: dict[str, Any] | None = Depends(get_optional_user)) -> dict[str, Any]:
    return {
        "user": user,
        "default_pw_active": _db.has_pending_seed_password_reset(),
        "captcha_enabled": is_captcha_enabled(),
    }


@router.get("/captcha")
def auth_captcha() -> dict[str, Any]:
    if not is_captcha_enabled():
        return {"enabled": False, "question": None, "token": None}
    q_str, answer = generate_captcha_challenge()
    token = _sign_token_payload({"kind": "captcha", "ans": str(answer)}, ttl_seconds=600)
    return {"enabled": True, "question": q_str, "token": token}


@router.post("/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    user, login_err = authenticate_user(payload.username.strip(), payload.password)
    if not user:
        raise HTTPException(
            status_code=401,
            detail=login_err or "Wrong email or password",
        )

    dev_id = payload.device_id or "web-browser"
    if requires_login_otp(user, device_id=dev_id):
        if not (user.get("email") or "").strip():
            raise HTTPException(
                status_code=403,
                detail="Staff email OTP verification is required, but no official email is configured on this account.",
            )
        otp_info = send_email_otp(user["email"], "login_staff", user_id=user["id"])
        challenge_token = _sign_token_payload(
            {
                "kind": "staff_otp",
                "uid": int(user["id"]),
                "email": user["email"],
                "device_id": dev_id,
            },
            ttl_seconds=600,
        )
        return {
            "requires_otp": True,
            "challenge_token": challenge_token,
            "email": user["email"],
            "role": user["role"],
            "dev_otp": otp_info.get("dev_otp"),
            "user": None,
        }

    client_ip = request.client.host if request.client else ""
    tok = create_persistent_session(user["id"], device_id=dev_id, ip_address=client_ip)
    set_session_cookie(response, request, tok)
    return {
        "requires_otp": False,
        "user": sanitize_user(user),
        "token": tok,
    }


@router.post("/login/verify-otp")
def auth_verify_staff_otp(payload: StaffOtpVerifyRequest, request: Request, response: Response) -> dict[str, Any]:
    pending = _verify_signed_token(payload.challenge_token)
    if not pending or pending.get("kind") != "staff_otp":
        raise HTTPException(status_code=400, detail="Login OTP session expired. Please sign in again.")
    res = verify_email_otp(pending["email"], "login_staff", payload.otp_code.strip())
    if res.get("user_id") is not None and int(res["user_id"]) != int(pending["uid"]):
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    with closing(_db.get_connection()) as conn:
        row = conn.execute(_USER_SELECT + " WHERE u.id = ? AND u.is_active = 1", (int(pending["uid"]),)).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="Account deactivated")
        authed_user = sanitize_user(_hydrate_user_in_conn(conn, row)) or {}
    client_ip = request.client.host if request.client else ""
    tok = create_persistent_session(
        authed_user["id"],
        device_id=pending.get("device_id", "web-browser"),
        ip_address=client_ip,
    )
    set_session_cookie(response, request, tok)
    return {"user": authed_user, "token": tok}


@router.post("/logout")
def auth_logout(request: Request, response: Response) -> dict[str, bool]:
    tok = extract_session_token(request)
    if tok:
        revoke_session_token(tok)
    clear_session_cookie(response)
    return {"ok": True}


@router.post("/register")
def auth_register(payload: RegisterRequest) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    if is_captcha_enabled():
        cap_data = _verify_signed_token(payload.captcha_token)
        if not cap_data or cap_data.get("kind") != "captcha":
            raise ValueError("Security arithmetic check is required or expired.")
        ans_clean = (payload.captcha_answer or "").strip()
        if not ans_clean or not hmac.compare_digest(ans_clean, str(cap_data.get("ans", ""))):
            raise ValueError("Security arithmetic answer is incorrect. Please try again.")

    user = register(
        payload.username.strip(),
        payload.full_name.strip(),
        payload.password,
        phone=payload.phone.strip(),
        email=payload.email.strip(),
        require_email=True,
    )
    otp_res = send_email_otp(user["email"], "signup", user_id=user["id"])
    return {
        "user": sanitize_user(user),
        "email": user["email"],
        "dev_otp": otp_res.get("dev_otp"),
        "warning_duplicate_mobile": bool(user.get("warning_duplicate_mobile")),
    }


@router.post("/register/verify-otp")
def auth_verify_signup_otp(payload: VerifySignupOtpRequest) -> dict[str, Any]:
    verify_email_otp(payload.email.strip(), "signup", payload.otp_code.strip())
    return {"verified": True, "message": "Email verified. You can now sign in."}


@router.post("/password-reset/request")
def auth_request_password_reset(payload: PasswordResetRequest) -> dict[str, str]:
    msg = request_password_reset(payload.identifier.strip())
    return {"message": msg}


@router.post("/password-reset/confirm")
def auth_confirm_password_reset(payload: PasswordResetConfirmRequest) -> dict[str, str]:
    confirm_password_reset(payload.identifier.strip(), payload.code.strip(), payload.new_password)
    return {"message": "Password reset successfully. You can now sign in."}


@router.post("/change-password")
def auth_change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    updated = change_own_password(
        user,
        payload.current_password,
        payload.new_password,
        current_session_token=extract_session_token(request),
    )
    return {"user": sanitize_user(updated), "default_pw_active": _db.has_pending_seed_password_reset()}


@router.put("/preferences")
def auth_update_preferences(
    payload: PreferencesUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    updated = update_own_preferences(
        user,
        preferred_language=payload.preferred_language,
        phone=payload.phone,
        email=payload.email,
        email_notifications=payload.email_notifications,
        in_app_notifications=payload.in_app_notifications,
    )
    return {"user": sanitize_user(updated)}


@router.get("/invite/{token}")
def auth_get_invite(token: str) -> dict[str, Any]:
    info = get_invite_token_info(token.strip())
    if info is None:
        raise HTTPException(status_code=404, detail="This setup link is invalid, expired, or has already been used.")
    return info


@router.post("/invite/{token}/redeem")
def auth_redeem_invite(token: str, payload: RedeemInviteRequest) -> dict[str, Any]:
    redeem_invite_token(token.strip(), payload.new_password, username=payload.username.strip())
    return {"activated": True, "message": "Account activated! Please sign in with your username and new password."}
