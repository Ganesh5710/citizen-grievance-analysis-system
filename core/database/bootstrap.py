"""Database initialization, idempotent schema creation, and account seeding."""

from contextlib import closing
import sqlite3

from core.config import get_env_str
from core.logging_setup import get_logger
from core.security import generate_temp_password, hash_password
from .connection import get_connection, get_database_backend, get_db_path
from .migrations import (
    _backfill_structured_locations_in_conn,
    _migrate_complaint_updates,
    _migrate_complaints,
    _migrate_to_5_tier_roles,
    _migrate_users,
    _seed_departments_in_conn,
    _seed_sla_policies_in_conn,
    _seed_wards_in_conn,
    _table_columns,
)
from .schema import _DEMO_ACCOUNT_SPECS, _SCHEMA_SQL

_logger = get_logger("database.bootstrap")

def init_db() -> None:
    """Create all tables and run schema migrations idempotently."""
    is_pg = get_database_backend() == "postgres"
    if is_pg:
        conn = get_connection()
    else:
        db_path = get_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = OFF")
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS departments (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT UNIQUE NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    is_active   INTEGER NOT NULL DEFAULT 1,
                    created_at  TEXT DEFAULT (datetime('now'))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS wards (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    name    TEXT UNIQUE NOT NULL,
                    lat     REAL NOT NULL,
                    lon     REAL NOT NULL,
                    polygon TEXT DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sla_policies (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    department_id INTEGER NOT NULL REFERENCES departments(id),
                    priority      TEXT NOT NULL CHECK(priority IN ('High','Medium','Low')),
                    target_hours  INTEGER NOT NULL CHECK(target_hours > 0),
                    updated_at    TEXT DEFAULT (datetime('now')),
                    UNIQUE(department_id, priority)
                )
            """)
            _seed_departments_in_conn(conn)
            _seed_wards_in_conn(conn)
            _seed_sla_policies_in_conn(conn)
            _migrate_users(conn)
            _migrate_complaints(conn)
            _migrate_complaint_updates(conn)
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)"
            )
            st_cols = _table_columns(conn, "states")
            if st_cols and "country_id" not in st_cols:
                conn.execute("ALTER TABLE states ADD COLUMN country_id INTEGER REFERENCES countries(id)")
            conn.execute("UPDATE states SET country_id = 1 WHERE country_id IS NULL")

            d_cols = _table_columns(conn, "districts")
            if d_cols and "allow_self_claim" not in d_cols:
                conn.execute(
                    "ALTER TABLE districts ADD COLUMN allow_self_claim INTEGER NOT NULL DEFAULT 0"
                )
            for col_name, col_def in (("latitude", "REAL"), ("longitude", "REAL")):
                if d_cols and col_name not in d_cols:
                    conn.execute(f"ALTER TABLE districts ADD COLUMN {col_name} {col_def}")

            a_cols = _table_columns(conn, "areas")
            if a_cols and "town_village_id" not in a_cols:
                conn.execute(
                    "ALTER TABLE areas ADD COLUMN town_village_id INTEGER REFERENCES towns_villages(id)"
                )

            ll_cols = _table_columns(conn, "location_load_logs")
            if ll_cols:
                for col_name, col_def in (
                    ("source_dataset", "TEXT DEFAULT ''"),
                    ("source_download_date", "TEXT DEFAULT ''"),
                    ("loaded_mandals", "INTEGER NOT NULL DEFAULT 0"),
                    ("loaded_towns_villages", "INTEGER NOT NULL DEFAULT 0"),
                    ("skipped_reasons_json", "TEXT DEFAULT '{}'"),
                ):
                    if col_name not in ll_cols:
                        conn.execute(f"ALTER TABLE location_load_logs ADD COLUMN {col_name} {col_def}")

            c_cols = _table_columns(conn, "complaints")
            for col_name, col_def in (
                ("country_id", "INTEGER REFERENCES countries(id)"),
                ("state_id", "INTEGER REFERENCES states(id)"),
                ("district_id", "INTEGER REFERENCES districts(id)"),
                ("mandal_id", "INTEGER REFERENCES mandals(id)"),
                ("town_village_id", "INTEGER REFERENCES towns_villages(id)"),
                ("area_id", "INTEGER REFERENCES areas(id)"),
                ("pincode", "TEXT DEFAULT ''"),
                ("house_no", "TEXT DEFAULT ''"),
                ("street", "TEXT DEFAULT ''"),
                ("landmark", "TEXT DEFAULT ''"),
                ("digipin", "TEXT DEFAULT ''"),
                ("digipin_lat", "REAL"),
                ("digipin_lon", "REAL"),
                ("digipin_flagged", "INTEGER NOT NULL DEFAULT 0"),
                ("formatted_address", "TEXT DEFAULT ''"),
                ("assigned_by", "INTEGER REFERENCES users(id)"),
                ("accepted_at", "TEXT"),
                ("assignment_instructions", "TEXT DEFAULT ''"),
                ("unassigned_escalated", "INTEGER NOT NULL DEFAULT 0"),
                ("unassigned_escalated_at", "TEXT"),
                ("ml_suggested_department", "TEXT"),
                ("ml_confidence", "REAL"),
                ("ml_top_terms", "TEXT DEFAULT '[]'"),
                ("duration_hours", "REAL"),
                ("duration_matched_text", "TEXT DEFAULT ''"),
                ("duration_confidence", "REAL"),
                ("is_recurring", "INTEGER NOT NULL DEFAULT 0"),
                ("priority_reason", "TEXT DEFAULT ''"),
                ("incident_group_id", "INTEGER REFERENCES incident_groups(id)"),
                ("is_spam", "INTEGER NOT NULL DEFAULT 0"),
                ("is_demo_spike", "INTEGER NOT NULL DEFAULT 0"),
                ("withdrawal_requested", "INTEGER NOT NULL DEFAULT 0"),
                ("withdrawal_request_reason", "TEXT DEFAULT ''"),
                ("withdrawal_requested_at", "TEXT"),
                ("sla_paused_at", "TEXT"),
                ("total_paused_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in c_cols:
                    conn.execute(f"ALTER TABLE complaints ADD COLUMN {col_name} {col_def}")
            img_cols = _table_columns(conn, "complaint_images")
            for col_name, col_def in (
                ("photo_stage", "TEXT NOT NULL DEFAULT 'initial'"),
                ("storage_backend", "TEXT NOT NULL DEFAULT 'local'"),
                ("storage_key", "TEXT DEFAULT ''"),
                ("image_bytes", "BLOB"),
            ):
                if img_cols and col_name not in img_cols:
                    conn.execute(f"ALTER TABLE complaint_images ADD COLUMN {col_name} {col_def}")
            n_cols = _table_columns(conn, "notifications")
            if n_cols:
                for col_name, col_def in (
                    ("type", "TEXT NOT NULL DEFAULT 'general'"),
                    ("body", "TEXT NOT NULL DEFAULT ''"),
                    ("channel", "TEXT NOT NULL DEFAULT 'in_app'"),
                    ("status", "TEXT NOT NULL DEFAULT 'sent'"),
                    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                    ("last_error", "TEXT DEFAULT ''"),
                ):
                    if col_name not in n_cols:
                        conn.execute(f"ALTER TABLE notifications ADD COLUMN {col_name} {col_def}")
            _seed_departments_in_conn(conn)
            _seed_wards_in_conn(conn)
            _seed_sla_policies_in_conn(conn)
            _backfill_structured_locations_in_conn(conn)
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_complaints_scope_created
                    ON complaints(is_deleted, district_id, department_id, status, created_at);
                CREATE INDEX IF NOT EXISTS idx_complaints_assigned_status
                    ON complaints(is_deleted, assigned_to, status);
                CREATE INDEX IF NOT EXISTS idx_complaints_user_created
                    ON complaints(user_id, is_deleted, created_at);
                CREATE INDEX IF NOT EXISTS idx_updates_complaint_id
                    ON complaint_updates(complaint_id, id);
                CREATE INDEX IF NOT EXISTS idx_notifs_user_chan_read
                    ON notifications(user_id, channel, is_read, id);
                CREATE INDEX IF NOT EXISTS idx_tv_dist_mandal
                    ON towns_villages(district_id, mandal_id, is_active);
                CREATE INDEX IF NOT EXISTS idx_complaints_digipin
                    ON complaints(digipin);
                CREATE INDEX IF NOT EXISTS idx_ju_type_dist
                    ON jurisdiction_units(unit_type, district_id, mandal_id, is_active);
                CREATE INDEX IF NOT EXISTS idx_uj_user
                    ON user_jurisdictions(user_id, jurisdiction_unit_id);
                CREATE INDEX IF NOT EXISTS idx_vc_mandal
                    ON village_coverage(mandal_id, district_id);
                CREATE INDEX IF NOT EXISTS idx_audit_logs_action_time
                    ON audit_logs(action, created_at);
                CREATE INDEX IF NOT EXISTS idx_email_otps_lookup
                    ON email_otps(email, purpose, created_at);
                CREATE INDEX IF NOT EXISTS idx_sessions_user
                    ON sessions(user_id, revoked_at, expires_at);
                CREATE INDEX IF NOT EXISTS idx_email_send_logs_date
                    ON email_send_logs(sent_date, status, is_essential);
                """
            )
            _migrate_to_5_tier_roles(conn)
        conn.execute("PRAGMA foreign_keys = ON")
    finally:
        conn.close()


def seed_demo_accounts() -> dict[str, str]:
    """
    Insert initial staff accounts ONLY when the users table is empty.
    Reads optional password overrides from environment variables; otherwise generates a
    random password per account and prints it once. Always forces password change on first login.
    Returns {username: generated_password} for freshly seeded accounts (empty dict if skipped).
    """
    with closing(get_connection()) as conn, conn:
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count > 0:
            return {}

        dept_rows = conn.execute("SELECT id, name FROM departments").fetchall()
        dept_map = {r["name"]: r["id"] for r in dept_rows}
        fallback_env = get_env_str("CGS_SEED_PASSWORD", "")

        seeded_creds: dict[str, str] = {}
        for username, full_name, role, dept_name, env_key in _DEMO_ACCOUNT_SPECS:
            raw_pw = get_env_str(env_key, "") or fallback_env
            generated = False
            if not raw_pw:
                raw_pw = generate_temp_password(14)
                generated = True

            pw_hash, salt = hash_password(raw_pw)
            dept_id = dept_map.get(dept_name) if dept_name else None
            conn.execute(
                """
                INSERT INTO users
                    (username, full_name, password_hash, salt, role, department_id,
                     is_active, must_change_password)
                VALUES (?, ?, ?, ?, ?, ?, 1, 1)
                """,
                (username, full_name, pw_hash, salt, role, dept_id),
            )
            seeded_creds[username] = raw_pw
            if generated:
                _logger.info("Seeded initial account '%s' with generated one-time password.", username)

        if any(not get_env_str(spec[4], "") and not fallback_env for spec in _DEMO_ACCOUNT_SPECS):
            print("[FIRST-RUN SEED] Generated one-time passwords (password change forced on first login):")
            for uname, pw in seeded_creds.items():
                print(f"  {uname}: {pw}")

        return seeded_creds


def seed_departments() -> bool:
    """Ensure default departments and SLA policies exist when departments table is empty."""
    with closing(get_connection()) as conn, conn:
        count = conn.execute("SELECT COUNT(*) FROM departments").fetchone()[0]
        if count > 0:
            return False
        _seed_departments_in_conn(conn)
        _seed_sla_policies_in_conn(conn)
        return True


def has_pending_seed_password_reset() -> bool:
    """Return True if any seeded staff account still has must_change_password = 1."""
    usernames = [spec[0] for spec in _DEMO_ACCOUNT_SPECS]
    placeholders = ",".join("?" for _ in usernames)
    with closing(get_connection()) as conn:
        count = conn.execute(
            f"SELECT COUNT(*) FROM users WHERE username IN ({placeholders}) AND must_change_password = 1",
            tuple(usernames),
        ).fetchone()[0]
    return count > 0


# ---------------------------------------------------------------------------
# Auto-init schema on import (NO automatic seeded passwords in production;
# run `python scripts/seed_production.py` with SEED_ADMIN_EMAIL to bootstrap.)
# ---------------------------------------------------------------------------
init_db()
