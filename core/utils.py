"""
Shared date/time, text normalization, and input validation helpers.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,19}$")
_COMMON_PASSWORDS = frozenset({
    "password",
    "password123",
    "12345678",
    "123456789",
    "qwerty123",
    "admin123",
    "welcome1",
    "letmein1",
})


def utc_now(now: datetime | None = None) -> datetime:
    """Return a timezone-aware UTC datetime."""
    if now is None:
        return datetime.now(timezone.utc)
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a datetime in canonical ISO 8601 UTC ('YYYY-MM-DDTHH:MM:SSZ')."""
    return utc_now(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now_str(now: datetime | None = None) -> str:
    """Return current (or given) UTC timestamp formatted as 'YYYY-MM-DDTHH:MM:SSZ'."""
    return format_utc(utc_now(now))


def parse_utc(val: str | None) -> datetime | None:
    """Parse ISO 8601 / SQLite UTC timestamp strings (with space/T, microseconds, Z, or offset) to UTC datetime."""
    if not val or not isinstance(val, str):
        return None
    raw = val.strip()
    if not raw:
        return None
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def normalize_person_name(name: str | None) -> str:
    """Collapse internal whitespace, trim edges, and format into normal title case."""
    collapsed = " ".join(str(name or "").split())
    if not collapsed:
        return ""
    parts: list[str] = []
    for token in collapsed.split(" "):
        if len(token) == 1:
            parts.append(token.upper())
        else:
            parts.append(token[0].upper() + token[1:].lower())
    return " ".join(parts)


def validate_username(username: str) -> str:
    """Validate username: starts with a letter, 3-20 chars, letters/digits/underscore only."""
    clean = str(username or "").strip()
    if not USERNAME_RE.match(clean):
        raise ValueError(
            "Username must be 3-20 characters, start with a letter, and contain only letters, digits, or underscores."
        )
    return clean


def validate_password_strength(password: str, *, field_name: str = "Password") -> None:
    """Enforce password length (8-128) and character diversity."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError(f"{field_name} must be at least 8 characters long.")
    if len(password) > 128:
        raise ValueError(f"{field_name} must not exceed 128 characters.")
    if password.strip().lower() in _COMMON_PASSWORDS:
        raise ValueError(f"{field_name} is too common. Choose a stronger password.")
    has_upper = any(ch.isupper() for ch in password)
    has_lower = any(ch.islower() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_special = any(not ch.isalnum() for ch in password)
    if not (has_upper and has_lower and (has_digit or has_special)):
        raise ValueError(
            f"{field_name} must include uppercase, lowercase, and at least one number or symbol."
        )
