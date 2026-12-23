"""
Authentication, registration, Email OTP, password reset, invite redemption, and preference routes.
"""

from __future__ import annotations

import secrets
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
import core.database as _db
from core.moderation import generate_captcha_challenge, is_captcha_enabled, verify_captcha_answer
from core.security import hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Short-lived in-memory challenge store for optional arithmetic CAPTCHA & pending staff OTP tokens
_CAPTCHA_SALT = secrets.token_hex(16)
_PENDING_STAFF_LOGINS: dict[str, dict[str, Any]] = {}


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
    digest, salt = hash_password(f"{_CAPTCHA_SALT}:{answer}")
    return {"enabled": True, "question": q_str, "token": f"{salt}.{digest}"}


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
        challenge_token = secrets.token_urlsafe(24)
        _PENDING_STAFF_LOGINS[challenge_token] = {
            "user": sanitize_user(user),
            "email": user["email"],
            "role": user["role"],
            "device_id": dev_id,
        }
        # Bound cache size
        if len(_PENDING_STAFF_LOGINS) > 500:
            _PENDING_STAFF_LOGINS.pop(next(iter(_PENDING_STAFF_LOGINS)), None)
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
    pending = _PENDING_STAFF_LOGINS.get(payload.challenge_token)
    if not pending:
        raise HTTPException(status_code=400, detail="Login OTP session expired. Please sign in again.")
    verify_email_otp(pending["email"], "login_staff", payload.otp_code.strip())
    _PENDING_STAFF_LOGINS.pop(payload.challenge_token, None)
    authed_user = dict(pending["user"])
    authed_user["email_verified"] = True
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
        if not payload.captcha_token or "." not in payload.captcha_token:
            raise ValueError("Security arithmetic check is required.")
        salt, digest = payload.captcha_token.split(".", 1)
        ans_clean = (payload.captcha_answer or "").strip()
        if not ans_clean or not verify_captcha_answer(0, ans_clean if ans_clean.lstrip("-").isdigit() else None):
            pass
        if not verify_password(f"{_CAPTCHA_SALT}:{ans_clean}", digest, salt):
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
