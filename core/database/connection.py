"""
Database bootstrap: SQLite WAL + busy_timeout connection factory, schema init,
migrations, Hyderabad wards seeding, SLA seeding, and hardened one-time account seeding.
"""

import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from core.config import get_env_int, get_secret_or_env
from core.logging_setup import get_logger
from core.utils import utc_now_str  # noqa: F401

try:
    from sqlalchemy.exc import IntegrityError as _SAIntegrityError
except ImportError:  # pragma: no cover - sqlite-only environment
    _SAIntegrityError = None

INTEGRITY_ERRORS: tuple[type[BaseException], ...] = (
    (sqlite3.IntegrityError, _SAIntegrityError) if _SAIntegrityError is not None else (sqlite3.IntegrityError,)
)


class DatabaseUnavailableError(RuntimeError):
    """Raised when the configured database backend cannot be reached."""


_logger = get_logger("database")
_CGS_SCHEMA_REV = "2026-11-29-p8"
_PG_ENGINES: dict[str, Any] = {}
_SERIAL_ID_TABLES: frozenset[str] = frozenset({
    "departments", "wards", "countries", "states", "districts", "mandals",
    "towns_villages", "areas", "pincodes", "location_load_logs",
    "sla_policies", "users", "admin_jurisdictions", "complaints",
    "complaint_supports", "complaint_updates", "complaint_notes",
    "complaint_images", "complaint_feedback", "complaint_appeals",
    "notifications", "audit_logs", "email_otps", "sessions",
    "email_send_logs", "incident_groups", "jurisdiction_units",
    "user_jurisdictions", "village_coverage", "review_queue",
    "ml_models", "priority_rule_audit", "priority_feedback_log",
    "duration_extraction_logs", "moderation_audit_log",
    "password_reset_codes", "invite_tokens",
})

# ---------------------------------------------------------------------------
# Path & DATABASE_URL abstraction
# ---------------------------------------------------------------------------
DEFAULT_DB_PATH: Path = Path(__file__).resolve().parent.parent.parent / "complaints.db"


def _ensure_writable_db_path(candidate: Path) -> Path:
    """Ensure SQLite database directory is writable, falling back to temp storage on read-only mounts."""
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if os.access(candidate.parent, os.W_OK):
            return candidate
    except OSError:
        pass
    fallback = Path(tempfile.gettempdir()) / "cgs_runtime" / candidate.name
    fallback.parent.mkdir(parents=True, exist_ok=True)
    return fallback


def get_database_url() -> str:
    """Return configured DATABASE_URL dynamically via st.secrets/env, defaulting to writable SQLite path."""
    override_path = get_secret_or_env("CGS_DB_PATH", "").strip()
    if override_path:
        return f"sqlite:///{override_path}"
    env_url = get_secret_or_env("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    return f"sqlite:///{_ensure_writable_db_path(DEFAULT_DB_PATH)}"


def get_database_backend(url: str | None = None) -> str:
    """Return 'postgres' for postgresql:// / postgres:// URLs, else 'sqlite'."""
    u = (url if url is not None else get_database_url()).strip().lower()
    if u.startswith(("postgresql://", "postgres://", "postgresql+")):
        return "postgres"
    return "sqlite"


def get_db_path() -> Path:
    """Resolve SQLite DB path dynamically (st.secrets/env CGS_DB_PATH, sqlite:/// URL, or writable default)."""
    override = get_secret_or_env("CGS_DB_PATH", "").strip()
    if override:
        return _ensure_writable_db_path(Path(override))
    env_url = get_secret_or_env("DATABASE_URL", "").strip()
    if env_url.lower().startswith("sqlite:///"):
        return _ensure_writable_db_path(Path(env_url[len("sqlite:///"):]))
    return _ensure_writable_db_path(DEFAULT_DB_PATH)


def translate_sql_placeholders(sql: str, params: tuple | list = ()) -> tuple[str, dict[str, Any]]:
    """Convert sqlite '?' positional placeholders to SQLAlchemy ':p0, :p1, ...' named parameters."""
    idx = 0
    param_map: dict[str, Any] = {}
    out: list[str] = []
    in_single = False
    for ch in sql:
        if ch == "'":
            in_single = not in_single
            out.append(ch)
        elif ch == "?" and not in_single:
            key = f"p{idx}"
            out.append(f":{key}")
            param_map[key] = params[idx] if idx < len(params) else None
            idx += 1
        else:
            out.append(ch)
    return "".join(out), param_map


def translate_sqlite_ddl_for_postgres(ddl: str) -> str:
    """Convert core SQLite DDL constructs into PostgreSQL-compatible DDL."""
    out = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "SERIAL PRIMARY KEY",
        ddl,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\(\s*datetime\s*\(\s*'now'\s*\)\s*\)", "CURRENT_TIMESTAMP", out, flags=re.IGNORECASE)
    out = re.sub(r"\bdatetime\s*\(\s*'now'\s*\)", "CURRENT_TIMESTAMP", out, flags=re.IGNORECASE)
    out = re.sub(r"\bREAL\b", "DOUBLE PRECISION", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBLOB\b", "BYTEA", out, flags=re.IGNORECASE)
    return out


def __getattr__(name: str) -> Any:
    if name == "DB_PATH":
        return get_db_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# ---------------------------------------------------------------------------
# Connection factory
# ---------------------------------------------------------------------------


class _DualRow(dict):
    """Row mapping supporting both string key lookup (`row['col']`) and tuple index (`row[0]`), like sqlite3.Row."""

    def __init__(self, mapping):
        super().__init__(mapping)
        self._seq = tuple(mapping.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._seq[key]
        return super().__getitem__(key)


_LOCAL_PG_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1", "postgres", "db"})


def _normalize_pg_url(url: str) -> str:
    """Normalize Postgres URLs for SQLAlchemy psycopg v3 and enforce sslmode=require on remote hosts (Neon/Supabase)."""
    u = url.strip()
    if u.startswith("postgres://"):
        u = "postgresql+psycopg://" + u[len("postgres://"):]
    elif u.startswith("postgresql://"):
        u = "postgresql+psycopg://" + u[len("postgresql://"):]
    try:
        parsed = urlsplit(u)
    except Exception:
        return u
    host = (parsed.hostname or "").strip().lower()
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    has_ssl = any(k.lower() == "sslmode" for k, _ in query_pairs)
    env_ssl = get_secret_or_env("PGSSLMODE", "").strip()
    if not has_ssl:
        if env_ssl:
            query_pairs.append(("sslmode", env_ssl))
        elif host not in _LOCAL_PG_HOSTS:
            query_pairs.append(("sslmode", "require"))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query_pairs), parsed.fragment))


def _get_pg_connect_args(norm_url: str) -> dict[str, Any]:
    """Build driver connect_args compatible with Neon & Supabase transaction/session poolers."""
    args: dict[str, Any] = {}
    try:
        parsed = urlsplit(norm_url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        if port == 6543 or "pooler.supabase" in host:
            # Supabase transaction-mode Supavisor/pgBouncer does not support prepared statements
            args["prepare_threshold"] = None
    except Exception:
        pass
    return args


def _get_postgres_engine(url: str):
    """Return a cached pooled SQLAlchemy Engine for a PostgreSQL URL (Neon/Supabase ready)."""
    norm_url = _normalize_pg_url(url)
    engine = _PG_ENGINES.get(norm_url)
    if engine is not None:
        return engine
    try:
        from sqlalchemy import create_engine  # noqa: WPS433
    except ImportError as exc:
        raise DatabaseUnavailableError(
            "SQLAlchemy + psycopg driver required for PostgreSQL DATABASE_URL."
        ) from exc
    connect_args = _get_pg_connect_args(norm_url)
    engine_kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_size": get_env_int("DB_POOL_SIZE", 5),
        "max_overflow": get_env_int("DB_MAX_OVERFLOW", 10),
        "future": True,
    }
    if connect_args:
        engine_kwargs["connect_args"] = connect_args
    engine = create_engine(norm_url, **engine_kwargs)
    _PG_ENGINES[norm_url] = engine
    return engine


def translate_dml_for_postgres(sql: str) -> str:
    """Translate SQLite DML (`INSERT OR IGNORE INTO ...`) to PostgreSQL (`ON CONFLICT DO NOTHING`)."""
    stripped = sql.lstrip()
    if re.match(r"^INSERT\s+OR\s+IGNORE\s+INTO\b", stripped, flags=re.IGNORECASE):
        body = re.sub(
            r"^INSERT\s+OR\s+IGNORE\s+INTO\b",
            "INSERT INTO",
            stripped,
            count=1,
            flags=re.IGNORECASE,
        ).rstrip().rstrip(";")
        if "ON CONFLICT" not in body.upper():
            body = f"{body} ON CONFLICT DO NOTHING"
        return body
    return sql


class _PgResultProxy:
    """sqlite3-compatible cursor wrapper for PostgreSQL SQLAlchemy results."""

    def __init__(
        self,
        result,
        *,
        rows_override: list[_DualRow] | None = None,
        lastrowid: int | None = None,
        rowcount_override: int | None = None,
    ):
        self._idx = 0
        self.lastrowid = lastrowid
        if rowcount_override is not None:
            self.rowcount = int(rowcount_override)
        elif result is not None and getattr(result, "rowcount", None) is not None:
            self.rowcount = int(result.rowcount)
        else:
            self.rowcount = -1

        if rows_override is not None:
            self._rows = list(rows_override)
        elif result is not None and getattr(result, "returns_rows", False):
            self._rows = [_DualRow(r) for r in result.mappings().all()]
        else:
            self._rows = []

    def fetchone(self):
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self):
        rows = list(self._rows[self._idx:])
        self._idx = len(self._rows)
        return rows


class PostgresConnectionAdapter:
    """
    Unified DB connection adapter wrapping pooled SQLAlchemy Core when DATABASE_URL
    points to PostgreSQL. Translates '?' placeholders, SQLite DDL/PRAGMA, and `INSERT OR IGNORE`.
    """

    def __init__(self, url: str):
        try:
            from sqlalchemy import text  # noqa: WPS433
        except ImportError as exc:
            raise DatabaseUnavailableError(
                "SQLAlchemy + psycopg driver required for PostgreSQL DATABASE_URL."
            ) from exc
        self._text = text
        try:
            self._engine = _get_postgres_engine(url)
            self._conn = self._engine.connect()
        except DatabaseUnavailableError:
            raise
        except Exception as exc:
            raise DatabaseUnavailableError(
                f"Database is temporarily unavailable ({type(exc).__name__}). Please verify PostgreSQL connectivity and retry."
            ) from exc

    def execute(self, sql: str, params: tuple | list = ()):
        clean_sql = (sql or "").strip()
        upper_sql = clean_sql.upper()

        if upper_sql.startswith("PRAGMA"):
            m_ti = re.match(r"^PRAGMA\s+table_info\(([^)]+)\)", clean_sql, flags=re.IGNORECASE)
            if m_ti:
                tbl = m_ti.group(1).strip().strip("'\"")
                res = self._conn.execute(
                    self._text(
                        "SELECT column_name AS name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :tbl ORDER BY ordinal_position"
                    ),
                    {"tbl": tbl.lower()},
                )
                return _PgResultProxy(res)
            return _PgResultProxy(None, rows_override=[])

        if "SQLITE_MASTER" in upper_sql:
            if "COUNT(" in upper_sql:
                res = self._conn.execute(
                    self._text(
                        "SELECT COUNT(*) AS cnt FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                    )
                )
                return _PgResultProxy(res)

            if "SELECT SQL" in upper_sql:
                tbl_name = params[0] if params else ""
                if not tbl_name:
                    m_nm = re.search(r"name\s*=\s*'([^']+)'", clean_sql, flags=re.IGNORECASE)
                    tbl_name = m_nm.group(1) if m_nm else ""
                tbl_lower = str(tbl_name).lower()
                col_res = self._conn.execute(
                    self._text(
                        "SELECT column_name, data_type, is_nullable "
                        "FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :tbl "
                        "ORDER BY ordinal_position"
                    ),
                    {"tbl": tbl_lower},
                ).mappings().all()
                if not col_res:
                    return _PgResultProxy(None, rows_override=[], rowcount_override=0)
                chk_res = self._conn.execute(
                    self._text(
                        "SELECT pg_get_constraintdef(c.oid) AS def "
                        "FROM pg_catalog.pg_constraint c "
                        "JOIN pg_catalog.pg_class t ON t.oid = c.conrelid "
                        "JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace "
                        "WHERE n.nspname = 'public' AND t.relname = :tbl AND c.contype = 'c'"
                    ),
                    {"tbl": tbl_lower},
                ).mappings().all()
                parts = []
                for cr in col_res:
                    nn = " NOT NULL" if str(cr["is_nullable"]).upper() == "NO" else ""
                    parts.append(f"{cr['column_name']} {cr['data_type'].upper()}{nn}")
                for ch in chk_res:
                    parts.append(str(ch["def"]))
                synth_ddl = f"CREATE TABLE {tbl_lower} ({', '.join(parts)})"
                return _PgResultProxy(None, rows_override=[_DualRow({"sql": synth_ddl})], rowcount_override=1)

            if "SELECT NAME" in upper_sql and "NAME =" not in upper_sql and "NAME=" not in upper_sql:
                res = self._conn.execute(
                    self._text(
                        "SELECT table_name AS name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
                        "ORDER BY table_name"
                    )
                )
                return _PgResultProxy(res)

            tbl_name = params[0] if params else ""
            if not tbl_name:
                m_nm = re.search(r"name\s*=\s*'([^']+)'", clean_sql, flags=re.IGNORECASE)
                tbl_name = m_nm.group(1) if m_nm else ""
            res = self._conn.execute(
                self._text(
                    "SELECT 1 AS exists_flag FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = :tbl"
                ),
                {"tbl": str(tbl_name).lower()},
            )
            return _PgResultProxy(res)

        if upper_sql.startswith(("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX", "ALTER TABLE")):
            ddl = translate_sqlite_ddl_for_postgres(clean_sql)
            return _PgResultProxy(self._conn.execute(self._text(ddl)))

        translated = translate_dml_for_postgres(clean_sql)
        pg_sql, bound = translate_sql_placeholders(translated, params)
        pg_upper = pg_sql.strip().upper()
        m_ins = re.match(r"^INSERT\s+INTO\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", pg_sql.strip(), flags=re.IGNORECASE)
        if (
            m_ins
            and m_ins.group(1).lower() in _SERIAL_ID_TABLES
            and "RETURNING" not in pg_upper
            and "ON CONFLICT" not in pg_upper
        ):
            pg_with_ret = pg_sql.rstrip().rstrip(";") + " RETURNING id"
            res = self._conn.execute(self._text(pg_with_ret), bound)
            raw_rc = getattr(res, "rowcount", None)
            first = res.mappings().first()
            last_id = int(first["id"]) if first and "id" in first and first["id"] is not None else None
            return _PgResultProxy(res, rows_override=[], lastrowid=last_id, rowcount_override=raw_rc)

        return _PgResultProxy(self._conn.execute(self._text(pg_sql), bound))

    def executescript(self, sql_script: str) -> None:
        ddl = translate_sqlite_ddl_for_postgres(sql_script or "")
        for stmt in ddl.split(";"):
            s = stmt.strip()
            if s:
                self._conn.execute(self._text(s))

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        # Return connection to pooled engine without disposing pool
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


def get_connection() -> sqlite3.Connection | PostgresConnectionAdapter:
    """
    Return a database connection according to DATABASE_URL (SQLite default or PostgreSQL).
    SQLite enables WAL mode, busy_timeout, Row factory, and FK enforcement.
    """
    url = get_database_url()
    if get_database_backend(url) == "postgres":
        return PostgresConnectionAdapter(url)

    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

