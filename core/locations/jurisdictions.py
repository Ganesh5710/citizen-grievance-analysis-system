"""Jurisdiction units (mandal / urban body) and village coverage management."""

from __future__ import annotations

from contextlib import closing
from typing import Any

import core.database as _db
from core.permissions import require
from core.security import sanitize_text

# ---------------------------------------------------------------------------
# Phase 1 Master Spec: Jurisdiction Units & Village Coverage Management
# ---------------------------------------------------------------------------

_COVERAGE_DEFAULT_TARGETS: dict[str, int] = {
    "small": 1,
    "medium": 2,
    "large": 3,
}


def ensure_jurisdiction_unit_in_conn(
    conn,
    unit_type: str,
    *,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    name: str | None = None,
    parent_id: int | None = None,
) -> int:
    """Idempotently find or create a `jurisdiction_units` row for any administrative tier."""
    allowed_types = ("state", "district", "mandal", "urban_body", "town_village")
    if unit_type not in allowed_types:
        raise ValueError(f"Invalid unit_type '{unit_type}'.")

    if unit_type == "state" and state_id is not None:
        row = conn.execute(
            "SELECT id FROM jurisdiction_units WHERE unit_type = 'state' AND state_id = ?",
            (int(state_id),),
        ).fetchone()
        if row:
            return int(row["id"])
        st = conn.execute("SELECT id, name FROM states WHERE id = ?", (int(state_id),)).fetchone()
        if st is None:
            raise ValueError(f"State with id {state_id} not found.")
        cur = conn.execute(
            "INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, is_active) VALUES ('state', ?, NULL, ?, 1)",
            (name or st["name"], int(state_id)),
        )
        return int(cur.lastrowid)

    if unit_type == "district" and district_id is not None:
        row = conn.execute(
            "SELECT id FROM jurisdiction_units WHERE unit_type = 'district' AND district_id = ?",
            (int(district_id),),
        ).fetchone()
        if row:
            return int(row["id"])
        d = conn.execute("SELECT id, state_id, name FROM districts WHERE id = ?", (int(district_id),)).fetchone()
        if d is None:
            raise ValueError(f"District with id {district_id} not found.")
        p_id = parent_id or (
            ensure_jurisdiction_unit_in_conn(conn, "state", state_id=int(d["state_id"]))
            if d["state_id"]
            else None
        )
        cur = conn.execute(
            "INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, district_id, is_active) "
            "VALUES ('district', ?, ?, ?, ?, 1)",
            (name or d["name"], p_id, d["state_id"], int(district_id)),
        )
        return int(cur.lastrowid)

    if unit_type == "mandal" and mandal_id is not None:
        row = conn.execute(
            "SELECT id FROM jurisdiction_units WHERE unit_type = 'mandal' AND mandal_id = ?",
            (int(mandal_id),),
        ).fetchone()
        if row:
            return int(row["id"])
        m = conn.execute(
            "SELECT m.id, m.name, m.district_id, d.state_id FROM mandals m "
            "LEFT JOIN districts d ON d.id = m.district_id WHERE m.id = ?",
            (int(mandal_id),),
        ).fetchone()
        if m is None:
            raise ValueError(f"Mandal with id {mandal_id} not found.")
        p_id = parent_id or (
            ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(m["district_id"]))
            if m["district_id"]
            else None
        )
        cur = conn.execute(
            "INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, district_id, mandal_id, is_active) "
            "VALUES ('mandal', ?, ?, ?, ?, ?, 1)",
            (name or m["name"], p_id, m["state_id"], m["district_id"], int(mandal_id)),
        )
        return int(cur.lastrowid)

    if unit_type == "urban_body":
        if district_id is None or not (name or "").strip():
            raise ValueError("urban_body jurisdiction unit requires district_id and name.")
        clean_name = sanitize_text(name, max_length=120, field_name="Urban body")
        row = conn.execute(
            "SELECT id FROM jurisdiction_units WHERE unit_type = 'urban_body' AND district_id = ? AND lower(name) = lower(?)",
            (int(district_id), clean_name),
        ).fetchone()
        if row:
            return int(row["id"])
        d = conn.execute("SELECT id, state_id FROM districts WHERE id = ?", (int(district_id),)).fetchone()
        if d is None:
            raise ValueError(f"District with id {district_id} not found.")
        p_id = parent_id or ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(district_id))
        cur = conn.execute(
            "INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, district_id, is_active) "
            "VALUES ('urban_body', ?, ?, ?, ?, 1)",
            (clean_name, p_id, d["state_id"], int(district_id)),
        )
        return int(cur.lastrowid)

    # town_village
    if town_village_id is None:
        raise ValueError("town_village unit requires town_village_id.")
    row = conn.execute(
        "SELECT id FROM jurisdiction_units WHERE unit_type = 'town_village' AND town_village_id = ?",
        (int(town_village_id),),
    ).fetchone()
    if row:
        return int(row["id"])
    tv = conn.execute(
        "SELECT tv.id, tv.name, tv.district_id, tv.mandal_id, d.state_id "
        "FROM towns_villages tv LEFT JOIN districts d ON d.id = tv.district_id WHERE tv.id = ?",
        (int(town_village_id),),
    ).fetchone()
    if tv is None:
        raise ValueError(f"Town / Village with id {town_village_id} not found.")
    p_id = parent_id or (
        ensure_jurisdiction_unit_in_conn(conn, "mandal", mandal_id=int(tv["mandal_id"]))
        if tv["mandal_id"]
        else ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(tv["district_id"]))
    )
    cur = conn.execute(
        "INSERT INTO jurisdiction_units "
        "(unit_type, name, parent_id, state_id, district_id, mandal_id, town_village_id, is_active) "
        "VALUES ('town_village', ?, ?, ?, ?, ?, ?, 1)",
        (name or tv["name"], p_id, tv["state_id"], tv["district_id"], tv["mandal_id"], int(town_village_id)),
    )
    return int(cur.lastrowid)


def create_urban_body_unit(actor: dict | None, district_id: int, name: str) -> dict:
    """Create an urban_body jurisdiction unit (e.g. Municipal Corporation) inside a district."""
    if not isinstance(actor, dict) or actor.get("role") not in ("state_head", "super_admin"):
        raise PermissionError("Only State Head or District Super Admin may register an Urban Body unit.")
    if actor.get("role") == "super_admin":
        require(actor, "manage_admins")
        if actor.get("district_id") is None or int(actor["district_id"]) != int(district_id):
            raise PermissionError("District Super Admin may only add urban bodies in their own district.")
    else:
        require(actor, "manage_locations")

    clean_name = sanitize_text(name, max_length=120, field_name="Urban body")
    if len(clean_name) < 2:
        raise ValueError("Urban body name must be at least 2 characters.")

    with closing(_db.get_connection()) as conn, conn:
        ju_id = ensure_jurisdiction_unit_in_conn(
            conn, "urban_body", district_id=int(district_id), name=clean_name
        )
        conn.execute(
            """
            INSERT INTO audit_logs (actor_id, actor, action, target_type, target_id, old_value, new_value, reason)
            VALUES (?, ?, 'CREATE_URBAN_BODY', 'jurisdiction_unit', ?, '', ?, 'Registered urban body unit')
            """,
            (actor.get("id"), actor.get("username", ""), str(ju_id), clean_name),
        )
        row = conn.execute("SELECT * FROM jurisdiction_units WHERE id = ?", (ju_id,)).fetchone()
    return dict(row)


def get_jurisdiction_units(
    unit_type: str | None = None,
    *,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    active_only: bool = True,
) -> list[dict]:
    """List jurisdiction_units with optional filters."""
    clauses = ["1=1"]
    params: list[Any] = []
    if active_only:
        clauses.append("ju.is_active = 1")
    if unit_type:
        clauses.append("ju.unit_type = ?")
        params.append(unit_type)
    if state_id is not None:
        clauses.append("ju.state_id = ?")
        params.append(int(state_id))
    if district_id is not None:
        clauses.append("ju.district_id = ?")
        params.append(int(district_id))
    if mandal_id is not None:
        clauses.append("ju.mandal_id = ?")
        params.append(int(mandal_id))

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT ju.*, d.name AS district_name, m.name AS mandal_name
            FROM jurisdiction_units ju
            LEFT JOIN districts d ON d.id = ju.district_id
            LEFT JOIN mandals m ON m.id = ju.mandal_id
            WHERE {' AND '.join(clauses)}
            ORDER BY ju.name ASC, ju.id ASC
            """,
            tuple(params),
        ).fetchall()
    return [dict(r) for r in rows]


def set_village_coverage(
    actor: dict | None,
    town_village_id: int,
    size_category: str,
    *,
    target_employees: int | None = None,
) -> dict:
    """
    Set village/town coverage size ('small'|'medium'|'large' -> defaults 1|2|3 employees).
    Mandal Admin only, restricted strictly to villages inside their assigned mandal.
    """
    require(actor, "manage_village_coverage")
    size_norm = (size_category or "").strip().lower()
    if size_norm not in _COVERAGE_DEFAULT_TARGETS:
        raise ValueError("size_category must be one of: small, medium, large.")

    target_cnt = (
        int(target_employees)
        if target_employees is not None
        else _COVERAGE_DEFAULT_TARGETS[size_norm]
    )
    if target_cnt < 1 or target_cnt > 50:
        raise ValueError("target_employees must be between 1 and 50.")

    now_str = _db.utc_now_str()
    with closing(_db.get_connection()) as conn, conn:
        tv = conn.execute(
            "SELECT id, name, mandal_id, district_id FROM towns_villages WHERE id = ?",
            (int(town_village_id),),
        ).fetchone()
        if tv is None:
            raise ValueError(f"Town / Village {town_village_id} not found.")
        actor_mandal = actor.get("mandal_id")
        if actor_mandal is not None:
            if tv["mandal_id"] is None or int(tv["mandal_id"]) != int(actor_mandal):
                raise PermissionError("You can only configure village coverage inside your own mandal.")
        elif actor.get("district_id") is not None:
            if int(tv["district_id"]) != int(actor["district_id"]):
                raise PermissionError("You can only configure village coverage inside your own district.")

        if tv["mandal_id"] is None:
            raise ValueError("Selected town/village is missing a mandal assignment.")

        existing = conn.execute(
            "SELECT size_category, target_employees FROM village_coverage WHERE town_village_id = ?",
            (int(town_village_id),),
        ).fetchone()
        old_val = (
            f"{existing['size_category']}:{existing['target_employees']}"
            if existing is not None
            else "default_small:1"
        )

        conn.execute(
            """
            INSERT INTO village_coverage
                (town_village_id, mandal_id, district_id, size_category, target_employees, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(town_village_id) DO UPDATE SET
                size_category = excluded.size_category,
                target_employees = excluded.target_employees,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (
                int(tv["id"]),
                int(tv["mandal_id"]),
                int(tv["district_id"]),
                size_norm,
                target_cnt,
                actor.get("id"),
                now_str,
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs
                (actor_id, actor, action, target_type, target_id, old_value, new_value, reason, created_at)
            VALUES (?, ?, 'SET_VILLAGE_COVERAGE', 'town_village', ?, ?, ?, 'Village coverage updated', ?)
            """,
            (
                actor.get("id"),
                actor.get("username", ""),
                str(tv["id"]),
                old_val,
                f"{size_norm}:{target_cnt}",
                now_str,
            ),
        )
        row = conn.execute(
            "SELECT * FROM village_coverage WHERE town_village_id = ?",
            (int(tv["id"]),),
        ).fetchone()
    return dict(row)


def get_mandal_village_coverage(
    actor: dict | None = None,
    *,
    mandal_id: int | None = None,
    district_id: int | None = None,
) -> list[dict]:
    """
    Return villages in a mandal/district with size_category, target_employees (default 1/2/3),
    assigned active employee count, and vacancy gap.
    """
    eff_mandal = mandal_id if mandal_id is not None else (actor.get("mandal_id") if isinstance(actor, dict) else None)
    eff_dist = district_id if district_id is not None else (actor.get("district_id") if isinstance(actor, dict) else None)

    clauses = ["tv.is_active = 1"]
    params: list[Any] = []
    if eff_mandal is not None:
        clauses.append("tv.mandal_id = ?")
        params.append(int(eff_mandal))
    elif eff_dist is not None:
        clauses.append("tv.district_id = ?")
        params.append(int(eff_dist))

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT tv.id AS town_village_id,
                   tv.name AS village_name,
                   tv.mandal_id,
                   m.name AS mandal_name,
                   tv.district_id,
                   d.name AS district_name,
                   COALESCE(vc.size_category, 'small') AS size_category,
                   COALESCE(vc.target_employees, 1) AS target_employees,
                   COUNT(DISTINCT CASE WHEN u.is_active = 1 AND u.role = 'employee' THEN u.id END) AS assigned_count
            FROM towns_villages tv
            LEFT JOIN mandals m ON m.id = tv.mandal_id
            LEFT JOIN districts d ON d.id = tv.district_id
            LEFT JOIN village_coverage vc ON vc.town_village_id = tv.id
            LEFT JOIN jurisdiction_units ju
                ON ju.town_village_id = tv.id AND ju.unit_type = 'town_village'
            LEFT JOIN user_jurisdictions uj ON uj.jurisdiction_unit_id = ju.id
            LEFT JOIN users u ON u.id = uj.user_id
            WHERE {' AND '.join(clauses)}
            GROUP BY tv.id, tv.name, tv.mandal_id, m.name, tv.district_id, d.name,
                     vc.size_category, vc.target_employees
            ORDER BY assigned_count ASC, tv.name ASC
            """,
            tuple(params),
        ).fetchall()

    out = []
    for r in rows:
        item = dict(r)
        item["vacancy_gap"] = max(0, int(item["target_employees"]) - int(item["assigned_count"]))
        out.append(item)
    return out
