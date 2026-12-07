"""CSV & LGD dataset loaders for location taxonomy."""

from __future__ import annotations

from contextlib import closing
import csv
import json
from pathlib import Path
from typing import Any

import core.database as _db
from core.permissions import require
from .normalize import (
    DEFAULT_INDIA_POST_DOWNLOAD_DATE,
    DEFAULT_LGD_CSV,
    DEFAULT_LGD_DOWNLOAD_DATE,
    DEFAULT_LOCATION_CSV,
    _PINCODE_RE,
    _ensure_country_and_state,
    _parse_coord,
    _refresh_district_centroids_in_conn,
    _strip_po_suffix,
    get_default_country_name,
    get_default_state_name,
    normalize_district_name,
    normalize_location_name,
)

def load_locations_from_csv(
    csv_path: str | Path | None = None,
    *,
    default_country: str | None = None,
    default_state: str | None = None,
    download_date: str | None = None,
    filter_to_default_state: bool = True,
) -> dict[str, Any]:
    """
    Idempotently load countries, states, districts, optional mandals, areas, and pincodes
    from an official India Post / data.gov.in CSV placed in data/.
    Does NOT invent location data. Missing mandal columns are cleanly skipped and logged.
    """
    src = Path(csv_path) if csv_path else DEFAULT_LOCATION_CSV
    if not src.exists():
        raise FileNotFoundError(f"Location CSV not found: {src}")

    target_country_norm = normalize_location_name(default_country or get_default_country_name()) or "India"
    target_state_norm = normalize_location_name(default_state or get_default_state_name())
    dl_date = (download_date or DEFAULT_INDIA_POST_DOWNLOAD_DATE).strip()

    with open(src, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        raw_fields = list(reader.fieldnames or [])
        lower_to_orig = {col.strip().lower(): col for col in raw_fields}

        def _find_col(*candidates: str) -> str | None:
            for c in candidates:
                if c in lower_to_orig:
                    return lower_to_orig[c]
            return None

        col_country = _find_col("countryname", "country", "country_name")
        col_state = _find_col("statename", "state", "state_name")
        col_dist = _find_col("district", "districtname", "district_name")
        col_mandal = _find_col("mandal", "mandalname", "taluk", "taluka", "subdistrict", "block")
        col_area = _find_col("officename", "office_name", "area", "area_name", "village", "postoffice")
        col_pin = _find_col("pincode", "pin", "pin_code")
        col_lat = _find_col("latitude", "lat")
        col_lon = _find_col("longitude", "lon", "lng")

        if not col_dist or not col_area or not col_pin:
            raise ValueError(
                f"CSV missing required location columns (district/area/pincode). Found: {raw_fields}"
            )

        rows = list(reader)

    mandal_present = col_mandal is not None
    skipped_reasons: dict[str, int] = {}
    skipped_samples: list[dict[str, Any]] = []
    total_rows = len(rows)

    def _record_skip(row_idx: int, reason: str, raw_row: dict) -> None:
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
        if len(skipped_samples) < 50:
            skipped_samples.append({
                "row": row_idx,
                "reason": reason,
                "pincode": str(raw_row.get(col_pin, "")),
                "district": str(raw_row.get(col_dist, "")),
                "area": str(raw_row.get(col_area, "")),
            })

    loaded_countries = 0
    loaded_states = 0
    loaded_districts = 0
    loaded_mandals = 0
    loaded_areas = 0
    loaded_pincodes = 0
    processed_valid = 0

    with closing(_db.get_connection()) as conn, conn:
        country_cache: dict[str, int] = {
            r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM countries").fetchall()
        }
        state_cache: dict[str, int] = {
            r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM states").fetchall()
        }
        dist_cache: dict[tuple[int, str], int] = {
            (r["state_id"], normalize_district_name(r["name"]).lower()): r["id"]
            for r in conn.execute("SELECT id, state_id, name FROM districts").fetchall()
        }
        mandal_cache: dict[tuple[int, str], int] = {
            (r["district_id"], r["name"].lower()): r["id"]
            for r in conn.execute("SELECT id, district_id, name FROM mandals").fetchall()
        }
        area_cache: dict[tuple[int, str], int] = {
            (r["district_id"], r["name"].lower()): r["id"]
            for r in conn.execute("SELECT id, district_id, name FROM areas").fetchall()
        }
        pin_cache: set[tuple[str, int]] = {
            (r["pincode"], r["area_id"])
            for r in conn.execute("SELECT pincode, area_id FROM pincodes").fetchall()
        }

        for row_num, row in enumerate(rows, start=2):
            raw_pin = str(row.get(col_pin) or "").strip()
            if not _PINCODE_RE.match(raw_pin):
                _record_skip(row_num, "invalid_pincode", row)
                continue

            raw_country = row.get(col_country) if col_country else target_country_norm
            country_name = normalize_location_name(raw_country or "") or target_country_norm

            raw_state = row.get(col_state) if col_state else target_state_norm
            state_name = normalize_location_name(raw_state or "")
            if not state_name:
                _record_skip(row_num, "missing_state", row)
                continue

            if filter_to_default_state and state_name.lower() != target_state_norm.lower():
                _record_skip(row_num, "filtered_other_state", row)
                continue

            dist_name = normalize_district_name(row.get(col_dist) or "")
            if not dist_name or dist_name.upper() in ("NA", "NULL", "NONE"):
                _record_skip(row_num, "missing_district", row)
                continue

            area_name = normalize_location_name(row.get(col_area) or "")
            if not area_name or area_name.upper() in ("NA", "NULL", "NONE"):
                _record_skip(row_num, "missing_area", row)
                continue

            lat = _parse_coord(row.get(col_lat) if col_lat else None, -90.0, 90.0)
            lon = _parse_coord(row.get(col_lon) if col_lon else None, -180.0, 180.0)

            _cid, state_id, nc, ns = _ensure_country_and_state(
                conn, country_name, state_name, country_cache, state_cache
            )
            loaded_countries += nc
            loaded_states += ns

            d_key = (state_id, dist_name.lower())
            if d_key not in dist_cache:
                cur = conn.execute(
                    "INSERT INTO districts (state_id, name, is_active) VALUES (?, ?, 1)",
                    (state_id, dist_name),
                )
                dist_cache[d_key] = cur.lastrowid
                loaded_districts += 1
            district_id = dist_cache[d_key]

            mandal_id: int | None = None
            if mandal_present:
                m_raw = normalize_location_name(row.get(col_mandal) or "")
                if m_raw and m_raw.upper() not in ("NA", "NULL", "NONE"):
                    m_key = (district_id, m_raw.lower())
                    if m_key not in mandal_cache:
                        cur = conn.execute(
                            "INSERT INTO mandals (district_id, name, is_active) VALUES (?, ?, 1)",
                            (district_id, m_raw),
                        )
                        mandal_cache[m_key] = cur.lastrowid
                        loaded_mandals += 1
                    mandal_id = mandal_cache[m_key]

            a_key = (district_id, area_name.lower())
            if a_key not in area_cache:
                cur = conn.execute(
                    "INSERT INTO areas (district_id, mandal_id, name, latitude, longitude, is_active) "
                    "VALUES (?, ?, ?, ?, ?, 1)",
                    (district_id, mandal_id, area_name, lat, lon),
                )
                area_cache[a_key] = cur.lastrowid
                loaded_areas += 1
            elif lat is not None and lon is not None:
                conn.execute(
                    "UPDATE areas SET latitude = COALESCE(latitude, ?), "
                    "longitude = COALESCE(longitude, ?) WHERE id = ?",
                    (lat, lon, area_cache[a_key]),
                )
            area_id = area_cache[a_key]

            p_key = (raw_pin, area_id)
            if p_key not in pin_cache:
                conn.execute(
                    "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES (?, ?, ?, ?)",
                    (raw_pin, area_id, district_id, state_id),
                )
                pin_cache.add(p_key)
                loaded_pincodes += 1
            processed_valid += 1

        _refresh_district_centroids_in_conn(conn)

        notes = (
            "Loaded mandal hierarchy from CSV."
            if mandal_present
            else "Skipped mandal level: source CSV lacks mandal/taluk column (load LGD CSV for full hierarchy)."
        )
        conn.execute(
            """
            INSERT INTO location_load_logs
                (source_path, source_dataset, source_download_date, default_state, total_rows,
                 loaded_mandals, loaded_towns_villages, loaded_areas, loaded_pincodes,
                 skipped_rows, skipped_reasons_json, mandal_level_present, notes, loaded_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(src),
                "India Post Pincode Directory (data.gov.in)",
                dl_date,
                target_state_norm,
                total_rows,
                loaded_mandals,
                loaded_areas,
                loaded_pincodes,
                sum(skipped_reasons.values()),
                json.dumps(skipped_reasons),
                1 if mandal_present else 0,
                notes,
                _db.utc_now_str(),
            ),
        )

    return {
        "source_path": str(src),
        "source_dataset": "India Post Pincode Directory (data.gov.in)",
        "source_download_date": dl_date,
        "default_country": target_country_norm,
        "default_state": target_state_norm,
        "total_rows": total_rows,
        "processed_valid_rows": processed_valid,
        "loaded_countries": loaded_countries,
        "loaded_states": loaded_states,
        "loaded_districts": loaded_districts,
        "loaded_mandals": loaded_mandals,
        "loaded_towns_villages": 0,
        "loaded_areas": loaded_areas,
        "loaded_pincodes": loaded_pincodes,
        "skipped_rows": sum(skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
        "skipped_samples": skipped_samples,
        "mandal_level_present": mandal_present,
        "notes": notes,
    }


def load_lgd_villages_csv(
    csv_path: str | Path | None = None,
    *,
    default_country: str | None = None,
    default_state: str | None = None,
    download_date: str | None = None,
    filter_to_default_state: bool = True,
) -> dict[str, Any]:
    """
    Idempotently load Local Government Directory (LGD) District > Sub-district (Mandal) > Town/Village
    hierarchy from data/lgd_ap_villages.csv and link India Post areas sharing exact village names or pincodes.
    """
    src = Path(csv_path) if csv_path else DEFAULT_LGD_CSV
    if not src.exists():
        raise FileNotFoundError(f"LGD village CSV not found: {src}")

    target_country_norm = normalize_location_name(default_country or get_default_country_name()) or "India"
    target_state_norm = normalize_location_name(default_state or get_default_state_name())
    dl_date = (download_date or DEFAULT_LGD_DOWNLOAD_DATE).strip()

    with open(src, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        raw_fields = list(reader.fieldnames or [])
        lower_to_orig = {col.strip().lower(): col for col in raw_fields}

        def _find_col(*candidates: str) -> str | None:
            for c in candidates:
                if c in lower_to_orig:
                    return lower_to_orig[c]
            return None

        col_state = _find_col("state", "statename", "state_name")
        col_dist = _find_col("district", "districtname", "district_name")
        col_mandal = _find_col("mandal", "mandalname", "subdistrict", "sub_district", "taluk", "taluka", "block")
        col_tv = _find_col("village", "villagename", "village_name", "town", "town_village")
        col_lgd_code = _find_col("village code", "village_code", "lgd_code")
        col_pin = _find_col("pincode", "pin", "pin_code")
        col_cat = _find_col("category", "type")

        if not col_dist or not col_mandal or not col_tv:
            raise ValueError(
                f"LGD CSV missing required columns (District/Mandal/Village). Found: {raw_fields}"
            )
        rows = list(reader)

    skipped_reasons: dict[str, int] = {}
    skipped_samples: list[dict[str, Any]] = []
    loaded_districts = 0
    loaded_mandals = 0
    loaded_tvs = 0
    linked_areas = 0
    processed_valid = 0

    def _record_skip(row_idx: int, reason: str, raw_row: dict) -> None:
        skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
        if len(skipped_samples) < 50:
            skipped_samples.append({
                "row": row_idx,
                "reason": reason,
                "district": str(raw_row.get(col_dist, "")),
                "mandal": str(raw_row.get(col_mandal, "")),
                "village": str(raw_row.get(col_tv, "")),
            })

    with closing(_db.get_connection()) as conn, conn:
        country_cache: dict[str, int] = {
            r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM countries").fetchall()
        }
        state_cache: dict[str, int] = {
            r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM states").fetchall()
        }
        dist_cache: dict[tuple[int, str], int] = {
            (r["state_id"], normalize_district_name(r["name"]).lower()): r["id"]
            for r in conn.execute("SELECT id, state_id, name FROM districts").fetchall()
        }
        mandal_cache: dict[tuple[int, str], int] = {
            (r["district_id"], r["name"].lower()): r["id"]
            for r in conn.execute("SELECT id, district_id, name FROM mandals").fetchall()
        }
        tv_cache: dict[tuple[int, int, str], int] = {
            (r["district_id"], r["mandal_id"] or 0, r["name"].lower()): r["id"]
            for r in conn.execute("SELECT id, district_id, mandal_id, name FROM towns_villages").fetchall()
        }

        # Map (district_id, base_name_lower) -> list[area_id] to link PO names matching villages
        area_base_index: dict[tuple[int, str], list[int]] = {}
        for a_row in conn.execute("SELECT id, district_id, name, town_village_id FROM areas").fetchall():
            base = _strip_po_suffix(a_row["name"]).lower()
            area_base_index.setdefault((a_row["district_id"], base), []).append(a_row["id"])

        for row_num, row in enumerate(rows, start=2):
            state_name = normalize_location_name((row.get(col_state) if col_state else None) or target_state_norm)
            if not state_name:
                _record_skip(row_num, "missing_state", row)
                continue
            if filter_to_default_state and state_name.lower() != target_state_norm.lower():
                _record_skip(row_num, "filtered_other_state", row)
                continue

            dist_name = normalize_district_name(row.get(col_dist) or "")
            if not dist_name or dist_name.upper() in ("NA", "NULL", "NONE"):
                _record_skip(row_num, "missing_district", row)
                continue

            mandal_name = normalize_location_name(row.get(col_mandal) or "")
            if not mandal_name or mandal_name.upper() in ("NA", "NULL", "NONE"):
                _record_skip(row_num, "missing_mandal", row)
                continue

            tv_name = normalize_location_name(row.get(col_tv) or "")
            if not tv_name or tv_name.upper() in ("NA", "NULL", "NONE"):
                _record_skip(row_num, "missing_village", row)
                continue

            pin_val = str((row.get(col_pin) if col_pin else "") or "").strip()
            if pin_val and not _PINCODE_RE.match(pin_val):
                pin_val = ""

            _cid, state_id, _, _ = _ensure_country_and_state(
                conn, target_country_norm, state_name, country_cache, state_cache
            )

            d_key = (state_id, dist_name.lower())
            if d_key not in dist_cache:
                cur = conn.execute(
                    "INSERT INTO districts (state_id, name, is_active) VALUES (?, ?, 1)",
                    (state_id, dist_name),
                )
                dist_cache[d_key] = cur.lastrowid
                loaded_districts += 1
            district_id = dist_cache[d_key]

            m_key = (district_id, mandal_name.lower())
            if m_key not in mandal_cache:
                cur = conn.execute(
                    "INSERT INTO mandals (district_id, name, is_active) VALUES (?, ?, 1)",
                    (district_id, mandal_name),
                )
                mandal_cache[m_key] = cur.lastrowid
                loaded_mandals += 1
            mandal_id = mandal_cache[m_key]

            tv_key = (district_id, mandal_id, tv_name.lower())
            if tv_key not in tv_cache:
                lgd_code = str((row.get(col_lgd_code) if col_lgd_code else "") or "").strip()
                cat = str((row.get(col_cat) if col_cat else "") or "").strip()
                cur = conn.execute(
                    """
                    INSERT INTO towns_villages (district_id, mandal_id, name, lgd_code, pincode, category, is_active)
                    VALUES (?, ?, ?, ?, ?, ?, 1)
                    """,
                    (district_id, mandal_id, tv_name, lgd_code, pin_val, cat),
                )
                tv_cache[tv_key] = cur.lastrowid
                loaded_tvs += 1
            tv_id = tv_cache[tv_key]

            # Link India Post post-office areas with matching base name inside same district
            matched_area_ids = area_base_index.get((district_id, tv_name.lower()), [])
            for aid in matched_area_ids:
                cur = conn.execute(
                    "UPDATE areas SET mandal_id = COALESCE(mandal_id, ?), "
                    "town_village_id = COALESCE(town_village_id, ?) WHERE id = ? AND town_village_id IS NULL",
                    (mandal_id, tv_id, aid),
                )
                linked_areas += int(cur.rowcount or 0)
            processed_valid += 1

        _refresh_district_centroids_in_conn(conn)
        notes = (
            f"Loaded LGD sub-districts ({loaded_mandals} new) & towns/villages ({loaded_tvs} new); "
            f"linked {linked_areas} India Post areas."
        )
        conn.execute(
            """
            INSERT INTO location_load_logs
                (source_path, source_dataset, source_download_date, default_state, total_rows,
                 loaded_mandals, loaded_towns_villages, loaded_areas, loaded_pincodes,
                 skipped_rows, skipped_reasons_json, mandal_level_present, notes, loaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 1, ?, ?)
            """,
            (
                str(src),
                "Local Government Directory AP (lgdirectory.gov.in)",
                dl_date,
                target_state_norm,
                len(rows),
                loaded_mandals,
                loaded_tvs,
                linked_areas,
                sum(skipped_reasons.values()),
                json.dumps(skipped_reasons),
                notes,
                _db.utc_now_str(),
            ),
        )

    return {
        "source_path": str(src),
        "source_dataset": "Local Government Directory AP (lgdirectory.gov.in)",
        "source_download_date": dl_date,
        "default_state": target_state_norm,
        "total_rows": len(rows),
        "processed_valid_rows": processed_valid,
        "loaded_districts": loaded_districts,
        "loaded_mandals": loaded_mandals,
        "loaded_towns_villages": loaded_tvs,
        "linked_areas": linked_areas,
        "skipped_rows": sum(skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
        "skipped_samples": skipped_samples,
        "notes": notes,
    }


def load_all_default_locations(*, filter_to_default_state: bool = True) -> dict[str, Any]:
    """Load India Post directory and LGD sub-district/village CSV if present."""
    ip_summary = load_locations_from_csv(filter_to_default_state=filter_to_default_state)
    lgd_summary = None
    if DEFAULT_LGD_CSV.exists():
        lgd_summary = load_lgd_villages_csv(filter_to_default_state=filter_to_default_state)
    return {"india_post": ip_summary, "lgd": lgd_summary}



def reload_locations_admin(
    actor: dict | None,
    csv_path: str | Path | None = None,
    lgd_csv_path: str | Path | None = None,
    filter_to_default_state: bool = True,
) -> dict[str, Any]:
    require(actor, "manage_locations")
    ip_res = load_locations_from_csv(
        csv_path=csv_path,
        filter_to_default_state=filter_to_default_state,
    )
    lgd_src = Path(lgd_csv_path) if lgd_csv_path else DEFAULT_LGD_CSV
    lgd_res = None
    if lgd_src.exists():
        lgd_res = load_lgd_villages_csv(
            csv_path=lgd_src,
            filter_to_default_state=filter_to_default_state,
        )
    return {
        **ip_res,
        "india_post": ip_res,
        "lgd": lgd_res,
        "loaded_mandals": (lgd_res["loaded_mandals"] if lgd_res else ip_res["loaded_mandals"]),
        "loaded_towns_villages": (lgd_res["loaded_towns_villages"] if lgd_res else 0),
    }

