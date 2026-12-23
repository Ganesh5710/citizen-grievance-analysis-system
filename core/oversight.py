"""
core/oversight.py
Super Admin monitoring & control:
  - Unassigned-beyond-threshold escalation (default 4h) + Super Admin notifications
  - Admin Oversight metrics (awaiting assignment, avg time to assign, overdue in district,
    reassignment count, override count)
  - Audit log queries filtered by admin or district
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
from typing import Any

from core.config import get_env_float
import core.database as _db
from core.permissions import require
from core.utils import format_utc as _fmt_dt, parse_utc, utc_now as _utc_now


def run_unassigned_escalation_check(
    now: datetime | None = None,
    threshold_hours: float | None = None,
) -> list[dict[str, Any]]:
    """
    Escalate open complaints that have remained unassigned beyond `threshold_hours`
    (default 4h via CGS_UNASSIGNED_ESCALATION_HOURS) to Super Admin with a notification
    and a system audit row.
    """
    limit_hrs = (
        float(threshold_hours)
        if threshold_hours is not None
        else get_env_float("CGS_UNASSIGNED_ESCALATION_HOURS", 4.0)
    )
    now_dt = _utc_now(now)
    now_str = _fmt_dt(now_dt)
    escalated_items: list[dict[str, Any]] = []

    with closing(_db.get_connection()) as conn, conn:
        rows = conn.execute(
            """
            SELECT c.id, c.incident_id, c.department_id, d.name AS dept_name,
                   c.district_id, dist.name AS dist_name, c.status, c.created_at
            FROM complaints c
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            WHERE c.is_deleted = 0
              AND c.assigned_to IS NULL
              AND c.status IN ('Submitted', 'Awaiting Assignment', 'Pending', 'Reopened')
              AND COALESCE(c.unassigned_escalated, 0) = 0
            """
        ).fetchall()

        for r in rows:
            created_dt = parse_utc(r["created_at"])
            if created_dt is None:
                continue
            elapsed_hrs = (now_dt - created_dt).total_seconds() / 3600.0
            if elapsed_hrs < limit_hrs:
                continue

            conn.execute(
                """
                UPDATE complaints
                SET unassigned_escalated = 1,
                    unassigned_escalated_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now_str, now_str, r["id"]),
            )
            dist_lbl = r["dist_name"] or "Unscoped"
            from core.auth import _find_next_active_supervisor_ids

            targets = _find_next_active_supervisor_ids(
                conn, district_id=r["district_id"], min_role="super_admin"
            )
            eff_role = targets[0]["role"] if targets else "super_admin"
            msg = (
                f"Ticket #{r['incident_id']} ({r['dept_name']}, {dist_lbl}) has remained "
                f"unassigned for {elapsed_hrs:.1f}h (limit {limit_hrs:.1f}h)."
            )
            conn.execute(
                """
                INSERT INTO complaint_updates
                    (complaint_id, employee_id, actor_label, field_name,
                     old_status, new_status, old_value, new_value, source, remark, created_at)
                VALUES (?, NULL, 'system', 'unassigned_escalation', ?, ?, 'Unassigned', ?,
                        'system', ?, ?)
                """,
                (r["id"], r["status"], r["status"], f"Escalated to {eff_role}", msg, now_str),
            )
            if targets:
                for tgt in targets:
                    conn.execute(
                        """
                        INSERT INTO notifications
                            (user_id, target_role, complaint_id, incident_id, title, message, is_read, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            tgt["id"],
                            tgt["role"],
                            r["id"],
                            r["incident_id"],
                            f"Unassigned SLA Alert: #{r['incident_id']}",
                            msg,
                            now_str,
                        ),
                    )
            else:
                conn.execute(
                    """
                    INSERT INTO notifications
                        (user_id, target_role, complaint_id, incident_id, title, message, is_read, created_at)
                    VALUES (NULL, 'super_admin', ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        r["id"],
                        r["incident_id"],
                        f"Unassigned SLA Alert: #{r['incident_id']}",
                        msg,
                        now_str,
                    ),
                )
            escalated_items.append({
                "complaint_id": r["id"],
                "incident_id": r["incident_id"],
                "district": dist_lbl,
                "department": r["dept_name"],
                "elapsed_hours": round(elapsed_hrs, 2),
                "message": msg,
            })

    return escalated_items


def get_super_admin_notifications(
    actor: dict | None,
    unread_only: bool = False,
    limit: int = 50,
) -> list[dict]:
    require(actor, "view_admin_oversight")
    role = actor.get("role")
    if role == "state_head":
        where = ["(n.target_role IN ('state_head', 'super_admin') OR n.user_id = ?)"]
        params: list[Any] = [int(actor["id"])]
    else:
        where = ["(n.target_role = 'super_admin' OR n.user_id = ?)"]
        params = [int(actor["id"])]
        if actor.get("district_id") is not None:
            where.append("(c.district_id IS NULL OR c.district_id = ?)")
            params.append(int(actor["district_id"]))
    if unread_only:
        where.append("n.is_read = 0")
    params.append(int(limit))
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT n.*
            FROM notifications n
            LEFT JOIN complaints c ON c.id = n.complaint_id
            WHERE {' AND '.join(where)}
            ORDER BY n.is_read ASC, n.created_at DESC, n.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def mark_notification_read(actor: dict | None, notification_id: int) -> None:
    require(actor, "view_admin_oversight")
    with closing(_db.get_connection()) as conn, conn:
        if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
            did = int(actor["district_id"])
            d_row = conn.execute("SELECT name FROM districts WHERE id = ?", (did,)).fetchone()
            row = conn.execute(
                """
                SELECT n.id, n.user_id, n.target_role, n.title, c.district_id AS comp_district_id
                FROM notifications n
                LEFT JOIN complaints c ON c.id = n.complaint_id
                WHERE n.id = ?
                """,
                (int(notification_id),),
            ).fetchone()
            if row is not None:
                in_scope = (
                    row["user_id"] == actor["id"]
                    or (row["target_role"] == "super_admin" and row["comp_district_id"] == did)
                    or (row["target_role"] == "super_admin" and d_row and str(row["title"] or "").endswith(f"({d_row['name']})"))
                )
                if not in_scope:
                    raise PermissionError("Cannot mark notifications from another district as read.")
        conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE id = ?",
            (int(notification_id),),
        )


def mark_all_notifications_read(actor: dict | None) -> None:
    require(actor, "view_admin_oversight")
    with closing(_db.get_connection()) as conn, conn:
        if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
            did = int(actor["district_id"])
            d_row = conn.execute("SELECT name FROM districts WHERE id = ?", (did,)).fetchone()
            d_pat = f"%({d_row['name']})" if d_row else "__no_dist__"
            conn.execute(
                """
                UPDATE notifications
                SET is_read = 1
                WHERE user_id = ?
                   OR (
                       target_role = 'super_admin'
                       AND (
                           complaint_id IN (SELECT id FROM complaints WHERE district_id = ?)
                           OR title LIKE ?
                       )
                   )
                """,
                (int(actor["id"]), did, d_pat),
            )
        else:
            conn.execute("UPDATE notifications SET is_read = 1 WHERE target_role = 'super_admin'")


def get_admin_oversight_metrics(actor: dict | None, now: datetime | None = None) -> list[dict]:
    """
    Compute per-admin monitoring KPIs for Super Admin:
      - awaiting_assignment: open complaints in admin's district(s) awaiting assignment
      - avg_time_to_assign_hours: average hours from created_at -> assigned_at
      - overdue_in_district: open complaints in admin's district(s) past due_at
      - reassignment_count: reassignments performed by this admin
      - override_count: status overrides performed by this admin
    """
    require(actor, "view_admin_oversight")
    now_dt = _utc_now(now)

    with closing(_db.get_connection()) as conn:
        if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
            admins = conn.execute(
                "SELECT id, username, full_name, district_id, is_active FROM users WHERE role = 'admin' AND district_id = ? ORDER BY id",
                (int(actor["district_id"]),),
            ).fetchall()
        else:
            admins = conn.execute(
                "SELECT id, username, full_name, district_id, is_active FROM users WHERE role = 'admin' ORDER BY id"
            ).fetchall()
        j_rows = conn.execute(
            """
            SELECT aj.user_id, aj.district_id, d.name AS district_name, aj.department_id
            FROM admin_jurisdictions aj
            JOIN districts d ON d.id = aj.district_id
            """
        ).fetchall()
        all_comps = conn.execute(
            """
            SELECT id, district_id, department_id, status, assigned_to, assigned_by,
                   assigned_at, due_at, created_at
            FROM complaints
            WHERE is_deleted = 0
            """
        ).fetchall()
        updates = conn.execute(
            "SELECT complaint_id, employee_id, field_name, old_value, new_value, source "
            "FROM complaint_updates WHERE employee_id IS NOT NULL"
        ).fetchall()

    j_map: dict[int, list[tuple[int, str, int | None]]] = {}
    for jr in j_rows:
        j_map.setdefault(jr["user_id"], []).append((jr["district_id"], jr["district_name"], jr["department_id"]))

    dist_name_lookup: dict[int, str] = {}
    if admins:
        with closing(_db.get_connection()) as conn:
            for dr in conn.execute("SELECT id, name FROM districts").fetchall():
                dist_name_lookup[dr["id"]] = dr["name"]

    out: list[dict] = []
    for adm in admins:
        aid = adm["id"]
        scopes = j_map.get(aid, [])
        if not scopes and adm["district_id"] is not None:
            scopes = [(adm["district_id"], dist_name_lookup.get(adm["district_id"], ""), None)]

        dist_names = sorted({s[1] for s in scopes if s[1]})

        if scopes:
            scoped_comps = [
                c for c in all_comps
                if c["district_id"] is not None
                and any(
                    d_id == c["district_id"] and (dep_id is None or dep_id == c["department_id"])
                    for d_id, _, dep_id in scopes
                )
            ]
        else:
            scoped_comps = [c for c in all_comps if c["assigned_by"] == aid]

        awaiting = sum(
            1 for c in scoped_comps
            if c["status"] in ("Submitted", "Awaiting Assignment", "Pending") and c["assigned_to"] is None
        )
        overdue = 0
        assign_hours: list[float] = []
        for c in scoped_comps:
            if c["status"] not in ("Resolved", "Closed") and c["due_at"]:
                due_dt = parse_utc(c["due_at"])
                if due_dt is not None and now_dt > due_dt:
                    overdue += 1
            if c["assigned_at"] and (c["assigned_by"] == aid or scopes):
                cr_dt = parse_utc(c["created_at"])
                as_dt = parse_utc(c["assigned_at"])
                if cr_dt is not None and as_dt is not None:
                    assign_hours.append(max(0.0, (as_dt - cr_dt).total_seconds() / 3600.0))

        reassignments = sum(
            1 for u in updates
            if u["employee_id"] == aid
            and u["field_name"] == "assigned_to"
            and (u["old_value"] or "Unassigned") != "Unassigned"
        )
        overrides = sum(
            1 for u in updates
            if u["employee_id"] == aid and u["source"] == "admin_override"
        )

        out.append({
            "admin_id": aid,
            "username": adm["username"],
            "full_name": adm["full_name"],
            "is_active": bool(adm["is_active"]),
            "districts": ", ".join(dist_names) if dist_names else "Unassigned",
            "awaiting_assignment": awaiting,
            "avg_time_to_assign_hours": round(sum(assign_hours) / len(assign_hours), 2) if assign_hours else None,
            "overdue_in_district": overdue,
            "reassignment_count": reassignments,
            "override_count": overrides,
        })

    return out


def get_audit_logs_filtered(
    actor: dict | None,
    admin_user_id: int | None = None,
    district_id: int | None = None,
    limit: int = 150,
) -> list[dict]:
    """Return complaint audit rows filtered by admin user and/or district (super_admin only)."""
    require(actor, "view_admin_oversight")
    where = ["1=1"]
    params: list[Any] = []
    if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
        where.append("c.district_id = ?")
        params.append(int(actor["district_id"]))
    if admin_user_id is not None:
        where.append("cu.employee_id = ?")
        params.append(int(admin_user_id))
    if district_id is not None:
        where.append("c.district_id = ?")
        params.append(int(district_id))
    params.append(int(limit))

    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT cu.id, c.incident_id, d.name AS department_name,
                   COALESCE(dist.name, '') AS district_name,
                   COALESCE(u.username, NULLIF(cu.actor_label, ''), 'system') AS actor_username,
                   COALESCE(u.role, 'system') AS actor_role,
                   cu.field_name, cu.old_value, cu.new_value, cu.source, cu.remark, cu.created_at
            FROM complaint_updates cu
            JOIN complaints c ON c.id = cu.complaint_id
            JOIN departments d ON d.id = c.department_id
            LEFT JOIN districts dist ON dist.id = c.district_id
            LEFT JOIN users u ON u.id = cu.employee_id
            WHERE {' AND '.join(where)}
            ORDER BY cu.created_at DESC, cu.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_district_ranking_metrics(
    actor: dict | None,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """
    Phase 6 State Head analytics: rank active districts by volume, overdue count,
    SLA compliance %, average resolution hours, active Super Admins & vacant mandals.
    """
    require(actor, "view_admin_oversight")
    now_dt = _utc_now(now)
    with closing(_db.get_connection()) as conn:
        if actor.get("role") == "super_admin" and actor.get("district_id") is not None:
            dists = conn.execute(
                "SELECT id, name FROM districts WHERE COALESCE(is_active, 1) = 1 AND id = ? ORDER BY name",
                (int(actor["district_id"]),),
            ).fetchall()
        else:
            dists = conn.execute("SELECT id, name FROM districts WHERE COALESCE(is_active, 1) = 1 ORDER BY name").fetchall()
        comps = conn.execute(
            """
            SELECT district_id, status, due_at, created_at, resolved_at
            FROM complaints WHERE is_deleted = 0 AND district_id IS NOT NULL
            """
        ).fetchall()
        sa_rows = conn.execute(
            "SELECT district_id, COUNT(*) AS cnt FROM users WHERE role = 'super_admin' AND is_active = 1 AND district_id IS NOT NULL GROUP BY district_id"
        ).fetchall()
        vac_m = conn.execute(
            """
            SELECT m.district_id, COUNT(*) AS cnt
            FROM mandals m
            WHERE COALESCE(m.is_active, 1) = 1
              AND NOT EXISTS (SELECT 1 FROM users u WHERE u.role = 'admin' AND u.is_active = 1 AND u.mandal_id = m.id)
            GROUP BY m.district_id
            """
        ).fetchall()

    sa_map = {int(r["district_id"]): int(r["cnt"]) for r in sa_rows}
    vm_map = {int(r["district_id"]): int(r["cnt"]) for r in vac_m}
    comp_by_dist: dict[int, list] = {}
    for c in comps:
        comp_by_dist.setdefault(int(c["district_id"]), []).append(c)

    out: list[dict[str, Any]] = []
    for d in dists:
        did = int(d["id"])
        rows = comp_by_dist.get(did, [])
        total = len(rows)
        open_c = 0
        overdue = 0
        within_sla = 0
        sla_eval = 0
        res_hrs: list[float] = []
        for c in rows:
            st = c["status"]
            due_dt = parse_utc(c["due_at"])
            cdt = parse_utc(c["created_at"])
            rdt = parse_utc(c["resolved_at"])
            if st not in ("Resolved", "Closed", "Withdrawn"):
                open_c += 1
                if st != "Paused" and due_dt is not None and now_dt > due_dt:
                    overdue += 1
            elif st in ("Resolved", "Closed") and cdt is not None and rdt is not None:
                res_hrs.append(max(0.0, (rdt - cdt).total_seconds() / 3600.0))
                if due_dt is not None:
                    sla_eval += 1
                    if rdt <= due_dt:
                        within_sla += 1
        sla_pct = round((within_sla / sla_eval) * 100.0, 1) if sla_eval > 0 else 100.0
        out.append({
            "district_id": did,
            "district": d["name"],
            "total": total,
            "open": open_c,
            "overdue": overdue,
            "sla_compliance_pct": sla_pct,
            "avg_resolution_hours": round(sum(res_hrs) / len(res_hrs), 1) if res_hrs else None,
            "active_super_admins": sa_map.get(did, 0),
            "vacant_mandals": vm_map.get(did, 0),
        })
    out.sort(key=lambda r: (-r["overdue"], -r["total"], r["district"]))
    return out


def get_mandal_ranking_metrics(
    actor: dict | None,
    *,
    district_id: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """
    Phase 6 District Super Admin analytics: rank mandals inside actor's district (or specified district)
    by backlog, overdue rate, SLA compliance %, active Mandal Admins & active Employees.
    """
    require(actor, "view_admin_oversight")
    eff_dist = (
        int(actor["district_id"])
        if actor.get("role") == "super_admin" and actor.get("district_id") is not None
        else district_id
    )
    now_dt = _utc_now(now)
    with closing(_db.get_connection()) as conn:
        m_clause = "WHERE COALESCE(m.is_active, 1) = 1"
        m_params: list[Any] = []
        if eff_dist is not None:
            m_clause += " AND m.district_id = ?"
            m_params.append(int(eff_dist))
        mandals = conn.execute(
            f"SELECT m.id, m.name, m.district_id, d.name AS district_name "
            f"FROM mandals m JOIN districts d ON d.id = m.district_id {m_clause} ORDER BY d.name, m.name",
            tuple(m_params),
        ).fetchall()
        c_clause = "WHERE is_deleted = 0 AND mandal_id IS NOT NULL"
        c_params: list[Any] = []
        if eff_dist is not None:
            c_clause += " AND district_id = ?"
            c_params.append(int(eff_dist))
        comps = conn.execute(
            f"SELECT mandal_id, status, due_at, created_at, resolved_at FROM complaints {c_clause}",
            tuple(c_params),
        ).fetchall()
        staff = conn.execute(
            "SELECT mandal_id, role, COUNT(*) AS cnt FROM users WHERE is_active = 1 AND mandal_id IS NOT NULL GROUP BY mandal_id, role"
        ).fetchall()

    adm_cnt: dict[int, int] = {}
    emp_cnt: dict[int, int] = {}
    for s in staff:
        mid = int(s["mandal_id"])
        if s["role"] == "admin":
            adm_cnt[mid] = int(s["cnt"])
        elif s["role"] == "employee":
            emp_cnt[mid] = int(s["cnt"])
    comp_by_m: dict[int, list] = {}
    for c in comps:
        comp_by_m.setdefault(int(c["mandal_id"]), []).append(c)

    out: list[dict[str, Any]] = []
    for m in mandals:
        mid = int(m["id"])
        rows = comp_by_m.get(mid, [])
        total = len(rows)
        open_c = 0
        overdue = 0
        within_sla = 0
        sla_eval = 0
        for c in rows:
            st = c["status"]
            due_dt = parse_utc(c["due_at"])
            rdt = parse_utc(c["resolved_at"])
            if st not in ("Resolved", "Closed", "Withdrawn"):
                open_c += 1
                if st != "Paused" and due_dt is not None and now_dt > due_dt:
                    overdue += 1
            elif st in ("Resolved", "Closed") and rdt is not None and due_dt is not None:
                sla_eval += 1
                if rdt <= due_dt:
                    within_sla += 1
        out.append({
            "mandal_id": mid,
            "mandal": m["name"],
            "district": m["district_name"],
            "total": total,
            "open": open_c,
            "overdue": overdue,
            "sla_compliance_pct": round((within_sla / sla_eval) * 100.0, 1) if sla_eval > 0 else 100.0,
            "active_admins": adm_cnt.get(mid, 0),
            "active_employees": emp_cnt.get(mid, 0),
        })
    out.sort(key=lambda r: (-r["overdue"], -r["total"], r["mandal"]))
    return out
