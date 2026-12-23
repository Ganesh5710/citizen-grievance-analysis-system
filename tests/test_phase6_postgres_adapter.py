"""Phase 6 PostgreSQL adapter, Neon/Supabase URL & SSL, rowcount, serial table & migration tests."""

from __future__ import annotations

from contextlib import closing
import os
import tempfile
from types import SimpleNamespace
import unittest

import core.database as db_mod
import core.database.connection as conn_mod


class _FakeMappingsResult:
    def __init__(self, rows=None, returns_rows=False, rowcount=-1):
        self._rows = list(rows or [])
        self.returns_rows = returns_rows
        self.rowcount = rowcount

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class Phase6PostgresAdapterTests(unittest.TestCase):
    def test_serial_id_tables_contain_only_real_schema_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = os.environ.get("CGS_DB_PATH")
            os.environ["CGS_DB_PATH"] = os.path.join(tmp, "schema_check.db")
            try:
                db_mod.init_db()
                with closing(db_mod.get_connection()) as conn:
                    real_tables = {
                        r["name"]
                        for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        ).fetchall()
                    }
            finally:
                if old_db is None:
                    os.environ.pop("CGS_DB_PATH", None)
                else:
                    os.environ["CGS_DB_PATH"] = old_db

        for nonexistent in ("duration_logs", "priority_feedback", "spam_logs"):
            self.assertNotIn(nonexistent, conn_mod._SERIAL_ID_TABLES)
        missing = conn_mod._SERIAL_ID_TABLES - real_tables
        self.assertEqual(missing, set(), f"Nonexistent tables in _SERIAL_ID_TABLES: {missing}")

    def test_neon_and_supabase_url_normalization_ssl_and_pooler_args(self) -> None:
        neon = conn_mod._normalize_pg_url("postgres://u:p@ep-cool-pooler.us-east-2.aws.neon.tech/neondb")
        self.assertTrue(neon.startswith("postgresql+psycopg://"))
        self.assertIn("sslmode=require", neon)
        self.assertEqual(conn_mod._get_pg_connect_args(neon), {})

        supa = conn_mod._normalize_pg_url("postgresql://postgres.ref:pw@aws-0-ap-south-1.pooler.supabase.com:6543/postgres")
        self.assertTrue(supa.startswith("postgresql+psycopg://"))
        self.assertIn("sslmode=require", supa)
        self.assertEqual(conn_mod._get_pg_connect_args(supa), {"prepare_threshold": None})

        local = conn_mod._normalize_pg_url("postgresql://cgs:pw@localhost:5432/cgs_db")
        self.assertNotIn("sslmode=require", local)

    def test_pg_result_proxy_rowcount_and_sqlite_master_stub(self) -> None:
        res_upd = conn_mod._PgResultProxy(_FakeMappingsResult(rowcount=3))
        self.assertEqual(res_upd.rowcount, 3)
        res_zero = conn_mod._PgResultProxy(_FakeMappingsResult(rowcount=0))
        self.assertEqual(res_zero.rowcount, 0)
        res_none = conn_mod._PgResultProxy(None)
        self.assertEqual(res_none.rowcount, -1)

        # Fake adapter bypassing live socket to verify SQL translation & sqlite_master stub
        adapter = conn_mod.PostgresConnectionAdapter.__new__(conn_mod.PostgresConnectionAdapter)
        adapter._text = lambda s: s
        executed: list[tuple[str, dict]] = []

        def _fake_exec(sql_stmt, params=None):
            executed.append((str(sql_stmt), dict(params or {})))
            up = str(sql_stmt).upper()
            if "COUNT(*) AS CNT" in up:
                return _FakeMappingsResult([{"cnt": 40}], returns_rows=True, rowcount=1)
            if "INFORMATION_SCHEMA.COLUMNS" in up:
                return _FakeMappingsResult(
                    [
                        {"column_name": "id", "data_type": "integer", "is_nullable": "NO"},
                        {"column_name": "role", "data_type": "text", "is_nullable": "NO"},
                    ],
                    returns_rows=True,
                    rowcount=2,
                )
            if "PG_CATALOG.PG_CONSTRAINT" in up:
                return _FakeMappingsResult(
                    [{"def": "CHECK (role IN ('user', 'employee', 'admin'))"}],
                    returns_rows=True,
                    rowcount=1,
                )
            return _FakeMappingsResult([{"id": 99}], returns_rows=True, rowcount=1)

        adapter._conn = SimpleNamespace(execute=_fake_exec)

        cnt_row = adapter.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()
        self.assertEqual(cnt_row[0], 40)

        ddl_row = adapter.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name = ?", ("users",)).fetchone()
        self.assertIsNotNone(ddl_row)
        self.assertIn("role TEXT NOT NULL", ddl_row["sql"])
        self.assertNotIn("'state_head'", ddl_row["sql"])  # Missing check triggers migration instead of skipping!

        ins_res = adapter.execute(
            "INSERT INTO users (username, full_name, password_hash, salt, role) VALUES (?, ?, ?, ?, ?)",
            ("u1", "User 1", "h", "s", "user"),
        )
        self.assertEqual(ins_res.lastrowid, 99)
        self.assertEqual(ins_res.rowcount, 1)


if __name__ == "__main__":
    unittest.main()
