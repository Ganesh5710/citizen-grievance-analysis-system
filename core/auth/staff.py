"""
Staff lifecycle, jurisdiction binding, role updates, vacancy checks, and audit logs.
"""

from __future__ import annotations

from contextlib import closing
import re
import sqlite3

from core.auth.helpers import (
    _USER_SELECT,
    _assert_actor_can_manage_target,
    _count_other_active_state_heads,
    _hydrate_user_in_conn,
    _validate_contact_fields,
    _validate_department_for_role,
    _validate_registration_inputs,
    _write_audit_log,
)
from core.auth.sessions import revoke_all_user_sessions_in_conn
from core.database import INTEGRITY_ERRORS, get_connection
from core.permissions import ROLE_RANK, VALID_ROLES, require
from core.security import generate_temp_password, hash_password, sanitize_text
from core.utils import format_utc, utc_now


def _bind_user_jurisdictions_in_conn(
    conn: sqlite3.Connection,
    user_id: int,
    role: str,
    *,
    district_id: int | None = None,
    mandal_id: int | None = None,
    urban_body_unit_id: int | None = None,
    town_village_ids: list[int] | None = None,
    assigned_by: int | None = None,
    now_str: str = "",
) -> None:
    """Sync `user_jurisdictions` cleanly according to the 5-tier unit model."""
    from core.locations import ensure_jurisdiction_unit_in_conn

    conn.execute("DELETE FROM user_jurisdictions WHERE user_id = ?", (int(user_id),))
    ts = now_str or format_utc(utc_now())

    if role == "super_admin" and district_id is not None:
        ju_id = ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(district_id))
        conn.execute(
            "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
            "VALUES (?, ?, 1, ?, ?)",
            (int(user_id), ju_id, assigned_by, ts),
        )
    elif role == "admin":
        if urban_body_unit_id is not None:
            ju = conn.execute(
                "SELECT id, unit_type, district_id FROM jurisdiction_units WHERE id = ? AND is_active = 1",
                (int(urban_body_unit_id),),
            ).fetchone()
            if ju is None or ju["unit_type"] not in ("urban_body", "mandal"):
                raise ValueError("Selected urban body / mandal jurisdiction unit does not exist.")
            if district_id is not None and ju["district_id"] != int(district_id):
                raise ValueError("Jurisdiction unit does not belong to the selected district.")
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), int(ju["id"]), assigned_by, ts),
            )
        elif mandal_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "mandal", mandal_id=int(mandal_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )
        elif district_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "district", district_id=int(district_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )
    elif role == "employee":
        clean_tvs = list(dict.fromkeys([int(tv) for tv in (town_village_ids or []) if tv is not None]))
        if clean_tvs:
            for idx, tv_id in enumerate(clean_tvs):
                ju_id = ensure_jurisdiction_unit_in_conn(conn, "town_village", town_village_id=tv_id)
                conn.execute(
                    "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (int(user_id), ju_id, 1 if idx == 0 else 0, assigned_by, ts),
                )
        elif mandal_id is not None:
            ju_id = ensure_jurisdiction_unit_in_conn(conn, "mandal", mandal_id=int(mandal_id))
            conn.execute(
                "INSERT OR IGNORE INTO user_jurisdictions (user_id, jurisdiction_unit_id, is_primary, assigned_by, created_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (int(user_id), ju_id, assigned_by, ts),
            )


def create_user_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    role: str,
    department_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    district_ids: list[int] | None = None,
    department_ids: list[int] | None = None,
    phone: str = "",
    email: str = "",
    *,
    employee_id: str = "",
    urban_body_unit_id: int | None = None,
    town_village_ids: list[int] | None = None,
) -> dict:
    """Create a subordinate staff account strictly one tier below actor's role and within jurisdiction."""
    require(actor, "manage_users")

    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}.")

    clean_username, clean_full_name = _validate_registration_inputs(username, full_name, password)
    clean_phone, clean_email = _validate_contact_fields(phone, email)
    clean_emp_id = sanitize_text(employee_id or "", max_length=40, field_name="Employee ID")
    pw_hash, salt = hash_password(password)

    all_dist_ids = list(dict.fromkeys([int(d) for d in (district_ids or []) if d is not None]))
    if district_id is not None and int(district_id) not in all_dist_ids:
        all_dist_ids.insert(0, int(district_id))
    primary_dist_id = all_dist_ids[0] if all_dist_ids else (
        int(actor["district_id"]) if actor and actor.get("district_id") is not None and actor.get("role") in ("super_admin", "admin") else None
    )
    eff_mandal_id = int(mandal_id) if mandal_id is not None else (
        int(actor["mandal_id"]) if actor and actor.get("mandal_id") is not None and actor.get("role") == "admin" else None
    )

    try:
        with closing(get_connection()) as conn, conn:
            dup_uname = conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = lower(?)",
                (clean_username,),
            ).fetchone()
            if dup_uname is not None:
                raise ValueError(f"Username '{clean_username}' is already taken.")
            resolved_dept_id = _validate_department_for_role(conn, role, department_id)
            for did in all_dist_ids:
                if conn.execute("SELECT 1 FROM districts WHERE id = ?", (did,)).fetchone() is None:
                    raise ValueError(f"District with id {did} does not exist.")
            if eff_mandal_id is not None:
                m_row = conn.execute("SELECT id, district_id FROM mandals WHERE id = ?", (eff_mandal_id,)).fetchone()
                if m_row is None:
                    raise ValueError("Selected mandal does not exist.")
                if primary_dist_id is None:
                    primary_dist_id = int(m_row["district_id"])
                elif int(m_row["district_id"]) != int(primary_dist_id):
                    raise ValueError("Selected mandal does not belong to the selected district.")
                if primary_dist_id not in all_dist_ids:
                    all_dist_ids.insert(0, int(primary_dist_id))

            _assert_actor_can_manage_target(
                conn,
                actor,
                role,
                target_district_id=primary_dist_id,
                target_mandal_id=eff_mandal_id,
            )

            cursor = conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role, department_id,
                     district_id, mandal_id, is_active, must_change_password, phone, email,
                     email_notifications, employee_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, 1, ?)
                """,
                (
                    clean_username,
                    clean_full_name,
                    pw_hash,
                    salt,
                    role,
                    resolved_dept_id,
                    primary_dist_id,
                    eff_mandal_id,
                    clean_phone,
                    clean_email,
                    clean_emp_id,
                ),
            )
            user_id = int(cursor.lastrowid)

            if role == "admin" and (all_dist_ids or primary_dist_id is not None):
                dists_for_aj = all_dist_ids or [int(primary_dist_id)]
                depts_scope = list(dict.fromkeys([int(x) for x in (department_ids or []) if x is not None]))
                if not depts_scope and department_id is not None:
                    depts_scope = [int(department_id)]
                for did in dists_for_aj:
                    if depts_scope:
                        for dep in depts_scope:
                            conn.execute(
                                "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                                "VALUES (?, ?, ?)",
                                (user_id, did, dep),
                            )
                    else:
                        conn.execute(
                            "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) "
                            "VALUES (?, ?, NULL)",
                            (user_id, did),
                        )

            _bind_user_jurisdictions_in_conn(
                conn,
                user_id,
                role,
                district_id=primary_dist_id,
                mandal_id=eff_mandal_id,
                urban_body_unit_id=urban_body_unit_id,
                town_village_ids=town_village_ids,
                assigned_by=actor.get("id"),
            )
            _write_audit_log(
                conn,
                actor,
                "STAFF_CREATED",
                "user",
                target_id=str(user_id),
                old_value="",
                new_value=f"role={role},dist={primary_dist_id},mandal={eff_mandal_id}",
                reason=f"Created by {actor.get('username', '')}",
            )
            row = conn.execute(_USER_SELECT + " WHERE u.id = ?", (user_id,)).fetchone()
            return _hydrate_user_in_conn(conn, row)
    except INTEGRITY_ERRORS:
        raise ValueError(f"Username '{clean_username}' is already taken.")


def create_staff_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    role: str,
    department_id: int | None = None,
) -> dict:
    """Alias for create_user_account."""
    return create_user_account(actor, username, full_name, password, role, department_id=department_id)


def _insert_staff_notification_in_conn(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    target_role: str,
    title: str,
    message: str,
    event_type: str = "staff_vacancy",
    now_str: str = "",
) -> None:
    ts = now_str or format_utc(utc_now())
    conn.execute(
        """
        INSERT INTO notifications
            (user_id, target_role, type, channel, status, title, body, message, is_read, created_at)
        VALUES (?, ?, ?, 'in_app', 'sent', ?, ?, ?, 0, ?)
        """,
        (int(user_id), target_role, event_type, title, message, message, ts),
    )


def set_user_active(actor: dict | None, target_user_id: int, is_active: bool) -> dict:
    """Soft-deactivate or reactivate a subordinate account one tier below actor."""
    require(actor, "manage_users")
    now_str = format_utc(utc_now())

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        if target["id"] == actor.get("id"):
            raise ValueError("You cannot deactivate or modify your own active status.")
        if target["role"] == "state_head" and not is_active and target["is_active"]:
            if _count_other_active_state_heads(conn, target["id"]) == 0:
                raise ValueError("Cannot deactivate the last remaining active State Head.")

        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn,
                actor,
                target["role"],
                target_district_id=target["district_id"],
                target_mandal_id=target["mandal_id"],
            )
        elif actor.get("role") != "state_head":
            raise PermissionError("Only State Head may suspend/reactivate citizen accounts directly.")

        old_state = "active" if target["is_active"] else "inactive"
        new_state = "active" if is_active else "inactive"
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if is_active else 0, target_user_id))
        if not is_active:
            revoke_all_user_sessions_in_conn(conn, target_user_id, now_str=now_str)
        _write_audit_log(
            conn,
            actor,
            "USER_ACTIVE_CHANGED",
            "user",
            target_id=str(target_user_id),
            old_value=old_state,
            new_value=new_state,
            reason=f"{target['role']} '{target['username']}' set {new_state} by {actor.get('username', '')}",
        )

        if not is_active and target["role"] == "employee":
            _cascade_employee_deactivation(conn, actor, target, target_user_id, now_str)
        elif not is_active and target["role"] == "admin":
            _cascade_admin_deactivation(conn, actor, target, target_user_id, now_str)
        elif not is_active and target["role"] == "super_admin":
            from core.auth.helpers import _find_next_active_supervisor_ids

            for sup in _find_next_active_supervisor_ids(conn, min_role="state_head"):
                _insert_staff_notification_in_conn(
                    conn,
                    user_id=sup["id"],
                    target_role=sup["role"],
                    title=f"District Super Admin Vacancy Alert: {target['full_name']}",
                    message=(
                        f"District Super Admin '{target['username']}' (district_id={target['district_id']}) "
                        "has been deactivated. Invite a replacement District Super Admin."
                    ),
                    now_str=now_str,
                )

        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def _cascade_employee_deactivation(conn, actor, target, target_user_id: int, now_str: str) -> None:
    from core.auth.helpers import _find_next_active_supervisor_ids

    open_rows = conn.execute(
        """
        SELECT id, status FROM complaints
        WHERE is_deleted = 0 AND assigned_to = ? AND status NOT IN ('Resolved', 'Closed', 'Withdrawn')
        """,
        (target_user_id,),
    ).fetchall()
    for cr in open_rows:
        old_st = cr["status"]
        conn.execute(
            """
            UPDATE complaints
            SET status = 'Awaiting Assignment', assigned_to = NULL, assigned_at = NULL,
                accepted_at = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now_str, cr["id"]),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'status', ?, 'Awaiting Assignment', ?, 'Awaiting Assignment', 'staff_update', ?, ?)
            """,
            (
                cr["id"],
                actor["id"],
                actor.get("username", ""),
                old_st,
                old_st,
                f"Employee '{target['username']}' deactivated — returned to Awaiting Assignment",
                now_str,
            ),
        )
    for sup in _find_next_active_supervisor_ids(
        conn, district_id=target["district_id"], mandal_id=target["mandal_id"], min_role="admin"
    ):
        _insert_staff_notification_in_conn(
            conn,
            user_id=sup["id"],
            target_role=sup["role"],
            title=f"Employee Deactivated & Vacancy Alert: {target['full_name']}",
            message=(
                f"Employee '{target['username']}' deactivated. "
                f"{len(open_rows)} open task(s) returned to Awaiting Assignment."
            ),
            now_str=now_str,
        )


def _cascade_admin_deactivation(conn, actor, target, target_user_id: int, now_str: str) -> None:
    from core.auth.helpers import _find_next_active_supervisor_ids

    j_rows = conn.execute(
        "SELECT district_id FROM admin_jurisdictions WHERE user_id = ?",
        (target_user_id,),
    ).fetchall()
    admin_dist_ids = list({jr["district_id"] for jr in j_rows})
    if target["district_id"] is not None and target["district_id"] not in admin_dist_ids:
        admin_dist_ids.append(target["district_id"])

    if target["mandal_id"] is not None:
        open_rows = conn.execute(
            """
            SELECT id, status FROM complaints
            WHERE is_deleted = 0 AND status NOT IN ('Resolved', 'Closed', 'Withdrawn')
              AND (assigned_by = ? OR (mandal_id = ? AND status IN ('Assigned', 'In Progress', 'Reopened')))
            """,
            (target_user_id, int(target["mandal_id"])),
        ).fetchall()
    elif admin_dist_ids:
        placeholders = ",".join("?" for _ in admin_dist_ids)
        open_rows = conn.execute(
            f"""
            SELECT id, status FROM complaints
            WHERE is_deleted = 0 AND status NOT IN ('Resolved', 'Closed', 'Withdrawn')
              AND (assigned_by = ? OR (district_id IN ({placeholders}) AND status IN ('Assigned', 'In Progress', 'Reopened')))
            """,
            (target_user_id, *admin_dist_ids),
        ).fetchall()
    else:
        open_rows = conn.execute(
            "SELECT id, status FROM complaints WHERE is_deleted = 0 AND status NOT IN ('Resolved', 'Closed', 'Withdrawn') AND assigned_by = ?",
            (target_user_id,),
        ).fetchall()

    for cr in open_rows:
        old_st = cr["status"]
        conn.execute(
            """
            UPDATE complaints
            SET status = 'Awaiting Assignment', assigned_to = NULL, assigned_by = NULL,
                assigned_at = NULL, accepted_at = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now_str, cr["id"]),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'status', ?, 'Awaiting Assignment', ?, 'Awaiting Assignment', 'staff_update', ?, ?)
            """,
            (
                cr["id"],
                actor["id"],
                actor.get("username", ""),
                old_st,
                old_st,
                f"Admin '{target['username']}' deactivated — returned to Awaiting Assignment",
                now_str,
            ),
        )
    for sup in _find_next_active_supervisor_ids(conn, district_id=target["district_id"], min_role="super_admin"):
        _insert_staff_notification_in_conn(
            conn,
            user_id=sup["id"],
            target_role=sup["role"],
            title=f"Mandal Admin Vacancy Alert: {target['full_name']}",
            message=(
                f"Mandal Admin '{target['username']}' deactivated. "
                f"{len(open_rows)} complaint(s) returned to Awaiting Assignment."
            ),
            now_str=now_str,
        )


def change_user_role(
    actor: dict | None,
    target_user_id: int,
    new_role: str,
    department_id: int | None = None,
) -> dict:
    """Change a user's role respecting 5-tier downward authority."""
    require(actor, "manage_users")
    if new_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{new_role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}.")

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        if target["id"] == actor.get("id"):
            raise ValueError("You cannot demote or change your own account role.")
        if (
            target["role"] == "state_head"
            and target["is_active"]
            and new_role != "state_head"
            and _count_other_active_state_heads(conn, target["id"]) == 0
        ):
            raise ValueError("Cannot demote the last remaining active State Head.")

        actor_rank = ROLE_RANK.get(actor.get("role", ""), 0)
        if ROLE_RANK.get(target["role"], 0) >= actor_rank or ROLE_RANK.get(new_role, 0) >= actor_rank:
            raise PermissionError("You can only manage accounts strictly below your own role tier.")

        _assert_actor_can_manage_target(
            conn,
            actor,
            new_role,
            target_district_id=target["district_id"],
            target_mandal_id=target["mandal_id"],
        )
        effective_dept_id = department_id if department_id is not None else target["department_id"]
        resolved_dept_id = _validate_department_for_role(conn, new_role, effective_dept_id)
        conn.execute(
            "UPDATE users SET role = ?, department_id = ? WHERE id = ?",
            (new_role, resolved_dept_id, target_user_id),
        )
        _write_audit_log(
            conn,
            actor,
            "ROLE_CHANGED",
            "user",
            target_id=str(target_user_id),
            old_value=target["role"],
            new_value=new_role,
            reason=f"Role updated by {actor.get('username', '')}",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def set_user_department(actor: dict | None, target_user_id: int, department_id: int | None) -> dict:
    """Assign or update a subordinate employee's department within actor's jurisdiction."""
    require(actor, "manage_users")
    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        _assert_actor_can_manage_target(
            conn,
            actor,
            target["role"],
            target_district_id=target["district_id"],
            target_mandal_id=target["mandal_id"],
        )
        resolved_dept_id = _validate_department_for_role(conn, target["role"], department_id)
        conn.execute("UPDATE users SET department_id = ? WHERE id = ?", (resolved_dept_id, target_user_id))
        _write_audit_log(
            conn,
            actor,
            "USER_DEPT_UPDATED",
            "user",
            target_id=str(target_user_id),
            old_value=str(target["department_id"]),
            new_value=str(resolved_dept_id),
            reason="Department updated",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (target_user_id,)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def reset_user_password(actor: dict | None, target_user_id: int) -> str:
    """Generate a temporary password for a direct subordinate within scope."""
    require(actor, "manage_users")
    temp_password = generate_temp_password(12)
    pw_hash, salt = hash_password(temp_password)

    with closing(get_connection()) as conn, conn:
        target = conn.execute(
            "SELECT id, username, role, district_id, mandal_id FROM users WHERE id = ?",
            (target_user_id,),
        ).fetchone()
        if target is None:
            raise ValueError(f"User with id {target_user_id} not found.")
        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn,
                actor,
                target["role"],
                target_district_id=target["district_id"],
                target_mandal_id=target["mandal_id"],
            )
        elif actor.get("role") != "state_head":
            raise PermissionError("Only State Head may force password reset for citizen accounts.")

        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 1, "
            "failed_login_attempts = 0, locked_until = NULL WHERE id = ?",
            (pw_hash, salt, target_user_id),
        )
        conn.execute("DELETE FROM login_attempts WHERE username = ?", (target["username"],))
        _write_audit_log(
            conn,
            actor,
            "FORCE_PASSWORD_RESET",
            "user",
            target_id=str(target_user_id),
            old_value="",
            new_value="must_change_password=1",
            reason=f"Temporary password issued by {actor.get('username', '')}",
        )
    return temp_password


def get_user_jurisdictions(user_id: int) -> list[dict]:
    """Return admin_jurisdictions rows joined with district and optional department names."""
    with closing(get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT aj.id, aj.user_id, aj.district_id, dist.name AS district_name,
                   aj.department_id, dep.name AS department_name
            FROM admin_jurisdictions aj
            JOIN districts dist ON dist.id = aj.district_id
            LEFT JOIN departments dep ON dep.id = aj.department_id
            WHERE aj.user_id = ?
            ORDER BY dist.name, dep.name
            """,
            (int(user_id),),
        ).fetchall()
        if not rows:
            u = conn.execute(
                """
                SELECT u.district_id, dist.name AS district_name
                FROM users u LEFT JOIN districts dist ON dist.id = u.district_id
                WHERE u.id = ? AND u.district_id IS NOT NULL
                """,
                (int(user_id),),
            ).fetchone()
            if u:
                return [{
                    "id": None,
                    "user_id": int(user_id),
                    "district_id": u["district_id"],
                    "district_name": u["district_name"],
                    "department_id": None,
                    "department_name": None,
                }]
    return [dict(r) for r in rows]


def create_admin_account(
    actor: dict | None,
    username: str,
    full_name: str,
    password: str,
    district_ids: list[int],
    department_ids: list[int] | None = None,
    phone: str = "",
    email: str = "",
) -> dict:
    """Create a district-scoped Admin account."""
    require(actor, "manage_admins")
    if not district_ids:
        raise ValueError("Select at least one district for the Admin account.")
    return create_user_account(
        actor,
        username,
        full_name,
        password,
        role="admin",
        district_ids=district_ids,
        department_ids=department_ids,
        phone=phone,
        email=email,
    )


def update_admin_jurisdiction(
    actor: dict | None,
    admin_user_id: int,
    district_ids: list[int],
    department_ids: list[int] | None = None,
) -> dict:
    """Replace an admin's district & optional department jurisdiction."""
    require(actor, "manage_admins")
    clean_dists = list(dict.fromkeys([int(d) for d in (district_ids or []) if d is not None]))
    if not clean_dists:
        raise ValueError("An Admin must be assigned at least one district.")
    clean_depts = list(dict.fromkeys([int(x) for x in (department_ids or []) if x is not None]))

    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT id, role FROM users WHERE id = ?", (int(admin_user_id),)).fetchone()
        if target is None or target["role"] != "admin":
            raise ValueError("Target account must be an Admin user.")
        for did in clean_dists:
            if conn.execute("SELECT 1 FROM districts WHERE id = ?", (did,)).fetchone() is None:
                raise ValueError(f"District {did} does not exist.")
            _assert_actor_can_manage_target(conn, actor, "admin", target_district_id=did)

        conn.execute("UPDATE users SET district_id = ? WHERE id = ?", (clean_dists[0], int(admin_user_id)))
        conn.execute("DELETE FROM admin_jurisdictions WHERE user_id = ?", (int(admin_user_id),))
        for did in clean_dists:
            if clean_depts:
                for dep in clean_depts:
                    conn.execute(
                        "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, ?)",
                        (int(admin_user_id), did, dep),
                    )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
                    (int(admin_user_id), did),
                )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(admin_user_id),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def set_user_jurisdiction(
    actor: dict | None,
    target_user_id: int,
    district_id: int | None,
    mandal_id: int | None = None,
    *,
    town_village_ids: list[int] | None = None,
    urban_body_unit_id: int | None = None,
) -> dict:
    """Set district/mandal/village jurisdiction for a subordinate account within actor's scope."""
    require(actor, "manage_users")
    with closing(get_connection()) as conn, conn:
        target = conn.execute("SELECT id, role, district_id, mandal_id FROM users WHERE id = ?", (int(target_user_id),)).fetchone()
        if target is None:
            raise ValueError("User not found.")
        eff_dist = int(district_id) if district_id is not None else target["district_id"]
        eff_mandal = int(mandal_id) if mandal_id is not None else None
        if target["role"] != "user":
            _assert_actor_can_manage_target(
                conn, actor, target["role"], target_district_id=eff_dist, target_mandal_id=eff_mandal
            )
        if district_id is not None and conn.execute("SELECT 1 FROM districts WHERE id = ?", (int(district_id),)).fetchone() is None:
            raise ValueError("Selected district does not exist.")
        if mandal_id is not None and conn.execute("SELECT 1 FROM mandals WHERE id = ?", (int(mandal_id),)).fetchone() is None:
            raise ValueError("Selected mandal does not exist.")
        conn.execute(
            "UPDATE users SET district_id = ?, mandal_id = ?, needs_jurisdiction = 0 WHERE id = ?",
            (int(district_id) if district_id is not None else None, int(mandal_id) if mandal_id is not None else None, int(target_user_id)),
        )
        if target["role"] == "admin" and district_id is not None:
            conn.execute("DELETE FROM admin_jurisdictions WHERE user_id = ?", (int(target_user_id),))
            conn.execute(
                "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
                (int(target_user_id), int(district_id)),
            )
        _bind_user_jurisdictions_in_conn(
            conn,
            int(target_user_id),
            target["role"],
            district_id=int(district_id) if district_id is not None else None,
            mandal_id=int(mandal_id) if mandal_id is not None else None,
            urban_body_unit_id=urban_body_unit_id,
            town_village_ids=town_village_ids,
            assigned_by=actor.get("id"),
        )
        _write_audit_log(
            conn,
            actor,
            "JURISDICTION_UPDATED",
            "user",
            target_id=str(target_user_id),
            old_value=f"dist={target['district_id']},mandal={target['mandal_id']}",
            new_value=f"dist={district_id},mandal={mandal_id},villages={len(town_village_ids or [])}",
            reason="Jurisdiction updated",
        )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(target_user_id),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def reassign_district_to_admin(
    actor: dict | None,
    district_id: int,
    target_admin_id: int,
    from_admin_id: int | None = None,
) -> dict:
    """Assign district jurisdiction to target_admin_id (optionally removing from from_admin_id)."""
    require(actor, "manage_admins")
    with closing(get_connection()) as conn, conn:
        if conn.execute("SELECT 1 FROM districts WHERE id = ?", (int(district_id),)).fetchone() is None:
            raise ValueError("Selected district does not exist.")
        adm = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (int(target_admin_id),)).fetchone()
        if adm is None or adm["role"] != "admin" or not adm["is_active"]:
            raise ValueError("Target user must be an active Admin.")
        conn.execute(
            "INSERT OR IGNORE INTO admin_jurisdictions (user_id, district_id, department_id) VALUES (?, ?, NULL)",
            (int(target_admin_id), int(district_id)),
        )
        conn.execute(
            "UPDATE users SET district_id = COALESCE(district_id, ?) WHERE id = ?",
            (int(district_id), int(target_admin_id)),
        )
        if from_admin_id is not None and int(from_admin_id) != int(target_admin_id):
            conn.execute(
                "DELETE FROM admin_jurisdictions WHERE user_id = ? AND district_id = ?",
                (int(from_admin_id), int(district_id)),
            )
            remaining = conn.execute(
                "SELECT district_id FROM admin_jurisdictions WHERE user_id = ? ORDER BY id LIMIT 1",
                (int(from_admin_id),),
            ).fetchone()
            conn.execute(
                "UPDATE users SET district_id = ? WHERE id = ?",
                (remaining["district_id"] if remaining else None, int(from_admin_id)),
            )
        updated = conn.execute(_USER_SELECT + " WHERE u.id = ?", (int(target_admin_id),)).fetchone()
        return _hydrate_user_in_conn(conn, updated)


def get_all_users(actor: dict | None) -> list[dict]:
    """Return accounts visible within actor's tier and jurisdiction."""
    require(actor, "manage_users")
    role = actor.get("role")
    clauses = ["1=1"]
    params: list = []

    if role == "super_admin":
        a_dist = actor.get("district_id")
        if a_dist is not None:
            clauses.append("u.role IN ('admin', 'employee') AND u.district_id = ?")
            params.append(int(a_dist))
        else:
            clauses.append("u.role IN ('admin', 'employee')")
    elif role == "admin":
        a_mandal = actor.get("mandal_id")
        a_dist = actor.get("district_id")
        if a_mandal is not None:
            clauses.append("u.role = 'employee' AND u.mandal_id = ?")
            params.append(int(a_mandal))
        elif a_dist is not None:
            clauses.append("u.role = 'employee' AND u.district_id = ?")
            params.append(int(a_dist))
        else:
            clauses.append("u.role = 'employee'")

    with closing(get_connection()) as conn:
        rows = conn.execute(_USER_SELECT + f" WHERE {' AND '.join(clauses)} ORDER BY u.id", tuple(params)).fetchall()
        j_rows = conn.execute(
            """
            SELECT aj.user_id, dist.name AS district_name, dep.name AS department_name
            FROM admin_jurisdictions aj
            JOIN districts dist ON dist.id = aj.district_id
            LEFT JOIN departments dep ON dep.id = aj.department_id
            """
        ).fetchall()
        uj_rows = conn.execute(
            """
            SELECT uj.user_id, ju.id AS unit_id, ju.unit_type, ju.name AS unit_name, ju.town_village_id
            FROM user_jurisdictions uj
            JOIN jurisdiction_units ju ON ju.id = uj.jurisdiction_unit_id
            WHERE ju.is_active = 1
            """
        ).fetchall()

    j_map: dict[int, list[str]] = {}
    for jr in j_rows:
        lbl = jr["district_name"] + (f" ({jr['department_name']})" if jr["department_name"] else "")
        j_map.setdefault(jr["user_id"], []).append(lbl)

    uj_map: dict[int, list[dict]] = {}
    for ur in uj_rows:
        uj_map.setdefault(ur["user_id"], []).append(dict(ur))

    return [
        {
            "id":                    row["id"],
            "username":              row["username"],
            "full_name":             row["full_name"],
            "role":                  row["role"],
            "department_id":         row["department_id"],
            "department":            row["department_name"],
            "district_id":           row["district_id"],
            "district":              row["district_name"],
            "mandal_id":             row["mandal_id"],
            "mandal":                row["mandal_name"],
            "employee_id":           row["employee_id"] if "employee_id" in row.keys() else "",
            "needs_jurisdiction":    bool(row["needs_jurisdiction"]) if "needs_jurisdiction" in row.keys() else False,
            "mobile_verified":       bool(row["mobile_verified"]) if "mobile_verified" in row.keys() else False,
            "jurisdiction_units":    uj_map.get(row["id"], []),
            "jurisdiction_unit_ids": [int(u["unit_id"]) for u in uj_map.get(row["id"], [])],
            "town_village_ids":      [int(u["town_village_id"]) for u in uj_map.get(row["id"], []) if u.get("town_village_id") is not None],
            "jurisdictions":         ", ".join(j_map.get(row["id"], [])),
            "is_active":             bool(row["is_active"]),
            "must_change_password":  bool(row["must_change_password"]),
            "preferred_language":    row["preferred_language"],
            "phone":                 row["phone"],
            "email":                 row["email"],
            "email_verified":        bool(row["email_verified"]),
            "email_notifications":   bool(row["email_notifications"]),
            "in_app_notifications":  bool(row["in_app_notifications"]),
            "confirmed_spam_count":  int(row["confirmed_spam_count"] or 0),
            "spam_blocked_until":    row["spam_blocked_until"],
        }
        for row in rows
    ]


def get_staff_vacancies(actor: dict | None) -> dict:
    """Report coverage vacancies across districts, mandals, and understaffed villages."""
    require(actor, "view_all")
    role = actor.get("role")
    eff_dist = int(actor["district_id"]) if role in ("super_admin", "admin") and actor.get("district_id") is not None else None
    eff_mandal = int(actor["mandal_id"]) if role == "admin" and actor.get("mandal_id") is not None else None

    with closing(get_connection()) as conn:
        vacant_districts: list[dict] = []
        if role == "state_head":
            vacant_districts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT d.id AS district_id, d.name AS district_name
                    FROM districts d
                    WHERE COALESCE(d.is_active, 1) = 1
                      AND NOT EXISTS (
                        SELECT 1 FROM users u WHERE u.role = 'super_admin' AND u.is_active = 1 AND u.district_id = d.id
                      )
                    ORDER BY d.name
                    """
                ).fetchall()
            ]

        vacant_mandals: list[dict] = []
        if role in ("state_head", "super_admin"):
            m_clause = "WHERE COALESCE(m.is_active, 1) = 1"
            m_params: list = []
            if eff_dist is not None:
                m_clause += " AND m.district_id = ?"
                m_params.append(eff_dist)
            vacant_mandals = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT m.id AS mandal_id, m.name AS mandal_name, d.id AS district_id, d.name AS district_name
                    FROM mandals m
                    JOIN districts d ON d.id = m.district_id
                    {m_clause}
                      AND NOT EXISTS (
                        SELECT 1 FROM users u WHERE u.role = 'admin' AND u.is_active = 1 AND u.mandal_id = m.id
                      )
                    ORDER BY d.name, m.name
                    """,
                    tuple(m_params),
                ).fetchall()
            ]

    from core.locations import get_mandal_village_coverage

    village_rows = get_mandal_village_coverage(actor, mandal_id=eff_mandal, district_id=eff_dist)
    return {
        "vacant_districts": vacant_districts,
        "vacant_mandals": vacant_mandals,
        "understaffed_villages": [v for v in village_rows if v["vacancy_gap"] > 0],
    }


def get_audit_logs(actor: dict | None, *, action: str | None = None, limit: int = 100) -> list[dict]:
    """Return system/role/jurisdiction `audit_logs` rows."""
    require(actor, "view_admin_oversight")
    clauses = ["1=1"]
    params: list = []
    if action:
        clauses.append("action = ?")
        params.append(action)

    dist_pattern = None
    if actor.get("role") == "super_admin":
        a_dist = actor.get("district_id")
        if a_dist is not None:
            dist_pattern = re.compile(rf"(?:^|[^0-9A-Za-z_])dist={int(a_dist)}(?:$|[^0-9])")
            clauses.append("(actor = ? OR new_value LIKE ? OR old_value LIKE ?)")
            params.extend([actor.get("username", ""), f"%dist={int(a_dist)}%", f"%dist={int(a_dist)}%"])
        else:
            clauses.append("actor = ?")
            params.append(actor.get("username", ""))

    fetch_limit = int(limit) * 5 if dist_pattern is not None else int(limit)
    with closing(get_connection()) as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_logs WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            (*params, fetch_limit),
        ).fetchall()

    out = [dict(r) for r in rows]
    if dist_pattern is not None:
        actor_uname = actor.get("username", "")
        out = [
            r
            for r in out
            if r.get("actor") == actor_uname
            or bool(dist_pattern.search(str(r.get("new_value") or "")))
            or bool(dist_pattern.search(str(r.get("old_value") or "")))
        ]
    return out[: int(limit)]
