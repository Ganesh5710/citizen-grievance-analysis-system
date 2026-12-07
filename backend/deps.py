"""
Shared FastAPI dependencies: session cookie / bearer authentication and one-time location bootstrap.
"""

from __future__ import annotations

import threading
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

from core.auth import restore_session_from_token
from core.locations import (
    DEFAULT_LGD_CSV,
    DEFAULT_LOCATION_CSV,
    get_location_stats,
    load_all_default_locations,
    load_lgd_villages_csv,
)

SESSION_COOKIE_NAME = "cgs_sid"

_BOOTSTRAP_LOCK = threading.Lock()
_BOOTSTRAPPED = False


def ensure_locations_bootstrapped() -> None:
    """Auto-load official AP India Post pincodes & LGD villages once per process if empty."""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAPPED:
            return
        try:
            stats = get_location_stats()
            if stats["states"] == 0 and DEFAULT_LOCATION_CSV.exists():
                load_all_default_locations()
            elif stats.get("towns_villages", 0) == 0 and DEFAULT_LGD_CSV.exists():
                load_lgd_villages_csv(DEFAULT_LGD_CSV)
        except Exception:
            pass
        _BOOTSTRAPPED = True


def sanitize_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    """Strip sensitive credential internals before serializing a user dict."""
    if not isinstance(user, dict):
        return None
    out = dict(user)
    out.pop("password_hash", None)
    out.pop("salt", None)
    return out


def extract_session_token(request: Request) -> str | None:
    """Extract session token from HttpOnly cookie first, then Authorization: Bearer."""
    cookie_tok = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_tok and cookie_tok.strip():
        return cookie_tok.strip()
    auth_hdr = request.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok
    return None


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    """Attach HttpOnly session cookie (secure when served over HTTPS)."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=(proto == "https"),
        max_age=12 * 3600,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def get_optional_user(request: Request) -> dict[str, Any] | None:
    """Return authenticated user dict if valid session exists, else None."""
    ensure_locations_bootstrapped()
    tok = extract_session_token(request)
    if not tok:
        return None
    user = restore_session_from_token(tok)
    return sanitize_user(user)


def get_current_user(user: dict[str, Any] | None = Depends(get_optional_user)) -> dict[str, Any]:
    """Require an authenticated active session."""
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return user
