"""Location hierarchy lookups, pincode search, address formatting, and resolution."""

from __future__ import annotations

from contextlib import closing
from typing import Any

import core.database as _db
from core.permissions import require
from .normalize import (
    _PINCODE_RE,
    get_default_country_name,
    get_default_state_name,
)

def get_countries(active_only: bool = True) -> list[dict]:
    sql = "SELECT * FROM countries" + (" WHERE is_active = 1" if active_only else "") + " ORDER BY name"
    with closing(_db.get_connection()) as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]


def get_default_country() -> dict | None:
    target = get_default_country_name().strip().lower()
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            "SELECT * FROM countries WHERE lower(name) = ? AND is_active = 1", (target,)
        ).fetchone()
        if row:
            return dict(row)
        first = conn.execute("SELECT * FROM countries WHERE is_active = 1 ORDER BY id LIMIT 1").fetchone()
    return dict(first) if first else None


def get_states(country_id: int | None = None, active_only: bool = True) -> list[dict]:
    where = []
    params: list[Any] = []
    if country_id is not None:
        where.append("country_id = ?")
        params.append(int(country_id))
    if active_only:
        where.append("is_active = 1")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with closing(_db.get_connection()) as conn:
        return [dict(r) for r in conn.execute(f"SELECT * FROM states{clause} ORDER BY name", params).fetchall()]


def get_default_state(country_id: int | None = None) -> dict | None:
    target = get_default_state_name().strip().lower()
    where_c = " AND country_id = ?" if country_id is not None else ""
    params: list[Any] = [target] + ([int(country_id)] if country_id is not None else [])
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            f"SELECT * FROM states WHERE lower(name) = ? AND is_active = 1{where_c}", params
        ).fetchone()
        if row:
            return dict(row)
        if country_id is not None:
            first = conn.execute(
                "SELECT * FROM states WHERE country_id = ? AND is_active = 1 ORDER BY id LIMIT 1",
                (int(country_id),),
            ).fetchone()
        else:
            first = conn.execute("SELECT * FROM states WHERE is_active = 1 ORDER BY id LIMIT 1").fetchone()
    return dict(first) if first else None


def get_districts(state_id: int | None = None, active_only: bool = True) -> list[dict]:
    where = []
    params: list[Any] = []
    if state_id is not None:
        where.append("state_id = ?")
        params.append(int(state_id))
    if active_only:
        where.append("is_active = 1")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(f"SELECT * FROM districts{clause} ORDER BY name", params).fetchall()
    return [dict(r) for r in rows]


def get_mandals(district_id: int, active_only: bool = True) -> list[dict]:
    where = ["district_id = ?"]
    params: list[Any] = [int(district_id)]
    if active_only:
        where.append("is_active = 1")
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"SELECT * FROM mandals WHERE {' AND '.join(where)} ORDER BY name",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_towns_villages(
    district_id: int | None = None,
    mandal_id: int | None = None,
    active_only: bool = True,
) -> list[dict]:
    where: list[str] = []
    params: list[Any] = []
    if district_id is not None:
        where.append("district_id = ?")
        params.append(int(district_id))
    if mandal_id is not None:
        where.append("mandal_id = ?")
        params.append(int(mandal_id))
    if not where:
        return []
    if active_only:
        where.append("is_active = 1")
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"SELECT * FROM towns_villages WHERE {' AND '.join(where)} ORDER BY name",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_areas(
    district_id: int,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    active_only: bool = True,
) -> list[dict]:
    active_sql = " AND a.is_active = 1" if active_only else ""
    with closing(_db.get_connection()) as conn:
        if town_village_id is not None:
            rows = conn.execute(
                f"""
                SELECT a.*,
                       (SELECT p.pincode FROM pincodes p WHERE p.area_id = a.id ORDER BY p.id LIMIT 1) AS pincode
                FROM areas a
                WHERE a.district_id = ? AND a.town_village_id = ?{active_sql}
                ORDER BY a.name
                """,
                (int(district_id), int(town_village_id)),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
            # Fallback to areas sharing the town/village's mapped pincode inside the same district
            tv_row = conn.execute(
                "SELECT pincode FROM towns_villages WHERE id = ? AND district_id = ?",
                (int(town_village_id), int(district_id)),
            ).fetchone()
            tv_pin = str(tv_row["pincode"] or "").strip() if tv_row else ""
            if tv_pin:
                pin_rows = conn.execute(
                    f"""
                    SELECT DISTINCT a.*, p.pincode AS pincode
                    FROM areas a
                    JOIN pincodes p ON p.area_id = a.id
                    WHERE a.district_id = ? AND p.pincode = ?{active_sql}
                    ORDER BY a.name
                    """,
                    (int(district_id), tv_pin),
                ).fetchall()
                if pin_rows:
                    return [dict(r) for r in pin_rows]
            return []

        if mandal_id is not None:
            rows = conn.execute(
                f"""
                SELECT a.*,
                       (SELECT p.pincode FROM pincodes p WHERE p.area_id = a.id ORDER BY p.id LIMIT 1) AS pincode
                FROM areas a
                WHERE a.district_id = ? AND a.mandal_id = ?{active_sql}
                ORDER BY a.name
                """,
                (int(district_id), int(mandal_id)),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
            # Areas sharing pincodes of towns/villages in that mandal inside the same district
            pin_rows = conn.execute(
                f"""
                SELECT DISTINCT a.*, p.pincode AS pincode
                FROM areas a
                JOIN pincodes p ON p.area_id = a.id
                WHERE a.district_id = ?
                  AND p.pincode IN (
                      SELECT DISTINCT tv.pincode FROM towns_villages tv
                      WHERE tv.district_id = ? AND tv.mandal_id = ? AND COALESCE(tv.pincode, '') <> ''
                  ){active_sql}
                ORDER BY a.name
                """,
                (int(district_id), int(district_id), int(mandal_id)),
            ).fetchall()
            if pin_rows:
                return [dict(r) for r in pin_rows]
            return []

        rows = conn.execute(
            f"""
            SELECT a.*,
                   (SELECT p.pincode FROM pincodes p WHERE p.area_id = a.id ORDER BY p.id LIMIT 1) AS pincode
            FROM areas a
            WHERE a.district_id = ?{active_sql}
            ORDER BY a.name
            """,
            (int(district_id),),
        ).fetchall()
    return [dict(r) for r in rows]


def lookup_pincode(pincode: str) -> dict | None:
    """
    Validate 6-digit pincode and return country, state, district, and matching areas/mandals/villages.
    Returns None if format invalid or pincode absent from pincodes table.
    """
    pin = str(pincode or "").strip()
    if not _PINCODE_RE.match(pin):
        return None
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT p.pincode,
                   COALESCE(co.id, 1) AS country_id, COALESCE(co.name, 'India') AS country_name,
                   s.id AS state_id, s.name AS state_name,
                   d.id AS district_id, d.name AS district_name,
                   m.id AS mandal_id, m.name AS mandal_name,
                   tv.id AS town_village_id, tv.name AS town_village_name,
                   a.id AS area_id, a.name AS area_name,
                   a.latitude, a.longitude
            FROM pincodes p
            JOIN areas a ON a.id = p.area_id
            JOIN districts d ON d.id = a.district_id
            JOIN states s ON s.id = d.state_id
            LEFT JOIN countries co ON co.id = s.country_id
            LEFT JOIN mandals m ON m.id = a.mandal_id
            LEFT JOIN towns_villages tv ON tv.id = a.town_village_id
            WHERE p.pincode = ? AND a.is_active = 1 AND d.is_active = 1 AND s.is_active = 1
            ORDER BY a.name ASC
            """,
            (pin,),
        ).fetchall()
    if not rows:
        return None
    first = rows[0]
    return {
        "pincode": pin,
        "country_id": first["country_id"],
        "country_name": first["country_name"],
        "state_id": first["state_id"],
        "state_name": first["state_name"],
        "district_id": first["district_id"],
        "district_name": first["district_name"],
        "areas": [
            {
                "area_id": r["area_id"],
                "area_name": r["area_name"],
                "mandal_id": r["mandal_id"],
                "mandal_name": r["mandal_name"],
                "town_village_id": r["town_village_id"],
                "town_village_name": r["town_village_name"],
                "latitude": r["latitude"],
                "longitude": r["longitude"],
            }
            for r in rows
        ],
    }


def build_formatted_address(
    *,
    house_no: str = "",
    street: str = "",
    landmark: str = "",
    area_name: str = "",
    town_village_name: str = "",
    mandal_name: str = "",
    district_name: str = "",
    state_name: str = "",
    pincode: str = "",
    country_name: str = "",
    digipin: str = "",
) -> str:
    """Build address summary ('Area, Village, District, State, Pincode' for new forms; preserves legacy prefix if present)."""
    parts: list[str] = []
    for v in (
        house_no,
        street,
        landmark,
        area_name,
        town_village_name,
        district_name,
        state_name,
        pincode,
    ):
        s = str(v or "").strip()
        if s and s not in parts:
            parts.append(s)
    dp_s = str(digipin or "").strip()
    if dp_s:
        parts.append(f"DIGIPIN: {dp_s}")
    return ", ".join(parts)


def resolve_location_selection(
    *,
    pincode: str | None = None,
    country_id: int | None = None,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    area_id: int | None = None,
    house_no: str | None = None,
    street: str | None = None,
    landmark: str | None = None,
    digipin: str | None = None,
) -> dict[str, Any]:
    """
    Validate and resolve location selection from pincode and/or
    country -> state -> district -> (mandal derived from town/village) -> area.
    Accepts empty house_no, street, landmark, and digipin without raising errors.
    Rejects invalid hierarchies or villages lacking a mapped mandal with ValueError.
    """
    _ = (house_no, street, landmark, digipin)
    clean_pin = str(pincode or "").strip()
    def_country = get_default_country()
    default_cid = int(def_country["id"]) if def_country and def_country.get("id") is not None else 1
    default_cname = str(def_country["name"]) if def_country and def_country.get("name") else get_default_country_name()
    eff_input_cid = int(country_id) if country_id is not None else None
    with closing(_db.get_connection()) as conn:
        # 1. Validate Country / State / District / Mandal / TownVillage hierarchy relationships explicitly
        if state_id is not None:
            st_row = conn.execute(
                "SELECT id, country_id, name FROM states WHERE id = ? AND is_active = 1",
                (int(state_id),),
            ).fetchone()
            if st_row is None:
                raise ValueError("Selected state does not exist or is inactive.")
            if eff_input_cid is not None and st_row["country_id"] is not None and int(st_row["country_id"]) != eff_input_cid:
                raise ValueError("Selected state does not belong to the chosen country.")

        d_row = None
        if district_id is not None:
            d_row = conn.execute(
                """
                SELECT d.id, d.state_id, d.name, d.latitude, d.longitude,
                       s.name AS state_name, s.country_id,
                       COALESCE(co.name, 'India') AS country_name
                FROM districts d
                JOIN states s ON s.id = d.state_id
                LEFT JOIN countries co ON co.id = s.country_id
                WHERE d.id = ? AND d.is_active = 1
                """,
                (int(district_id),),
            ).fetchone()
            if d_row is None:
                raise ValueError("Selected district does not exist or is inactive.")
            if state_id is not None and int(d_row["state_id"]) != int(state_id):
                raise ValueError("Selected district does not belong to the chosen state.")
            if eff_input_cid is not None and d_row["country_id"] is not None and int(d_row["country_id"]) != eff_input_cid:
                raise ValueError("Selected district does not belong to the chosen country.")

        m_row = None
        if mandal_id is not None:
            m_row = conn.execute(
                "SELECT id, district_id, name FROM mandals WHERE id = ? AND is_active = 1",
                (int(mandal_id),),
            ).fetchone()
            if m_row is None:
                raise ValueError("Selected mandal/sub-district does not exist or is inactive.")
            if district_id is not None and int(m_row["district_id"]) != int(district_id):
                raise ValueError("Selected mandal/sub-district does not belong to the chosen district.")

        tv_row = None
        if town_village_id is not None:
            tv_row = conn.execute(
                "SELECT id, district_id, mandal_id, name, pincode FROM towns_villages WHERE id = ? AND is_active = 1",
                (int(town_village_id),),
            ).fetchone()
            if tv_row is None:
                raise ValueError("Selected town/village does not exist or is inactive.")
            if district_id is not None and int(tv_row["district_id"]) != int(district_id):
                raise ValueError("Selected town/village does not belong to the chosen district.")
            if mandal_id is not None and tv_row["mandal_id"] is not None and int(tv_row["mandal_id"]) != int(mandal_id):
                raise ValueError("Selected town/village does not belong to the chosen mandal.")
            if mandal_id is None and tv_row["mandal_id"] is None:
                raise ValueError(
                    "The selected town/village does not have a mapped mandal and cannot be saved."
                )

        a_row = None
        if area_id is not None:
            a_row = conn.execute(
                """
                SELECT a.id, a.district_id, a.mandal_id, a.town_village_id, a.name,
                       a.latitude, a.longitude,
                       d.state_id, d.name AS district_name, d.latitude AS d_lat, d.longitude AS d_lon,
                       s.name AS state_name, COALESCE(s.country_id, 1) AS country_id,
                       COALESCE(co.name, 'India') AS country_name,
                       (SELECT p.pincode FROM pincodes p WHERE p.area_id = a.id ORDER BY p.id LIMIT 1) AS area_pincode
                FROM areas a
                JOIN districts d ON d.id = a.district_id
                JOIN states s ON s.id = d.state_id
                LEFT JOIN countries co ON co.id = s.country_id
                WHERE a.id = ? AND a.is_active = 1
                """,
                (int(area_id),),
            ).fetchone()
            if a_row is None:
                raise ValueError("Selected area does not exist or is inactive.")
            if district_id is not None and int(a_row["district_id"]) != int(district_id):
                raise ValueError("Selected area does not belong to the chosen district.")
            if state_id is not None and int(a_row["state_id"]) != int(state_id):
                raise ValueError("Selected area does not belong to the chosen state.")
            if country_id is not None and int(a_row["country_id"]) != int(country_id):
                raise ValueError("Selected area does not belong to the chosen country.")
            if mandal_id is not None and a_row["mandal_id"] is not None and int(a_row["mandal_id"]) != int(mandal_id):
                raise ValueError("Selected area does not belong to the chosen mandal.")
            if town_village_id is not None:
                if a_row["town_village_id"] is not None and int(a_row["town_village_id"]) != int(town_village_id):
                    raise ValueError("Selected area does not belong to the chosen town/village.")

        # 2. Validate Pincode branch (strict cross-check against area / district / state / country)
        if clean_pin:
            if not _PINCODE_RE.match(clean_pin):
                raise ValueError("Pincode must be exactly 6 digits.")
            pin_info = lookup_pincode(clean_pin)
            if pin_info is None:
                raise ValueError(f"Pincode '{clean_pin}' was not found in the India Post directory.")

            if country_id is not None and pin_info["country_id"] != int(country_id):
                raise ValueError(f"Selected country does not match pincode '{clean_pin}'.")
            if state_id is not None and pin_info["state_id"] != int(state_id):
                raise ValueError(f"Selected state does not match pincode '{clean_pin}'.")
            if district_id is not None and pin_info["district_id"] != int(district_id):
                raise ValueError(f"Selected district does not match pincode '{clean_pin}'.")

            pin_areas = pin_info["areas"]
            if mandal_id is not None and any(a.get("mandal_id") is not None for a in pin_areas):
                if not any(
                    a.get("mandal_id") is not None and int(a["mandal_id"]) == int(mandal_id)
                    for a in pin_areas
                ):
                    raise ValueError(f"Selected mandal does not match pincode '{clean_pin}'.")
            if town_village_id is not None and any(a.get("town_village_id") is not None for a in pin_areas):
                if not any(
                    a.get("town_village_id") is not None and int(a["town_village_id"]) == int(town_village_id)
                    for a in pin_areas
                ):
                    raise ValueError(f"Selected town/village does not match pincode '{clean_pin}'.")
            if area_id is not None:
                chosen_area = next((a for a in pin_areas if a["area_id"] == int(area_id)), None)
                if chosen_area is None:
                    raise ValueError(f"Selected area does not belong to pincode '{clean_pin}'.")
            else:
                matching = [
                    a for a in pin_areas
                    if (mandal_id is None or a.get("mandal_id") is None or int(a["mandal_id"]) == int(mandal_id))
                    and (town_village_id is None or a.get("town_village_id") is None or int(a["town_village_id"]) == int(town_village_id))
                ]
                chosen_area = matching[0] if matching else pin_areas[0]

            eff_lat = chosen_area["latitude"]
            eff_lon = chosen_area["longitude"]
            coord_source = "area_centroid" if (eff_lat is not None and eff_lon is not None) else "none"
            if eff_lat is None or eff_lon is None:
                dist_coords = conn.execute(
                    "SELECT latitude, longitude FROM districts WHERE id = ?",
                    (pin_info["district_id"],),
                ).fetchone()
                if dist_coords and dist_coords["latitude"] is not None and dist_coords["longitude"] is not None:
                    eff_lat = dist_coords["latitude"]
                    eff_lon = dist_coords["longitude"]
                    coord_source = "district_centroid"

            eff_tv_id = town_village_id if town_village_id is not None else chosen_area.get("town_village_id")
            eff_tv_name = tv_row["name"] if tv_row else (chosen_area.get("town_village_name") or "")
            eff_m_id = mandal_id if mandal_id is not None else (
                int(tv_row["mandal_id"])
                if (tv_row and tv_row["mandal_id"] is not None)
                else chosen_area.get("mandal_id")
            )
            eff_m_name = m_row["name"] if m_row else ""
            if not eff_m_name and eff_m_id is not None:
                if chosen_area.get("mandal_id") is not None and int(chosen_area["mandal_id"]) == int(eff_m_id):
                    eff_m_name = chosen_area.get("mandal_name") or ""
                else:
                    mr = conn.execute("SELECT name FROM mandals WHERE id = ?", (int(eff_m_id),)).fetchone()
                    eff_m_name = mr["name"] if mr else ""

            return {
                "country_id": pin_info["country_id"] or default_cid,
                "country_name": pin_info["country_name"] or default_cname,
                "state_id": pin_info["state_id"],
                "state_name": pin_info["state_name"],
                "district_id": pin_info["district_id"],
                "district_name": pin_info["district_name"],
                "mandal_id": eff_m_id,
                "mandal_name": eff_m_name,
                "town_village_id": eff_tv_id,
                "town_village_name": eff_tv_name,
                "area_id": chosen_area["area_id"],
                "area_name": chosen_area["area_name"],
                "pincode": clean_pin,
                "latitude": eff_lat,
                "longitude": eff_lon,
                "coord_source": coord_source,
            }

        # 3. Cascading resolution without explicit pincode -> auto-fill from area / town / district
        if a_row is not None:
            eff_lat = a_row["latitude"]
            eff_lon = a_row["longitude"]
            coord_source = "area_centroid" if (eff_lat is not None and eff_lon is not None) else "none"
            if eff_lat is None or eff_lon is None:
                if a_row["d_lat"] is not None and a_row["d_lon"] is not None:
                    eff_lat = a_row["d_lat"]
                    eff_lon = a_row["d_lon"]
                    coord_source = "district_centroid"

            eff_m_id = mandal_id if mandal_id is not None else (
                int(tv_row["mandal_id"])
                if (tv_row and tv_row["mandal_id"] is not None)
                else a_row["mandal_id"]
            )
            eff_tv_id = town_village_id if town_village_id is not None else a_row["town_village_id"]
            eff_m_name = m_row["name"] if m_row else ""
            if not eff_m_name and eff_m_id is not None:
                mr = conn.execute("SELECT name FROM mandals WHERE id = ?", (eff_m_id,)).fetchone()
                eff_m_name = mr["name"] if mr else ""
            eff_tv_name = tv_row["name"] if tv_row else ""
            if not eff_tv_name and eff_tv_id is not None:
                tr = conn.execute("SELECT name FROM towns_villages WHERE id = ?", (eff_tv_id,)).fetchone()
                eff_tv_name = tr["name"] if tr else ""

            return {
                "country_id": a_row["country_id"] or default_cid,
                "country_name": a_row["country_name"] or default_cname,
                "state_id": a_row["state_id"],
                "state_name": a_row["state_name"],
                "district_id": a_row["district_id"],
                "district_name": a_row["district_name"],
                "mandal_id": eff_m_id,
                "mandal_name": eff_m_name,
                "town_village_id": eff_tv_id,
                "town_village_name": eff_tv_name,
                "area_id": a_row["id"],
                "area_name": a_row["name"],
                "pincode": a_row["area_pincode"] or "",
                "latitude": eff_lat,
                "longitude": eff_lon,
                "coord_source": coord_source,
            }

        if d_row is not None:
            eff_lat = d_row["latitude"]
            eff_lon = d_row["longitude"]
            coord_source = "district_centroid" if (eff_lat is not None and eff_lon is not None) else "none"
            eff_m_id = mandal_id if mandal_id is not None else (
                int(tv_row["mandal_id"]) if (tv_row and tv_row["mandal_id"] is not None) else None
            )
            eff_m_name = m_row["name"] if m_row else ""
            if not eff_m_name and eff_m_id is not None:
                mr = conn.execute("SELECT name FROM mandals WHERE id = ?", (int(eff_m_id),)).fetchone()
                eff_m_name = mr["name"] if mr else ""
            return {
                "country_id": d_row["country_id"] or default_cid,
                "country_name": d_row["country_name"] or default_cname,
                "state_id": d_row["state_id"],
                "state_name": d_row["state_name"],
                "district_id": d_row["id"],
                "district_name": d_row["name"],
                "mandal_id": eff_m_id,
                "mandal_name": eff_m_name,
                "town_village_id": town_village_id,
                "town_village_name": tv_row["name"] if tv_row else "",
                "area_id": None,
                "area_name": "",
                "pincode": (tv_row["pincode"] if tv_row and tv_row["pincode"] else ""),
                "latitude": eff_lat,
                "longitude": eff_lon,
                "coord_source": coord_source,
            }

    return {
        "country_id": eff_input_cid if eff_input_cid is not None else default_cid,
        "country_name": default_cname if eff_input_cid is None else "",
        "state_id": state_id,
        "state_name": "",
        "district_id": None,
        "district_name": "",
        "mandal_id": mandal_id,
        "mandal_name": "",
        "town_village_id": town_village_id,
        "town_village_name": "",
        "area_id": None,
        "area_name": "",
        "pincode": "",
        "latitude": None,
        "longitude": None,
        "coord_source": "none",
    }


def get_location_stats(actor: dict | None = None) -> dict[str, Any]:
    with closing(_db.get_connection()) as conn:
        counts = {
            "countries": conn.execute("SELECT COUNT(*) FROM countries").fetchone()[0],
            "states": conn.execute("SELECT COUNT(*) FROM states").fetchone()[0],
            "districts": conn.execute("SELECT COUNT(*) FROM districts").fetchone()[0],
            "mandals": conn.execute("SELECT COUNT(*) FROM mandals").fetchone()[0],
            "towns_villages": conn.execute("SELECT COUNT(*) FROM towns_villages").fetchone()[0],
            "areas": conn.execute("SELECT COUNT(*) FROM areas").fetchone()[0],
            "pincodes": conn.execute("SELECT COUNT(*) FROM pincodes").fetchone()[0],
        }
        logs = conn.execute(
            "SELECT * FROM location_load_logs ORDER BY loaded_at DESC, id DESC LIMIT 15"
        ).fetchall()
    log_dicts = [dict(r) for r in logs]
    return {
        **counts,
        "counts": counts,
        "recent_loads": log_dicts,
        "load_logs": log_dicts,
    }



def set_district_self_claim(
    actor: dict | None,
    district_id: int,
    allow_self_claim: bool,
) -> dict:
    """
    Enable or disable employee self-claim (claim_complaint) for a district (default False).
    Super Admin can update any district; Admin only their assigned district(s).
    """
    require(actor, "assign_task")
    flag = 1 if allow_self_claim else 0
    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            "SELECT id, state_id, name, is_active, COALESCE(allow_self_claim, 0) AS allow_self_claim "
            "FROM districts WHERE id = ?",
            (int(district_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"District with id {district_id} not found.")
        if actor and actor.get("role") == "super_admin":
            if actor.get("district_id") is not None and int(actor["district_id"]) != int(district_id):
                raise PermissionError("You do not have jurisdiction over this district.")
        elif actor and actor.get("role") == "admin":
            j_rows = conn.execute(
                "SELECT district_id FROM admin_jurisdictions WHERE user_id = ?",
                (actor["id"],),
            ).fetchall()
            allowed_dids = {int(r["district_id"]) for r in j_rows}
            if actor.get("district_id") is not None:
                allowed_dids.add(int(actor["district_id"]))
            if int(district_id) not in allowed_dids:
                raise PermissionError("You do not have jurisdiction over this district.")

        old_flag = int(row["allow_self_claim"] or 0)
        conn.execute(
            "UPDATE districts SET allow_self_claim = ? WHERE id = ?",
            (flag, int(district_id)),
        )
        conn.execute(
            """
            INSERT INTO location_load_logs
                (source_path, source_dataset, default_state, total_rows, loaded_areas, loaded_pincodes,
                 skipped_rows, mandal_level_present, notes, loaded_at)
            VALUES ('admin_config', 'district_self_claim', ?, 0, 0, 0, 0, 0, ?, ?)
            """,
            (
                get_default_state_name(),
                f"Actor {actor.get('username', '') if actor else 'system'} changed self_claim for district "
                f"{row['name']} ({district_id}): {bool(old_flag)} -> {bool(flag)}",
                _db.utc_now_str(),
            ),
        )
        updated = conn.execute("SELECT * FROM districts WHERE id = ?", (int(district_id),)).fetchone()
    return dict(updated)

