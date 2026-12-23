"""Schema migration and default seeding helpers."""

from datetime import datetime, timedelta, timezone
import sqlite3

from core.logging_setup import get_logger
from .schema import DEFAULT_SLA_HOURS, _DEFAULT_DEPARTMENTS, _HYDERABAD_WARDS

_logger = get_logger("database.migrations")

def _is_postgres_conn(conn) -> bool:
    return hasattr(conn, "_engine")


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


def _table_sql(conn: sqlite3.Connection, table_name: str) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row["sql"] if row and row["sql"] else ""


def _seed_departments_in_conn(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM departments").fetchone()[0]
    if count == 0:
        for name, description in _DEFAULT_DEPARTMENTS:
            conn.execute(
                "INSERT INTO departments (name, description, is_active) VALUES (?, ?, 1)",
                (name, description),
            )
    else:
        fallback = conn.execute(
            "SELECT id FROM departments WHERE lower(name) = 'general / other'"
        ).fetchone()
        if fallback is None:
            conn.execute(
                "INSERT INTO departments (name, description, is_active) VALUES (?, ?, 1)",
                _DEFAULT_DEPARTMENTS[-1],
            )


def _seed_wards_in_conn(conn: sqlite3.Connection) -> None:
    for name, lat, lon in _HYDERABAD_WARDS:
        conn.execute(
            "INSERT OR IGNORE INTO wards (name, lat, lon, polygon) VALUES (?, ?, ?, '')",
            (name, lat, lon),
        )


def _seed_sla_policies_in_conn(conn: sqlite3.Connection) -> None:
    depts = conn.execute("SELECT id FROM departments").fetchall()
    for dept in depts:
        for priority, hours in DEFAULT_SLA_HOURS.items():
            conn.execute(
                "INSERT OR IGNORE INTO sla_policies (department_id, priority, target_hours) "
                "VALUES (?, ?, ?)",
                (dept["id"], priority, hours),
            )


def _compute_due_at_from(created_at_str: str | None, target_hours: int) -> str:
    from core.utils import format_utc, parse_utc

    base_dt = parse_utc(created_at_str) or datetime.now(timezone.utc)
    return format_utc(base_dt + timedelta(hours=target_hours))


def _migrate_users(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "users")
    if not cols:
        return
    add_cols = [
        ("department_id",         "INTEGER REFERENCES departments(id)"),
        ("district_id",           "INTEGER REFERENCES districts(id)"),
        ("mandal_id",             "INTEGER REFERENCES mandals(id)"),
        ("is_active",             "INTEGER NOT NULL DEFAULT 1"),
        ("must_change_password",  "INTEGER NOT NULL DEFAULT 0"),
        ("failed_login_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("locked_until",          "TEXT"),
        ("preferred_language",    "TEXT NOT NULL DEFAULT 'en'"),
        ("phone",                 "TEXT DEFAULT ''"),
        ("email",                 "TEXT DEFAULT ''"),
        ("email_verified",        "INTEGER NOT NULL DEFAULT 0"),
        ("email_notifications",   "INTEGER NOT NULL DEFAULT 1"),
        ("in_app_notifications",  "INTEGER NOT NULL DEFAULT 1"),
        ("confirmed_spam_count",  "INTEGER NOT NULL DEFAULT 0"),
        ("spam_blocked_until",    "TEXT"),
        ("anonymized_at",         "TEXT"),
        ("employee_id",           "TEXT DEFAULT ''"),
        ("needs_jurisdiction",    "INTEGER NOT NULL DEFAULT 0"),
        ("mobile_verified",       "INTEGER NOT NULL DEFAULT 0"),
        ("last_otp_at",           "TEXT"),
    ]
    for col_name, col_def in add_cols:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

    water = conn.execute("SELECT id FROM departments WHERE name = 'Water'").fetchone()
    if water:
        conn.execute(
            "UPDATE users SET department_id = ? "
            "WHERE username = 'employee' AND role = 'employee' AND department_id IS NULL",
            (water["id"],),
        )

    ddl = _table_sql(conn, "users")
    if ddl and "'state_head'" not in ddl:
        if _is_postgres_conn(conn):
            conn.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check")
            conn.execute(
                "ALTER TABLE users ADD CONSTRAINT users_role_check "
                "CHECK (role IN ('user','employee','admin','super_admin','state_head'))"
            )
            return
        all_cols = sorted(_table_columns(conn, "users"))
        conn.execute("""
            CREATE TABLE users_new (
                id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                username              TEXT UNIQUE NOT NULL,
                full_name             TEXT NOT NULL,
                password_hash         TEXT NOT NULL,
                salt                  TEXT NOT NULL,
                role                  TEXT NOT NULL CHECK(role IN ('user','employee','admin','super_admin','state_head')),
                department_id         INTEGER REFERENCES departments(id),
                district_id           INTEGER REFERENCES districts(id),
                mandal_id             INTEGER REFERENCES mandals(id),
                is_active             INTEGER NOT NULL DEFAULT 1,
                must_change_password  INTEGER NOT NULL DEFAULT 0,
                failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until          TEXT,
                preferred_language    TEXT NOT NULL DEFAULT 'en',
                phone                 TEXT DEFAULT '',
                email                 TEXT DEFAULT '',
                email_verified        INTEGER NOT NULL DEFAULT 0,
                email_notifications   INTEGER NOT NULL DEFAULT 1,
                in_app_notifications  INTEGER NOT NULL DEFAULT 1,
                confirmed_spam_count  INTEGER NOT NULL DEFAULT 0,
                spam_blocked_until    TEXT,
                anonymized_at         TEXT,
                employee_id           TEXT DEFAULT '',
                needs_jurisdiction    INTEGER NOT NULL DEFAULT 0,
                mobile_verified       INTEGER NOT NULL DEFAULT 0,
                last_otp_at           TEXT,
                created_at            TEXT DEFAULT (datetime('now'))
            )
        """)
        new_cols = sorted(_table_columns(conn, "users_new"))
        common = [c for c in new_cols if c in all_cols]
        col_sql = ", ".join(common)
        conn.execute(f"INSERT INTO users_new ({col_sql}) SELECT {col_sql} FROM users")
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")


def _migrate_complaint_updates(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "complaint_updates")
    if not cols:
        return
    ddl = _table_sql(conn, "complaint_updates")
    needs_rebuild = bool(
        ddl
        and (
            "employee_id  INTEGER NOT NULL" in ddl
            or "employee_id INTEGER NOT NULL" in ddl
            or "actor_label" not in cols
        )
    )
    if not needs_rebuild or _is_postgres_conn(conn):
        if _is_postgres_conn(conn):
            conn.execute("ALTER TABLE complaint_updates ALTER COLUMN employee_id DROP NOT NULL")
        if "actor_label" not in cols:
            conn.execute("ALTER TABLE complaint_updates ADD COLUMN actor_label TEXT NOT NULL DEFAULT ''")
        if "field_name" not in cols:
            conn.execute(
                "ALTER TABLE complaint_updates ADD COLUMN field_name TEXT NOT NULL DEFAULT 'status'"
            )
        if "old_value" not in cols:
            conn.execute("ALTER TABLE complaint_updates ADD COLUMN old_value TEXT DEFAULT ''")
            conn.execute("UPDATE complaint_updates SET old_value = COALESCE(old_status, '')")
        if "new_value" not in cols:
            conn.execute("ALTER TABLE complaint_updates ADD COLUMN new_value TEXT DEFAULT ''")
            conn.execute("UPDATE complaint_updates SET new_value = COALESCE(new_status, '')")
        if "source" not in cols:
            conn.execute(
                "ALTER TABLE complaint_updates ADD COLUMN source TEXT NOT NULL DEFAULT 'staff_update'"
            )
        return

    conn.execute("""
        CREATE TABLE complaint_updates_new (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            complaint_id INTEGER NOT NULL REFERENCES complaints(id),
            employee_id  INTEGER REFERENCES users(id),
            actor_label  TEXT NOT NULL DEFAULT '',
            field_name   TEXT NOT NULL DEFAULT 'status',
            old_status   TEXT DEFAULT '',
            new_status   TEXT DEFAULT '',
            old_value    TEXT DEFAULT '',
            new_value    TEXT DEFAULT '',
            source       TEXT NOT NULL DEFAULT 'staff_update',
            remark       TEXT DEFAULT '',
            created_at   TEXT DEFAULT (datetime('now'))
        )
    """)

    rows = conn.execute("""
        SELECT cu.*, u.username AS uname
        FROM complaint_updates cu
        LEFT JOIN users u ON u.id = cu.employee_id
        ORDER BY cu.id
    """).fetchall()
    for r in rows:
        field_name = r["field_name"] if "field_name" in cols else "status"
        old_status = (r["old_status"] if "old_status" in cols else "") or ""
        new_status = (r["new_status"] if "new_status" in cols else "") or ""
        old_val = (r["old_value"] if "old_value" in cols else old_status) or ""
        new_val = (r["new_value"] if "new_value" in cols else new_status) or ""
        src = (r["source"] if "source" in cols else "staff_update") or "staff_update"
        actor = (r["actor_label"] if "actor_label" in cols else None) or r["uname"] or "system"
        conn.execute(
            """
            INSERT INTO complaint_updates_new
                (id, complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["id"], r["complaint_id"], r["employee_id"], actor, field_name,
                old_status, new_status, old_val, new_val, src, r["remark"] or "", r["created_at"],
            ),
        )

    conn.execute("DROP TABLE complaint_updates")
    conn.execute("ALTER TABLE complaint_updates_new RENAME TO complaint_updates")


def _migrate_complaints(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "complaints")
    if not cols:
        return

    if "incident_id" not in cols:
        legacy_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='complaints_legacy_v1'"
        ).fetchone()
        if legacy_exists:
            conn.execute("DROP TABLE complaints")
        else:
            conn.execute("ALTER TABLE complaints RENAME TO complaints_legacy_v1")
        return

    ddl = _table_sql(conn, "complaints")
    required_cols = {
        "department_id", "ward_id", "latitude", "longitude", "assigned_to", "assigned_at",
        "due_at", "escalation_level", "resolved_at", "reopen_count", "is_deleted",
    }
    needs_rebuild = bool(
        ddl
        and (
            not required_cols.issubset(cols)
            or "'Reopened'" not in ddl
            or "'Closed'" not in ddl
            or "'Awaiting Assignment'" not in ddl
            or "'Submitted'" not in ddl
            or "'Withdrawn'" not in ddl
            or "'Paused'" not in ddl
            or "(0, 1, 2, 3)" not in ddl
        )
    )
    if not needs_rebuild:
        return
    if _is_postgres_conn(conn):
        conn.execute("ALTER TABLE complaints DROP CONSTRAINT IF EXISTS complaints_status_check")
        conn.execute(
            "ALTER TABLE complaints ADD CONSTRAINT complaints_status_check CHECK "
            "(status IN ('Submitted','Awaiting Assignment','Pending','Assigned','In Progress','Paused','Resolved','Reopened','Closed','Withdrawn'))"
        )
        conn.execute("ALTER TABLE complaints DROP CONSTRAINT IF EXISTS complaints_escalation_level_check")
        conn.execute(
            "ALTER TABLE complaints ADD CONSTRAINT complaints_escalation_level_check CHECK (escalation_level IN (0, 1, 2, 3))"
        )
        return

    _seed_departments_in_conn(conn)
    _seed_sla_policies_in_conn(conn)

    dept_rows = conn.execute("SELECT id, name FROM departments").fetchall()
    name_to_id = {r["name"].strip().lower(): r["id"] for r in dept_rows}
    fallback_id = name_to_id["general / other"]

    sla_rows = conn.execute("SELECT department_id, priority, target_hours FROM sla_policies").fetchall()
    sla_map = {(r["department_id"], r["priority"]): r["target_hours"] for r in sla_rows}

    conn.execute("""
        CREATE TABLE complaints_new (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id      TEXT UNIQUE NOT NULL,
            user_id          INTEGER NOT NULL REFERENCES users(id),
            text             TEXT NOT NULL,
            location         TEXT NOT NULL DEFAULT '',
            department_id    INTEGER NOT NULL REFERENCES departments(id),
            ward_id          INTEGER REFERENCES wards(id),
            state_id         INTEGER REFERENCES states(id),
            district_id      INTEGER REFERENCES districts(id),
            mandal_id        INTEGER REFERENCES mandals(id),
            area_id          INTEGER REFERENCES areas(id),
            pincode          TEXT DEFAULT '',
            latitude         REAL,
            longitude        REAL,
            priority         TEXT NOT NULL CHECK(priority IN ('High','Medium','Low')),
            status           TEXT NOT NULL DEFAULT 'Pending'
                                 CHECK(status IN ('Submitted','Awaiting Assignment','Pending','Assigned','In Progress','Paused','Resolved','Reopened','Closed','Withdrawn')),
            assigned_to      INTEGER REFERENCES users(id),
            assigned_by      INTEGER REFERENCES users(id),
            assigned_at      TEXT,
            accepted_at      TEXT,
            assignment_instructions TEXT DEFAULT '',
            due_at           TEXT,
            escalation_level INTEGER NOT NULL DEFAULT 0 CHECK(escalation_level IN (0, 1, 2, 3)),
            unassigned_escalated INTEGER NOT NULL DEFAULT 0,
            unassigned_escalated_at TEXT,
            resolved_at      TEXT,
            reopen_count     INTEGER NOT NULL DEFAULT 0,
            is_deleted       INTEGER NOT NULL DEFAULT 0,
            ml_suggested_department TEXT,
            ml_confidence           REAL,
            ml_top_terms            TEXT DEFAULT '[]',
            duration_hours          REAL,
            duration_matched_text   TEXT DEFAULT '',
            duration_confidence     REAL,
            is_recurring            INTEGER NOT NULL DEFAULT 0,
            priority_reason         TEXT DEFAULT '',
            created_at       TEXT DEFAULT (datetime('now')),
            updated_at       TEXT DEFAULT (datetime('now'))
        )
    """)

    old_rows = conn.execute("SELECT * FROM complaints ORDER BY id").fetchall()
    for r in old_rows:
        if "department_id" in cols and r["department_id"] is not None:
            mapped_dept_id = r["department_id"]
        else:
            old_dept = (r["department"] if "department" in cols else "") or ""
            mapped_dept_id = name_to_id.get(old_dept.strip().lower(), fallback_id)

        prio = r["priority"]
        target_hours = sla_map.get((mapped_dept_id, prio), DEFAULT_SLA_HOURS.get(prio, 48))
        due_at = (r["due_at"] if "due_at" in cols else None) or _compute_due_at_from(
            r["created_at"], target_hours
        )
        ward_id = r["ward_id"] if "ward_id" in cols else None
        lat = r["latitude"] if "latitude" in cols else None
        lon = r["longitude"] if "longitude" in cols else None
        assigned_to = r["assigned_to"] if "assigned_to" in cols else None
        assigned_at = r["assigned_at"] if "assigned_at" in cols else None
        esc_level = (r["escalation_level"] if "escalation_level" in cols else 0) or 0
        resolved_at = r["resolved_at"] if "resolved_at" in cols else None
        if resolved_at is None and r["status"] in ("Resolved", "Closed"):
            resolved_at = r["updated_at"] or r["created_at"]
        reopen_count = (r["reopen_count"] if "reopen_count" in cols else 0) or 0
        is_del = (r["is_deleted"] if "is_deleted" in cols else 0) or 0

        conn.execute(
            """
            INSERT INTO complaints_new
                (id, incident_id, user_id, text, location, department_id, ward_id,
                 state_id, district_id, mandal_id, area_id, pincode,
                 latitude, longitude, priority, status, assigned_to, assigned_by, assigned_at,
                 accepted_at, assignment_instructions, due_at, escalation_level,
                 unassigned_escalated, unassigned_escalated_at,
                 resolved_at, reopen_count, is_deleted,
                 ml_suggested_department, ml_confidence, ml_top_terms,
                 duration_hours, duration_matched_text, duration_confidence, is_recurring, priority_reason,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["id"], r["incident_id"], r["user_id"], r["text"], r["location"] or "",
                mapped_dept_id, ward_id,
                r["state_id"] if "state_id" in cols else None,
                r["district_id"] if "district_id" in cols else None,
                r["mandal_id"] if "mandal_id" in cols else None,
                r["area_id"] if "area_id" in cols else None,
                (r["pincode"] if "pincode" in cols else "") or "",
                lat, lon, prio, r["status"],
                assigned_to,
                r["assigned_by"] if "assigned_by" in cols else None,
                assigned_at,
                r["accepted_at"] if "accepted_at" in cols else None,
                (r["assignment_instructions"] if "assignment_instructions" in cols else "") or "",
                due_at, esc_level,
                (r["unassigned_escalated"] if "unassigned_escalated" in cols else 0) or 0,
                r["unassigned_escalated_at"] if "unassigned_escalated_at" in cols else None,
                resolved_at, reopen_count, is_del,
                r["ml_suggested_department"] if "ml_suggested_department" in cols else None,
                r["ml_confidence"] if "ml_confidence" in cols else None,
                (r["ml_top_terms"] if "ml_top_terms" in cols else "[]") or "[]",
                r["duration_hours"] if "duration_hours" in cols else None,
                (r["duration_matched_text"] if "duration_matched_text" in cols else "") or "",
                r["duration_confidence"] if "duration_confidence" in cols else None,
                (r["is_recurring"] if "is_recurring" in cols else 0) or 0,
                (r["priority_reason"] if "priority_reason" in cols else "") or "",
                r["created_at"], r["updated_at"],
            ),
        )

    conn.execute("DROP TABLE complaints")
    conn.execute("ALTER TABLE complaints_new RENAME TO complaints")


def _backfill_structured_locations_in_conn(conn: sqlite3.Connection) -> None:
    """Backfill district centroids, complaint country_id, and formatted_address for pre-existing rows."""
    conn.execute(
        """
        UPDATE districts
        SET latitude = (
                SELECT AVG(a.latitude) FROM areas a
                WHERE a.district_id = districts.id AND a.latitude IS NOT NULL
            ),
            longitude = (
                SELECT AVG(a.longitude) FROM areas a
                WHERE a.district_id = districts.id AND a.longitude IS NOT NULL
            )
        WHERE latitude IS NULL OR longitude IS NULL
        """
    )
    conn.execute(
        """
        UPDATE complaints
        SET country_id = COALESCE(
            (SELECT s.country_id FROM states s WHERE s.id = complaints.state_id),
            1
        )
        WHERE country_id IS NULL
          AND (state_id IS NOT NULL OR district_id IS NOT NULL OR area_id IS NOT NULL)
        """
    )

    rows = conn.execute(
        """
        SELECT c.id, c.location, c.house_no, c.street, c.landmark, c.pincode, c.digipin,
               ar.name AS area_name, tv.name AS tv_name, m.name AS mandal_name,
               d.name AS district_name, s.name AS state_name, co.name AS country_name
        FROM complaints c
        LEFT JOIN areas ar ON ar.id = c.area_id
        LEFT JOIN towns_villages tv ON tv.id = c.town_village_id
        LEFT JOIN mandals m ON m.id = c.mandal_id
        LEFT JOIN districts d ON d.id = c.district_id
        LEFT JOIN states s ON s.id = c.state_id
        LEFT JOIN countries co ON co.id = c.country_id
        WHERE COALESCE(c.formatted_address, '') = ''
        """
    ).fetchall()

    for r in rows:
        parts = []
        for val in (r["house_no"], r["street"], r["landmark"]):
            v = str(val or "").strip()
            if v and v not in parts:
                parts.append(v)
        if not parts and str(r["location"] or "").strip():
            parts.append(str(r["location"]).strip())
        for val in (r["area_name"], r["tv_name"], r["mandal_name"], r["district_name"]):
            v = str(val or "").strip()
            if v and v not in parts:
                parts.append(v)
        state_str = str(r["state_name"] or "").strip()
        pin_str = str(r["pincode"] or "").strip()
        if state_str and pin_str:
            parts.append(f"{state_str} - {pin_str}")
        elif state_str:
            parts.append(state_str)
        elif pin_str:
            parts.append(pin_str)
        c_str = str(r["country_name"] or "").strip()
        if c_str:
            parts.append(c_str)
        if str(r["digipin"] or "").strip():
            parts.append(f"DIGIPIN: {str(r['digipin']).strip()}")
        fmt = ", ".join(parts) if parts else "Address not specified"
        conn.execute(
            "UPDATE complaints SET formatted_address = ? WHERE id = ?",
            (fmt, r["id"]),
        )


def _migrate_to_5_tier_roles(conn: sqlite3.Connection) -> None:
    """
    Non-destructive 5-tier role migration:
      - If a pre-existing DB has zero 'state_head' rows and an active global 'super_admin'
        (district_id IS NULL) without a prior MIGRATE_ROLE_5_TIER marker, promote the
        earliest global 'super_admin' to 'state_head' and audit-log it as actor='system'.
      - Flag any active staff lacking district/mandal scope with needs_jurisdiction = 1.
      - Sync existing states/districts/mandals into `jurisdiction_units` idempotently.
    """
    already_done = conn.execute(
        "SELECT 1 FROM audit_logs WHERE action = 'MIGRATE_ROLE_5_TIER' LIMIT 1"
    ).fetchone()
    if already_done is None:
        has_state_head = conn.execute(
            "SELECT 1 FROM users WHERE role = 'state_head' LIMIT 1"
        ).fetchone()
        if has_state_head is None:
            legacy_sa = conn.execute(
                """
                SELECT id, username FROM users
                WHERE role = 'super_admin' AND district_id IS NULL AND is_active = 1
                ORDER BY id ASC LIMIT 1
                """
            ).fetchone()
            if legacy_sa is not None:
                conn.execute(
                    "UPDATE users SET role = 'state_head', needs_jurisdiction = 0 WHERE id = ?",
                    (legacy_sa["id"],),
                )
                conn.execute(
                    """
                    INSERT INTO audit_logs
                        (actor_id, actor, action, target_type, target_id, old_value, new_value, reason)
                    VALUES (NULL, 'system', 'MIGRATE_ROLE_5_TIER', 'user', ?, 'super_admin', 'state_head',
                            'Promoted legacy global super_admin to state_head under 5-tier hierarchy')
                    """,
                    (str(legacy_sa["id"]),),
                )
                # Flag legacy staff without required scope (without deleting any data)
                conn.execute(
                    """
                    UPDATE users SET needs_jurisdiction = 1
                    WHERE is_active = 1
                      AND (
                        (role = 'super_admin' AND district_id IS NULL)
                        OR (role = 'admin' AND mandal_id IS NULL)
                        OR (role = 'employee' AND (district_id IS NULL OR mandal_id IS NULL))
                      )
                    """
                )
        conn.execute(
            """
            INSERT INTO audit_logs
                (actor_id, actor, action, target_type, target_id, old_value, new_value, reason)
            VALUES (NULL, 'system', 'MIGRATE_ROLE_5_TIER', 'schema', '5tier', '4tier', '5tier',
                    '5-tier role schema checked/initialized')
            """
        )

    # Idempotent sync of existing state/district/mandal hierarchy into jurisdiction_units
    conn.execute(
        """
        INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, is_active)
        SELECT 'state', s.name, NULL, s.id, COALESCE(s.is_active, 1)
        FROM states s
        WHERE NOT EXISTS (
            SELECT 1 FROM jurisdiction_units ju WHERE ju.unit_type = 'state' AND ju.state_id = s.id
        )
        """
    )
    conn.execute(
        """
        INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, district_id, is_active)
        SELECT 'district', d.name,
               (SELECT ju.id FROM jurisdiction_units ju WHERE ju.unit_type = 'state' AND ju.state_id = d.state_id LIMIT 1),
               d.state_id, d.id, COALESCE(d.is_active, 1)
        FROM districts d
        WHERE NOT EXISTS (
            SELECT 1 FROM jurisdiction_units ju WHERE ju.unit_type = 'district' AND ju.district_id = d.id
        )
        """
    )
    conn.execute(
        """
        INSERT INTO jurisdiction_units (unit_type, name, parent_id, state_id, district_id, mandal_id, is_active)
        SELECT 'mandal', m.name,
               (SELECT ju.id FROM jurisdiction_units ju WHERE ju.unit_type = 'district' AND ju.district_id = m.district_id LIMIT 1),
               d.state_id, m.district_id, m.id, COALESCE(m.is_active, 1)
        FROM mandals m
        LEFT JOIN districts d ON d.id = m.district_id
        WHERE NOT EXISTS (
            SELECT 1 FROM jurisdiction_units ju WHERE ju.unit_type = 'mandal' AND ju.mandal_id = m.id
        )
        """
    )

