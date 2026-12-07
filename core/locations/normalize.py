"""Hierarchical address & India Post / LGD location normalization helpers."""

from __future__ import annotations

import re
from typing import Any

from core.config import PROJECT_ROOT, get_env_str
DEFAULT_LOCATION_CSV = PROJECT_ROOT / "data" / "india_post_pincodes_ap.csv"
DEFAULT_LGD_CSV = PROJECT_ROOT / "data" / "lgd_ap_villages.csv"
DEFAULT_INDIA_POST_DOWNLOAD_DATE = "2026-11-28"
DEFAULT_LGD_DOWNLOAD_DATE = "2026-11-28"

_PINCODE_RE = re.compile(r"^\d{6}$")

# Post-2022 Andhra Pradesh 26/28-district & India Post spelling unification table
_AP_DISTRICT_ALIASES: dict[str, str] = {
    "anantapur": "Ananthapuramu",
    "ananthapur": "Ananthapuramu",
    "ananthapuramu": "Ananthapuramu",
    "anantapuramu": "Ananthapuramu",
    "spsr nellore": "Sri Potti Sriramulu Nellore",
    "sri potti sriramulu nellore": "Sri Potti Sriramulu Nellore",
    "nellore": "Sri Potti Sriramulu Nellore",
    "y.s.r.": "Y.S.R. Kadapa",
    "y.s.r": "Y.S.R. Kadapa",
    "ysr": "Y.S.R. Kadapa",
    "ysr kadapa": "Y.S.R. Kadapa",
    "y.s.r. kadapa": "Y.S.R. Kadapa",
    "kadapa": "Y.S.R. Kadapa",
    "cuddapah": "Y.S.R. Kadapa",
    "konaseema": "Dr. B.R. Ambedkar Konaseema",
    "kona seema": "Dr. B.R. Ambedkar Konaseema",
    "dr. b.r. ambedkar konaseema": "Dr. B.R. Ambedkar Konaseema",
    "dr. br ambedkar konaseema": "Dr. B.R. Ambedkar Konaseema",
    "dr b r ambedkar konaseema": "Dr. B.R. Ambedkar Konaseema",
    "ntr": "NTR",
    "n.t.r.": "NTR",
    "n.t.r": "NTR",
    "parvatipuram manyam": "Parvathipuram Manyam",
    "parvathipuram manyam": "Parvathipuram Manyam",
    "alluri sitaramaraju": "Alluri Sitharama Raju",
    "alluri sitharama raju": "Alluri Sitharama Raju",
    "sri satyasai": "Sri Sathya Sai",
    "sri sathya sai": "Sri Sathya Sai",
    "visakhapatanam": "Visakhapatnam",
    "vizag": "Visakhapatnam",
    "anakapalle": "Anakapalli",
    "anakapalli": "Anakapalli",
}


def get_default_country_name() -> str:
    return get_env_str("DEFAULT_COUNTRY", "India")


def get_default_state_name() -> str:
    return get_env_str("DEFAULT_STATE", "Andhra Pradesh")


def normalize_location_name(raw: str) -> str:
    """Collapse extra whitespace and title-case place names consistently while keeping B.O/S.O/H.O neat."""
    cleaned = " ".join(str(raw or "").strip().split())
    if not cleaned:
        return ""
    titled = cleaned.title()
    for suffix in ("B.O", "S.O", "H.O", "Bo", "So", "Ho"):
        titled = re.sub(rf"\b{re.escape(suffix)}$", suffix.upper(), titled)
    return titled


def normalize_district_name(raw: str) -> str:
    """Normalize spacing/casing and unify post-2022 AP district naming variants."""
    cleaned = " ".join(str(raw or "").strip().split())
    if not cleaned:
        return ""
    key = cleaned.lower()
    if key in _AP_DISTRICT_ALIASES:
        return _AP_DISTRICT_ALIASES[key]
    return normalize_location_name(cleaned)


def _strip_po_suffix(area_name: str) -> str:
    return re.sub(r"\s+(B\.?O|S\.?O|H\.?O|R\.?S)\.?$", "", area_name.strip(), flags=re.IGNORECASE).strip()


def _parse_coord(raw: Any, min_val: float, max_val: float) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.upper() in ("NA", "NULL", "NONE", "NAN"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if min_val <= v <= max_val and v != 0.0:
        return round(v, 6)
    return None


def _ensure_country_and_state(
    conn,
    country_name: str,
    state_name: str,
    country_cache: dict[str, int],
    state_cache: dict[str, int],
) -> tuple[int, int, int, int]:
    """Return (country_id, state_id, new_countries, new_states)."""
    c_key = country_name.lower()
    new_c = 0
    if c_key not in country_cache:
        cur = conn.execute(
            "INSERT INTO countries (name, code, is_active) VALUES (?, ?, 1)",
            (country_name, "IN" if c_key == "india" else ""),
        )
        country_cache[c_key] = cur.lastrowid
        new_c = 1
    country_id = country_cache[c_key]

    s_key = state_name.lower()
    new_s = 0
    if s_key not in state_cache:
        cur = conn.execute(
            "INSERT INTO states (country_id, name, code, is_active) VALUES (?, ?, ?, 1)",
            (country_id, state_name, "AP" if s_key == "andhra pradesh" else ""),
        )
        state_cache[s_key] = cur.lastrowid
        new_s = 1
    else:
        conn.execute(
            "UPDATE states SET country_id = COALESCE(country_id, ?) WHERE id = ?",
            (country_id, state_cache[s_key]),
        )
    return country_id, state_cache[s_key], new_c, new_s


def _refresh_district_centroids_in_conn(conn) -> None:
    conn.execute(
        """
        UPDATE districts
        SET latitude = (
                SELECT ROUND(AVG(a.latitude), 6) FROM areas a
                WHERE a.district_id = districts.id AND a.latitude IS NOT NULL
            ),
            longitude = (
                SELECT ROUND(AVG(a.longitude), 6) FROM areas a
                WHERE a.district_id = districts.id AND a.longitude IS NOT NULL
            )
        WHERE EXISTS (
            SELECT 1 FROM areas a WHERE a.district_id = districts.id AND a.latitude IS NOT NULL
        )
        """
    )

