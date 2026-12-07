"""
Cryptographic password hashing (Argon2id with PBKDF2 legacy verification),
temporary password generation, and text sanitization.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

PBKDF2_ITERATIONS = 260_000
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ARGON2_HASHER = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)


def hash_password(password: str) -> tuple[str, str]:
    """Return (argon2id_hash, marker) for storage in password_hash/salt columns."""
    return _ARGON2_HASHER.hash(password), "argon2id"


def verify_password(password: str, password_hash: str, salt_hex: str) -> bool:
    """Constant-time password verification supporting Argon2id and legacy PBKDF2-HMAC-SHA256."""
    if not password_hash:
        return False
    if password_hash.startswith("$argon2"):
        try:
            return _ARGON2_HASHER.verify(password_hash, password)
        except (VerifyMismatchError, InvalidHashError, ValueError):
            return False
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return hmac.compare_digest(dk.hex(), password_hash)


def needs_password_rehash(password_hash: str) -> bool:
    """Return True if a stored hash uses legacy PBKDF2 or outdated Argon2 parameters."""
    if not password_hash or not password_hash.startswith("$argon2"):
        return True
    try:
        return _ARGON2_HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def generate_temp_password(length: int = 12) -> str:
    """Generate a random temporary password containing upper, lower, digit, and symbol."""
    if length < 8:
        length = 8
    upper = secrets.choice(string.ascii_uppercase)
    lower = secrets.choice(string.ascii_lowercase)
    digit = secrets.choice(string.digits)
    symbol = secrets.choice("!@#$%^&*")
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    rest = [secrets.choice(alphabet) for _ in range(length - 4)]
    chars = [upper, lower, digit, symbol, *rest]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def sanitize_text(value: str | None, max_length: int = 2000, field_name: str = "Input") -> str:
    """Strip surrounding whitespace and unsafe ASCII control characters, enforcing max_length."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text.")
    cleaned = _CONTROL_CHARS_RE.sub("", value).strip()
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned
