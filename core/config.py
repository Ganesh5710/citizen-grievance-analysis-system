"""
Configuration loader reading environment variables (.env) with Streamlit st.secrets fallback.
"""

import os
from pathlib import Path
import sys

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _lookup_setting(key: str) -> str | None:
    val = os.environ.get(key)
    if val is not None and val != "":
        return val
    # Only consult st.secrets when Streamlit is already active to avoid bare-mode warnings in CLI/tests.
    st_mod = sys.modules.get("streamlit")
    if st_mod is not None:
        try:
            secrets_obj = getattr(st_mod, "secrets", None)
            if secrets_obj is not None and key in secrets_obj:
                secret_val = secrets_obj[key]
                if secret_val is not None and str(secret_val) != "":
                    return str(secret_val)
        except Exception:
            return None
    return None


def get_env_str(key: str, default: str = "") -> str:
    val = _lookup_setting(key)
    return default if val is None or val == "" else val


def get_env_int(key: str, default: int) -> int:
    val = _lookup_setting(key)
    if val is None or val == "":
        return default
    try:
        return int(val)
    except ValueError:
        return default


def get_env_float(key: str, default: float) -> float:
    val = _lookup_setting(key)
    if val is None or val == "":
        return default
    try:
        return float(val)
    except ValueError:
        return default


def get_env_bool(key: str, default: bool = False) -> bool:
    val = _lookup_setting(key)
    if val is None or val == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")
