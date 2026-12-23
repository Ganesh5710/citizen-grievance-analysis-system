"""Scoped complaint read/list/detail/history/suggestion queries."""

from contextlib import closing
from datetime import datetime

import core.database as _db
from core.images import (
    get_image_counts_map,
)
from core.permissions import require
from .helpers import (
    _BASE_SELECT,
    _assert_admin_jurisdiction,
    _get_admin_jurisdictions_in_conn,
    _pick_least_loaded_employee,
    _row_to_complaint,
)

def get_complaints(user: dict | None, now: datetime | None = None) -> list[dict]:
    """
    - 'user' role: requires 'view_own', returns ONLY their own non-deleted complaints.
    - 'employee' role: sees ONLY tasks assigned to them (plus legacy district-less unassigned queue).
    - 'admin' role: scoped strictly to their assigned district (+ optional department) jurisdictions.
    - 'super_admin' role: returns ALL non-deleted complaints statewide.
    """
    if isinstance(user, dict) and user.get("role") == "user":
        require(user, "view_own")
        with closing(_db.get_connection()) as conn:
            rows = conn.execute(
                _BASE_SELECT
                + " WHERE c.is_deleted = 0 AND c.user_id = ? ORDER BY c.created_at DESC, c.id DESC",
                (user["id"],),
            ).fetchall()
    else:
        require(user, "view_all")
        with closing(_db.get_connection()) as conn:
            role = user.get("role")
            if role == "employee":
                dept_id = user.get("department_id")
                if dept_id is None:
                    return []
                emp_dist_id = user.get("district_id")
                if emp_dist_id is not None:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.department_id = ? "
                        "AND (c.district_id IS NULL OR c.district_id = ?) "
                        "AND (c.assigned_to = ? OR (c.assigned_to IS NULL AND COALESCE(dist.allow_self_claim, 0) = 1 AND c.status NOT IN ('Resolved', 'Closed'))) "
                        "ORDER BY c.created_at DESC, c.id DESC",
                        (dept_id, int(emp_dist_id), user["id"]),
                    ).fetchall()
                else:
                    # District-less employee: sees assigned tasks + legacy unassigned district-less tasks only
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.department_id = ? "
                        "AND (c.assigned_to = ? OR (c.assigned_to IS NULL AND c.district_id IS NULL)) "
                        "ORDER BY c.created_at DESC, c.id DESC",
                        (dept_id, user["id"]),
                    ).fetchall()
            elif role == "admin":
                scopes = _get_admin_jurisdictions_in_conn(conn, user)
                a_mandal = user.get("mandal_id")
                if not scopes:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.district_id IS NULL "
                        "ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
                else:
                    all_rows = conn.execute(
                        _BASE_SELECT + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
                    rows = [
                        r for r in all_rows
                        if r["district_id"] is not None
                        and any(
                            d_id == r["district_id"] and (dep_id is None or dep_id == r["department_id"])
                            for d_id, dep_id in scopes
                        )
                        and (a_mandal is None or r["mandal_id"] is None or int(r["mandal_id"]) == int(a_mandal))
                    ]
            elif role == "super_admin":
                sa_dist = user.get("district_id")
                if sa_dist is not None:
                    rows = conn.execute(
                        _BASE_SELECT
                        + " WHERE c.is_deleted = 0 AND c.district_id = ? ORDER BY c.created_at DESC, c.id DESC",
                        (int(sa_dist),),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        _BASE_SELECT + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                    ).fetchall()
            else:
                rows = conn.execute(
                    _BASE_SELECT
                    + " WHERE c.is_deleted = 0 ORDER BY c.created_at DESC, c.id DESC"
                ).fetchall()

    counts_map = get_image_counts_map([r["id"] for r in rows])
    return [_row_to_complaint(r, photo_count=counts_map.get(r["id"], 0), now=now) for r in rows]


def get_complaint_detail(user: dict | None, complaint_id: int, now: datetime | None = None) -> dict:
    """
    Fetch one non-deleted complaint with strict role, department, assignment & jurisdiction checks.
    """
    if isinstance(user, dict) and user.get("role") == "user":
        require(user, "view_own")
        with closing(_db.get_connection()) as conn:
            row = conn.execute(
                _BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0",
                (complaint_id,),
            ).fetchone()
        if row is None or row["user_id"] != user.get("id"):
            raise PermissionError("You do not have access to this complaint.")
        cnt = get_image_counts_map([row["id"]]).get(row["id"], 0)
        detail = _row_to_complaint(row, photo_count=cnt, now=now)
        from analytics.resolution_predictor import predict_resolution_hours
        detail["estimated_resolution"] = predict_resolution_hours(
            detail["department"],
            detail["priority"],
            district_name=detail.get("district_name") or "",
            created_at=detail.get("created_at"),
            text=detail.get("text") or "",
        )
        return detail

    require(user, "view_all")
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            _BASE_SELECT + " WHERE c.id = ? AND c.is_deleted = 0",
            (complaint_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        role = user.get("role")
        if role == "employee":
            if user.get("department_id") is None or row["department_id"] != user.get("department_id"):
                raise PermissionError("Employees can only access complaints in their own department.")
            if row["assigned_to"] is not None and row["assigned_to"] != user.get("id"):
                raise PermissionError("Employees cannot view tasks assigned to other employees.")
            if row["district_id"] is not None:
                if user.get("district_id") is None or int(user["district_id"]) != int(row["district_id"]):
                    raise PermissionError("Complaint is outside your district jurisdiction.")
                if row["assigned_to"] != user.get("id"):
                    can_see_unassigned = (
                        row["assigned_to"] is None
                        and bool(row["district_allow_self_claim"])
                        and row["status"] not in ("Resolved", "Closed")
                    )
                    if not can_see_unassigned:
                        raise PermissionError("Employees can only view tasks assigned to them.")
        elif role in ("admin", "super_admin"):
            _assert_admin_jurisdiction(
                conn, user, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
            )

    cnt = get_image_counts_map([row["id"]]).get(row["id"], 0)
    detail = _row_to_complaint(row, photo_count=cnt, now=now)
    from analytics.resolution_predictor import predict_resolution_hours
    detail["estimated_resolution"] = predict_resolution_hours(
        detail["department"],
        detail["priority"],
        district_name=detail.get("district_name") or "",
        created_at=detail.get("created_at"),
        text=detail.get("text") or "",
    )
    return detail


def get_complaint_history(user: dict | None, complaint_id: int) -> list[dict]:
    """
    Enforces ownership / department scope via get_complaint_detail()
    and returns chronological audit log rows for complaint_id.
    """
    get_complaint_detail(user, complaint_id)

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT cu.id,
                   cu.field_name,
                   cu.old_status,
                   cu.new_status,
                   cu.old_value,
                   cu.new_value,
                   cu.source,
                   cu.remark,
                   cu.created_at,
                   COALESCE(u.username, NULLIF(cu.actor_label, ''), 'system') AS actor_username,
                   COALESCE(u.role, 'system') AS actor_role
            FROM complaint_updates cu
            LEFT JOIN users u ON u.id = cu.employee_id
            WHERE cu.complaint_id = ?
            ORDER BY cu.created_at ASC, cu.id ASC
            """,
            (complaint_id,),
        ).fetchall()

    return [
        {
            "id":                row["id"],
            "field_name":        row["field_name"],
            "old_status":        row["old_status"],
            "new_status":        row["new_status"],
            "old_value":         row["old_value"],
            "new_value":         row["new_value"],
            "source":            row["source"],
            "remark":            row["remark"],
            "created_at":        row["created_at"],
            "actor_username":    row["actor_username"],
            "actor_role":        row["actor_role"],
            "employee_username": row["actor_username"],
        }
        for row in rows
    ]


def get_department_employees(
    actor: dict | None,
    department_id: int,
    district_id: int | None = None,
    mandal_id: int | None = None,
) -> list[dict]:
    """Return active employees matching department_id (and district/mandal jurisdiction when scoped)."""
    require(actor, "assign_task")
    where = ["u.role = 'employee'", "u.is_active = 1", "u.department_id = ?"]
    params: list = [department_id]
    if district_id is not None:
        where.append("u.district_id = ?")
        params.append(int(district_id))
    else:
        where.append("u.district_id IS NULL")
    if mandal_id is not None:
        where.append("(u.mandal_id IS NULL OR u.mandal_id = ?)")
        params.append(int(mandal_id))

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT u.id, u.username, u.full_name, u.district_id, u.mandal_id,
                   COUNT(c.id) AS open_count
            FROM users u
            LEFT JOIN complaints c
                   ON c.assigned_to = u.id
                  AND c.is_deleted = 0
                  AND c.status NOT IN ('Resolved', 'Closed', 'Withdrawn')
            WHERE {' AND '.join(where)}
            GROUP BY u.id, u.username, u.full_name, u.district_id, u.mandal_id
            ORDER BY open_count ASC, u.id ASC
            """,
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_suggested_employee(actor: dict | None, complaint_id: int) -> dict | None:
    """Return recommended employee (matching department + jurisdiction, fewest open tasks)."""
    require(actor, "assign_task")
    with closing(_db.get_connection()) as conn:
        comp = conn.execute(
            "SELECT department_id, district_id, mandal_id FROM complaints WHERE id = ? AND is_deleted = 0",
            (complaint_id,),
        ).fetchone()
        if comp is None:
            return None
        _assert_admin_jurisdiction(
            conn, actor, comp["district_id"], comp["department_id"], mandal_id=comp["mandal_id"]
        )
        return _pick_least_loaded_employee(
            conn,
            comp["department_id"],
            district_id=comp["district_id"],
            mandal_id=comp["mandal_id"],
        )


def get_complaint_feedback(actor: dict | None, complaint_id: int) -> list[dict]:
    """Return feedback entries for a complaint (respects get_complaint_detail scope)."""
    get_complaint_detail(actor, complaint_id)
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT cf.id, cf.complaint_id, cf.user_id, cf.resolution_cycle,
                   cf.rating, cf.comment, cf.accepted, cf.created_at, u.username
            FROM complaint_feedback cf
            JOIN users u ON u.id = cf.user_id
            WHERE cf.complaint_id = ?
            ORDER BY cf.resolution_cycle ASC, cf.id ASC
            """,
            (complaint_id,),
        ).fetchall()
    return [
        {
            "id":               r["id"],
            "complaint_id":     r["complaint_id"],
            "user_id":          r["user_id"],
            "username":         r["username"],
            "resolution_cycle": int(r["resolution_cycle"]),
            "rating":           int(r["rating"]),
            "comment":          r["comment"],
            "accepted":         bool(r["accepted"]),
            "created_at":       r["created_at"],
        }
        for r in rows
    ]


def get_internal_notes(actor: dict | None, complaint_id: int) -> list[dict]:
    """Fetch internal staff notes; citizens ('user') always raise PermissionError."""
    require(actor, "add_internal_note")
    get_complaint_detail(actor, int(complaint_id))
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            "SELECT * FROM complaint_notes WHERE complaint_id = ? ORDER BY created_at ASC, id ASC",
            (int(complaint_id),),
        ).fetchall()
    return [dict(r) for r in rows]


def suggest_employees_ranked(actor: dict | None, complaint_id: int) -> list[dict]:
    """
    Return active matching-department employees ranked by:
      1. Same town/village coverage (`same_village=True`, cross_village=False)
      2. Other villages inside the complaint's mandal (`cross_village=True`, cross_mandal=False)
      3. For District Super Admin only: employees across other mandals in the same district
    Ordered by lowest active open-complaint workload first.
    """
    require(actor, "assign_task")
    with closing(_db.get_connection()) as conn:
        comp = conn.execute(
            "SELECT id, department_id, district_id, mandal_id, town_village_id, is_deleted FROM complaints WHERE id = ?",
            (int(complaint_id),),
        ).fetchone()
        if comp is None or comp["is_deleted"]:
            return []
        _assert_admin_jurisdiction(
            conn, actor, comp["district_id"], comp["department_id"], mandal_id=comp["mandal_id"]
        )

        clauses = ["u.role = 'employee'", "u.is_active = 1", "u.department_id = ?"]
        params: list = [int(comp["department_id"])]
        if comp["district_id"] is not None:
            clauses.append("u.district_id = ?")
            params.append(int(comp["district_id"]))
        if actor.get("role") == "admin" and comp["mandal_id"] is not None:
            clauses.append("(u.mandal_id IS NULL OR u.mandal_id = ?)")
            params.append(int(comp["mandal_id"]))

        emps = conn.execute(
            f"""
            SELECT u.id, u.username, u.full_name, u.mandal_id, COALESCE(m.name, '') AS mandal_name,
                   COUNT(DISTINCT c2.id) AS active_load
            FROM users u
            LEFT JOIN mandals m ON m.id = u.mandal_id
            LEFT JOIN complaints c2
                ON c2.assigned_to = u.id
               AND c2.is_deleted = 0
               AND c2.status NOT IN ('Resolved', 'Closed', 'Withdrawn')
            WHERE {' AND '.join(clauses)}
            GROUP BY u.id
            ORDER BY active_load ASC, u.id ASC
            """,
            tuple(params),
        ).fetchall()

        uj_rows = conn.execute(
            """
            SELECT uj.user_id, ju.town_village_id, ju.name AS tv_name
            FROM user_jurisdictions uj
            JOIN jurisdiction_units ju ON ju.id = uj.jurisdiction_unit_id
            WHERE ju.town_village_id IS NOT NULL AND ju.is_active = 1
            """
        ).fetchall()

    tv_map: dict[int, set[int]] = {}
    tv_names: dict[int, list[str]] = {}
    for ur in uj_rows:
        uid = int(ur["user_id"])
        tv_map.setdefault(uid, set()).add(int(ur["town_village_id"]))
        tv_names.setdefault(uid, []).append(ur["tv_name"])

    comp_tv = comp["town_village_id"]
    comp_mandal = comp["mandal_id"]
    ranked: list[dict] = []
    for e in emps:
        uid = int(e["id"])
        emp_tvs = tv_map.get(uid, set())
        same_village = (comp_tv is not None and int(comp_tv) in emp_tvs)
        cross_village = bool(comp_tv is not None and not same_village)
        cross_mandal = bool(comp_mandal is not None and e["mandal_id"] is not None and int(e["mandal_id"]) != int(comp_mandal))
        tier_rank = 0 if (not cross_village and not cross_mandal) else (1 if not cross_mandal else 2)
        ranked.append({
            "id": uid,
            "username": e["username"],
            "full_name": e["full_name"],
            "mandal_id": e["mandal_id"],
            "mandal_name": e["mandal_name"],
            "villages": ", ".join(tv_names.get(uid, [])) or e["mandal_name"] or "-",
            "active_load": int(e["active_load"] or 0),
            "same_village": same_village,
            "cross_village": cross_village,
            "cross_mandal": cross_mandal,
            "_tier": tier_rank,
        })
    ranked.sort(key=lambda r: (r["_tier"], r["active_load"], r["id"]))
    for r in ranked:
        r.pop("_tier", None)
    return ranked


def get_appeal_for_complaint(actor: dict | None, complaint_id: int) -> dict | None:
    get_complaint_detail(actor, int(complaint_id))
    with closing(_db.get_connection()) as conn:
        row = conn.execute(
            "SELECT * FROM complaint_appeals WHERE complaint_id = ?",
            (int(complaint_id),),
        ).fetchone()
    return dict(row) if row else None


def get_appeals_for_district(actor: dict | None, *, status_filter: str | None = "Pending") -> list[dict]:
    """List citizen appeals scoped to District Super Admin's district (or all for State Head)."""
    require(actor, "view_admin_oversight")
    clauses = ["c.is_deleted = 0"]
    params: list = []
    if status_filter:
        clauses.append("ca.status = ?")
        params.append(status_filter)
    if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
        clauses.append("c.district_id = ?")
        params.append(int(actor["district_id"]))
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT ca.*, c.incident_id, c.department_id, c.district_id,
                   d.name AS department_name, COALESCE(dist.name, '') AS district_name,
                   u.username AS citizen_username
            FROM complaint_appeals ca
            JOIN complaints c ON c.id = ca.complaint_id
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            JOIN users u ON u.id = ca.user_id
            WHERE {' AND '.join(clauses)}
            ORDER BY ca.created_at DESC, ca.id DESC
            """,
            tuple(params),
        ).fetchall()
    return [dict(r) for r in rows]

