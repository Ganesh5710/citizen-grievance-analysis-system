"""Database initialization, idempotent schema creation, and account seeding."""

from contextlib import closing
import sqlite3

from core.config import get_env_str, get_secret_or_env
from core.logging_setup import get_logger
from core.security import generate_temp_password, hash_password
from core.utils import format_utc, utc_now, utc_now_str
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
    """Return True if any bootstrapped account still has must_change_password = 1."""
    usernames = [str(spec["username"]) for spec in BOOTSTRAP_USER_SPECS]
    placeholders = ",".join("?" for _ in usernames)
    with closing(get_connection()) as conn:
        count = conn.execute(
            f"SELECT COUNT(*) FROM users WHERE lower(username) IN ({placeholders}) AND must_change_password = 1",
            tuple(u.lower() for u in usernames),
        ).fetchone()[0]
    return count > 0


BOOTSTRAP_USER_SPECS: tuple[dict[str, str | None], ...] = (
    {
        "username": "superadmin",
        "full_name": "District Super Admin",
        "email": "superadmin@example.com",
        "role": "super_admin",
        "department": None,
    },
    {
        "username": "admin",
        "full_name": "Mandal Admin",
        "email": "admin@example.com",
        "role": "admin",
        "department": "Water",
    },
    {
        "username": "officer",
        "full_name": "Department Officer",
        "email": "officer@example.com",
        "role": "employee",
        "department": "Water",
    },
    {
        "username": "citizen",
        "full_name": "Citizen User",
        "email": "citizen@example.com",
        "role": "user",
        "department": None,
    },
)


_BOOTSTRAP_RAN: bool = False


def reset_all_login_locks() -> int:
    """Clear login_attempts, OTP/password-reset tables, and user lockout counters."""
    with closing(get_connection()) as conn, conn:
        attempts_row = conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()
        users_row = conn.execute(
            "SELECT COUNT(*) FROM users WHERE failed_login_attempts != 0 OR locked_until IS NOT NULL"
        ).fetchone()
        cleared = int(attempts_row[0]) + int(users_row[0])
        conn.execute("DELETE FROM login_attempts")
        conn.execute("DELETE FROM email_otps")
        conn.execute("DELETE FROM password_reset_codes")
        conn.execute("DELETE FROM password_reset_rate_limits WHERE identifier != '__cgs_hmac_secret__'")
        conn.execute(
            "UPDATE users SET failed_login_attempts = 0, locked_until = NULL "
            "WHERE failed_login_attempts != 0 OR locked_until IS NOT NULL"
        )
    return cleared


def _resolve_git_commit_id() -> str:
    """Return short HEAD commit hash safely without crashing when .git metadata is unavailable."""
    from pathlib import Path

    git_dir = Path(__file__).resolve().parent.parent.parent / ".git"
    head_file = git_dir / "HEAD"
    try:
        head_txt = head_file.read_text(encoding="utf-8").strip()
        if head_txt.startswith("ref:"):
            ref_path = git_dir / head_txt.split(" ", 1)[1].strip()
            if ref_path.exists():
                return ref_path.read_text(encoding="utf-8").strip()[:7]
            packed = git_dir / "packed-refs"
            ref_name = head_txt.split(" ", 1)[1].strip()
            if packed.exists():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if line.endswith(f" {ref_name}") and not line.startswith("#"):
                        return line.split(" ", 1)[0][:7]
        elif head_txt:
            return head_txt[:7]
    except Exception:
        pass
    return "unknown"


def get_bootstrap_diag_snapshot() -> dict:
    """Return non-sensitive login/bootstrap diagnostics for DEBUG_LOGIN troubleshooting."""
    seed_set = bool(get_secret_or_env("SEED_PASSWORD", "").strip())
    reset_flag = get_secret_or_env("RESET_LOGIN_LOCKS", "").strip().lower() == "true"
    smtp_mode = get_secret_or_env("SMTP_MODE", "console").strip().lower() or "console"
    now_str = format_utc(utc_now())

    total_users = 0
    active_lock_rows = 0
    seeded_rows: list[dict[str, object]] = []
    with closing(get_connection()) as conn:
        total_users = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        active_lock_rows = int(
            conn.execute(
                "SELECT COUNT(*) FROM login_attempts WHERE locked_until IS NOT NULL AND locked_until > ?",
                (now_str,),
            ).fetchone()[0]
        )
        for spec in BOOTSTRAP_USER_SPECS:
            email = str(spec["email"]).lower()
            uname = str(spec["username"]).lower()
            row = conn.execute(
                "SELECT email, username, role, is_active, locked_until FROM users "
                "WHERE lower(email) = ? OR lower(username) = ? LIMIT 1",
                (email, uname),
            ).fetchone()
            if row is not None:
                seeded_rows.append(
                    {
                        "email": row["email"] or email,
                        "role": row["role"],
                        "is_active": int(row["is_active"]),
                        "locked_until": row["locked_until"] or "",
                    }
                )
            else:
                seeded_rows.append({"email": email, "role": "missing", "is_active": 0, "locked_until": ""})

    return {
        "bootstrap_ran": _BOOTSTRAP_RAN,
        "seed_password_detected": seed_set,
        "reset_login_locks_detected": reset_flag,
        "database_type": get_database_backend(),
        "user_count": total_users,
        "seeded_accounts": seeded_rows,
        "active_lock_rows": active_lock_rows,
        "smtp_mode": smtp_mode,
        "commit_id": _resolve_git_commit_id(),
    }


def _bootstrap_locations_safe() -> None:
    """Load default India Post and LGD locations idempotently without failing startup."""
    try:
        from core.locations import (
            DEFAULT_LGD_CSV,
            DEFAULT_LOCATION_CSV,
            get_location_stats,
            load_all_default_locations,
            load_lgd_villages_csv,
        )

        stats = get_location_stats()
        if stats.get("states", 0) == 0 and DEFAULT_LOCATION_CSV.exists():
            load_all_default_locations()
        elif stats.get("towns_villages", 0) == 0 and DEFAULT_LGD_CSV.exists():
            load_lgd_villages_csv(DEFAULT_LGD_CSV)
    except Exception as exc:
        _logger.warning("Non-fatal location bootstrap skipped: %s", exc)


def bootstrap_app(
    password: str | None = None,
    *,
    reset_existing: bool = False,
    reset_locks: bool | None = None,
) -> dict[str, str]:
    """
    Idempotent application startup bootstrap:
      1. Ensure schema tables & migrations exist (init_db).
      2. Ensure default locations exist for staff jurisdictions.
      3. Reconcile the 4 seeded accounts (email lowercase, username, role, is_active=1, email_verified=1).
      4. Create missing seeded accounts when SEED_PASSWORD is present (never silently generating
         a random password when SEED_PASSWORD is missing).
      5. When RESET_LOGIN_LOCKS == "true" (or reset_existing=True), overwrite seeded passwords from
         SEED_PASSWORD, clear login_attempts and OTP/reset tables, and log one line without secrets.
         Otherwise never overwrite existing passwords.
    Returns {email: password} for newly created or explicitly overwritten accounts.
    """
    global _BOOTSTRAP_RAN
    init_db()
    _bootstrap_locations_safe()

    locks_flag = (
        reset_locks
        if reset_locks is not None
        else (get_secret_or_env("RESET_LOGIN_LOCKS", "").strip().lower() == "true")
    )
    if locks_flag:
        cleared = reset_all_login_locks()
        _logger.warning(
            "RESET_LOGIN_LOCKS=true applied at startup: cleared locks and OTP/reset tables (%d lock record(s)).",
            cleared,
        )

    raw_pw = (password if password is not None else get_secret_or_env("SEED_PASSWORD", "")).strip()
    if raw_pw and len(raw_pw) < 8:
        raise ValueError("SEED_PASSWORD must be at least 8 characters long.")

    now_str = utc_now_str()
    seeded_creds: dict[str, str] = {}
    overwrite_passwords = bool(locks_flag or reset_existing)

    from core.locations import ensure_jurisdiction_unit_in_conn

    with closing(get_connection()) as conn, conn:
        dept_rows = conn.execute("SELECT id, name FROM departments WHERE is_active = 1").fetchall()
        dept_map = {r["name"]: int(r["id"]) for r in dept_rows}
        default_dept_id = next(iter(dept_map.values()), None)

        dist_row = conn.execute("SELECT id, state_id FROM districts ORDER BY id LIMIT 1").fetchone()
        dist_id = int(dist_row["id"]) if dist_row else None
        state_id = int(dist_row["state_id"]) if dist_row and dist_row["state_id"] else None
        mnd_row = (
            conn.execute(
                "SELECT id FROM mandals WHERE district_id = ? ORDER BY id LIMIT 1",
                (dist_id,),
            ).fetchone()
            if dist_id is not None
            else None
        )
        mnd_id = int(mnd_row["id"]) if mnd_row else None

        for spec in BOOTSTRAP_USER_SPECS:
            uname = str(spec["username"]).lower()
            full_name = str(spec["full_name"])
            email = str(spec["email"]).lower()
            role = str(spec["role"])
            dept_name = spec["department"]
            dept_id = dept_map.get(dept_name, default_dept_id) if dept_name else None

            u_dist = dist_id if role in ("super_admin", "admin", "employee") else None
            u_mnd = mnd_id if role in ("admin", "employee") else None

            existing = conn.execute(
                "SELECT id, username, email, password_hash, salt FROM users "
                "WHERE lower(email) = lower(?) OR lower(username) = lower(?)",
                (email, uname),
            ).fetchone()

            if existing is not None:
                uid = int(existing["id"])
                dup_uname = conn.execute(
                    "SELECT 1 FROM users WHERE lower(username) = lower(?) AND id != ?",
                    (uname, uid),
                ).fetchone()
                target_uname = uname if dup_uname is None else str(existing["username"])

                dup_mail = conn.execute(
                    "SELECT 1 FROM users WHERE lower(email) = lower(?) AND id != ?",
                    (email, uid),
                ).fetchone()
                target_email = email if dup_mail is None else str(existing["email"] or "").lower()

                if overwrite_passwords and raw_pw:
                    pw_hash, pw_salt = hash_password(raw_pw)
                    conn.execute(
                        """
                        UPDATE users
                        SET username = ?,
                            email = ?,
                            role = ?,
                            password_hash = ?,
                            salt = ?,
                            is_active = 1,
                            email_verified = 1,
                            must_change_password = 0,
                            failed_login_attempts = 0,
                            locked_until = NULL,
                            department_id = COALESCE(department_id, ?),
                            district_id = COALESCE(district_id, ?),
                            mandal_id = COALESCE(mandal_id, ?)
                        WHERE id = ?
                        """,
                        (target_uname, target_email, role, pw_hash, pw_salt, dept_id, u_dist, u_mnd, uid),
                    )
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                    conn.execute(
                        "DELETE FROM login_attempts WHERE lower(username) IN (?, ?)",
                        (email, str(existing["username"]).lower()),
                    )
                    seeded_creds[email] = raw_pw
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET username = ?,
                            email = ?,
                            role = ?,
                            is_active = 1,
                            email_verified = 1,
                            must_change_password = 0,
                            department_id = COALESCE(department_id, ?),
                            district_id = COALESCE(district_id, ?),
                            mandal_id = COALESCE(mandal_id, ?)
                        WHERE id = ?
                        """,
                        (target_uname, target_email, role, dept_id, u_dist, u_mnd, uid),
                    )
            else:
                if not raw_pw:
                    continue
                pw_hash, pw_salt = hash_password(raw_pw)
                cur = conn.execute(
                    """
                    INSERT INTO users
                        (username, full_name, password_hash, salt, role,
                         department_id, district_id, mandal_id,
                         is_active, must_change_password, preferred_language,
                         phone, email, email_verified, email_notifications, in_app_notifications,
                         failed_login_attempts, locked_until, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 'en', '', ?, 1, 1, 1, 0, NULL, ?)
                    """,
                    (uname, full_name, pw_hash, pw_salt, role, dept_id, u_dist, u_mnd, email, now_str),
                )
                uid = int(cur.lastrowid)
                seeded_creds[email] = raw_pw

            if role == "admin" and u_dist is not None:
                has_aj = conn.execute(
                    "SELECT 1 FROM admin_jurisdictions WHERE user_id = ? AND district_id = ? "
                    "AND (department_id = ? OR (department_id IS NULL AND ? IS NULL))",
                    (uid, u_dist, dept_id, dept_id),
                ).fetchone()
                if has_aj is None:
                    conn.execute(
                        "INSERT INTO admin_jurisdictions (user_id, district_id, department_id, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (uid, u_dist, dept_id, now_str),
                    )

            if role in ("super_admin", "admin", "employee") and u_dist is not None:
                unit_type = "district" if role == "super_admin" else "mandal"
                if unit_type == "district" or u_mnd is not None:
                    unit_id = ensure_jurisdiction_unit_in_conn(
                        conn,
                        unit_type,
                        state_id=state_id,
                        district_id=u_dist,
                        mandal_id=u_mnd,
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO user_jurisdictions
                            (user_id, jurisdiction_unit_id, is_primary, created_at)
                        VALUES (?, ?, 1, ?)
                        """,
                        (uid, unit_id, now_str),
                    )

    _BOOTSTRAP_RAN = True
    if not raw_pw:
        _logger.warning("SEED_PASSWORD is not set in Secrets/env; missing seeded accounts were not created.")
    elif seeded_creds:
        _logger.info("Bootstrap ensured %d seeded account(s) without printing secrets.", len(seeded_creds))

    return seeded_creds


# ---------------------------------------------------------------------------
# Auto-init schema on import
# ---------------------------------------------------------------------------
init_db()
