"""
tests/test_bootstrap_and_lockout.py
Pytest / unittest proof suite covering:
  1. Fresh DB bootstrapped twice via st.secrets["SEED_PASSWORD"], then login as all 4 seeded
     accounts by both email and short username.
  2. Missing SEED_PASSWORD does not silently generate random passwords and surfaces the clear
     red error message "SEED_PASSWORD is not set in Secrets" in the Streamlit UI.
  3. Existing DB with old password hashes preserves passwords when RESET_LOGIN_LOCKS != "true",
     and overwrites seeded passwords + clears lock/OTP/reset tables when RESET_LOGIN_LOCKS == "true".
  4. 5 wrong passwords lock for 15 minutes, timeout expiry unlocks automatically, valid login resets
     failed counter, unknown usernames cannot lock real users, and distinct error messages hold.
  5. Staff Email OTP shows on screen in console mode, accepts the right code, and DEBUG_LOGIN="true"
     renders the temporary diagnostics panel without leaking secrets, hashes, or OTPs.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import core.auth as auth_mod
import core.database as db_mod
from core.security import generate_temp_password


def _preserve_local_modules(fn):
    """Run fn while restoring pre-existing local package references in sys.modules after AppTest."""
    pkg_prefixes = ("core", "analytics", "geo", "ml", "nlp", "notifications", "ui")
    saved_modules = {
        k: v
        for k, v in sys.modules.items()
        if k in pkg_prefixes or k.startswith(tuple(f"{p}." for p in pkg_prefixes))
    }
    try:
        return fn()
    finally:
        for mod_name, mod_obj in saved_modules.items():
            sys.modules[mod_name] = mod_obj


class TestBootstrapAndLockout(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "DATABASE_URL",
                "SEED_PASSWORD",
                "RESET_LOGIN_LOCKS",
                "DEBUG_LOGIN",
                "SMTP_MODE",
                "CGS_LOCKOUT_MAX_ATTEMPTS",
                "CGS_LOCKOUT_MINUTES",
                "CGS_UNKNOWN_LOGIN_MAX_ATTEMPTS",
            )
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_boot_lock_")
        self._db_file = Path(self._tmp_dir) / "fresh_test.db"
        os.environ["CGS_DB_PATH"] = str(self._db_file)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("SEED_PASSWORD", None)
        os.environ.pop("RESET_LOGIN_LOCKS", None)
        os.environ.pop("DEBUG_LOGIN", None)
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_LOCKOUT_MAX_ATTEMPTS"] = "5"
        os.environ["CGS_LOCKOUT_MINUTES"] = "15"
        os.environ["CGS_UNKNOWN_LOGIN_MAX_ATTEMPTS"] = "8"

    def tearDown(self):
        for k, val in self._saved_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_fresh_db_double_bootstrap_and_login_by_email_and_username(self):
        secret_pw = generate_temp_password(14)
        fake_st = SimpleNamespace(secrets={"SEED_PASSWORD": secret_pw})

        with patch.dict(sys.modules, {"streamlit": fake_st}):
            first = db_mod.bootstrap_app()
            second = db_mod.bootstrap_app()

        self.assertEqual(
            set(first.keys()),
            {"superadmin@example.com", "admin@example.com", "officer@example.com", "citizen@example.com"},
        )
        self.assertEqual(second, {})

        expected_accounts = (
            ("superadmin@example.com", "superadmin", "super_admin"),
            ("admin@example.com", "admin", "admin"),
            ("officer@example.com", "officer", "employee"),
            ("citizen@example.com", "citizen", "user"),
        )
        with closing(db_mod.get_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(cnt, 4)

        for email, short_name, exp_role in expected_accounts:
            for ident in (email, email.upper(), short_name, short_name.upper()):
                user, err = auth_mod.authenticate_user(ident, secret_pw)
                self.assertIsNotNone(user, f"Login failed for {ident}: {err}")
                self.assertIsNone(err)
                self.assertEqual(user["role"], exp_role)
                self.assertEqual(user["email"], email)
                self.assertEqual(user["username"], short_name)
                self.assertTrue(user["is_active"])
                self.assertTrue(user["email_verified"])

    def test_missing_seed_password_does_not_generate_random_and_shows_ui_error(self):
        fake_st = SimpleNamespace(secrets={})
        with patch.dict(sys.modules, {"streamlit": fake_st}):
            res = db_mod.bootstrap_app()

        self.assertEqual(res, {})
        with closing(db_mod.get_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(cnt, 0)

        from streamlit.testing.v1 import AppTest

        def _run_missing_secret_ui():
            app_path = str(Path(__file__).resolve().parents[1] / "app.py")
            at = AppTest.from_file(app_path, default_timeout=60)
            at.secrets["SMTP_MODE"] = "console"
            at.run(timeout=60)
            err_msgs = [e.value for e in at.error]
            self.assertIn("SEED_PASSWORD is not set in Secrets", err_msgs)

        _preserve_local_modules(_run_missing_secret_ui)

    def test_reset_login_locks_overwrites_old_hashes_and_clears_otp_reset_tables(self):
        old_pw = generate_temp_password(14)
        new_pw = generate_temp_password(14) + "!"
        db_mod.bootstrap_app(password=old_pw)

        # Populate lockouts, OTPs, and password reset records
        t0 = datetime(2026, 12, 10, 15, 0, 0, tzinfo=timezone.utc)
        for idx in range(5):
            auth_mod.authenticate_user("admin@example.com", "WrongPass!9", now=t0 + timedelta(seconds=idx))
        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))
        auth_mod.send_email_otp("admin@example.com", "login_staff")
        auth_mod.request_password_reset("admin@example.com")

        # Without RESET_LOGIN_LOCKS=true, existing passwords are NEVER overwritten and locks stay
        fake_st_no_reset = SimpleNamespace(secrets={"SEED_PASSWORD": new_pw, "RESET_LOGIN_LOCKS": "false"})
        with patch.dict(sys.modules, {"streamlit": fake_st_no_reset}):
            db_mod.bootstrap_app()
        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))
        u_keep, err_keep = auth_mod.authenticate_user("admin@example.com", old_pw, now=t0 + timedelta(minutes=20))
        self.assertIsNotNone(u_keep, f"Old password should remain valid without RESET_LOGIN_LOCKS: {err_keep}")

        # With RESET_LOGIN_LOCKS="true", seeded passwords overwrite to SEED_PASSWORD & lock/OTP/reset tables clear
        for idx in range(5):
            auth_mod.authenticate_user("admin@example.com", "WrongPass!9", now=t0 + timedelta(minutes=25, seconds=idx))
        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=26)))

        fake_st_reset = SimpleNamespace(secrets={"SEED_PASSWORD": new_pw, "RESET_LOGIN_LOCKS": "true"})
        with patch.dict(sys.modules, {"streamlit": fake_st_reset}):
            db_mod.bootstrap_app()

        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=26)))
        with closing(db_mod.get_connection()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_otps").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM password_reset_codes").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM password_reset_rate_limits").fetchone()[0], 0)

        for email in ("superadmin@example.com", "admin@example.com", "officer@example.com", "citizen@example.com"):
            u_old, err_old = auth_mod.authenticate_user(email, old_pw)
            self.assertIsNone(u_old)
            self.assertEqual(err_old, "Wrong email or password")

            u_new, err_new = auth_mod.authenticate_user(email, new_pw)
            self.assertIsNotNone(u_new, f"New password failed for {email}: {err_new}")
            self.assertIsNone(err_new)

    def test_five_wrong_passwords_lock_expire_reset_and_unknown_isolation(self):
        test_pw = generate_temp_password(14)
        wrong_pw = generate_temp_password(12) + "X"
        db_mod.bootstrap_app(password=test_pw)

        t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        for idx in range(5):
            u, err = auth_mod.authenticate_user("admin@example.com", wrong_pw, now=t0 + timedelta(seconds=idx))
            self.assertIsNone(u)
            self.assertEqual(err, "Wrong email or password")

        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))
        self.assertTrue(auth_mod.is_login_locked("admin", now=t0 + timedelta(minutes=1)))

        u1, err1 = auth_mod.authenticate_user("admin@example.com", test_pw, now=t0 + timedelta(minutes=1, seconds=10))
        self.assertIsNone(u1)
        self.assertEqual(err1, "Too many attempts, try again in 14 minutes")

        u2, err2 = auth_mod.authenticate_user("admin", test_pw, now=t0 + timedelta(minutes=10, seconds=10))
        self.assertIsNone(u2)
        self.assertEqual(err2, "Too many attempts, try again in 5 minutes")

        # After 15 minutes timeout passes, account is unlocked and good login resets counter
        u_ok, err_ok = auth_mod.authenticate_user("admin@example.com", test_pw, now=t0 + timedelta(minutes=15, seconds=5))
        self.assertIsNotNone(u_ok)
        self.assertIsNone(err_ok)

        t1 = t0 + timedelta(minutes=20)
        for idx in range(4):
            auth_mod.authenticate_user("admin@example.com", wrong_pw, now=t1 + timedelta(seconds=idx))
        u_reset_ok, err_reset_ok = auth_mod.authenticate_user("admin@example.com", test_pw, now=t1 + timedelta(seconds=10))
        self.assertIsNotNone(u_reset_ok)
        self.assertIsNone(err_reset_ok)

        # Next 4 wrong attempts do NOT lock prematurely because counter reset to 0
        for idx in range(4):
            _, err_post = auth_mod.authenticate_user("admin@example.com", wrong_pw, now=t1 + timedelta(minutes=1, seconds=idx))
            self.assertEqual(err_post, "Wrong email or password")
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t1 + timedelta(minutes=2)))

        # Hammering an unknown identifier cannot lock any real user
        for idx in range(12):
            u_ghost, err_ghost = auth_mod.authenticate_user(
                "nonexistent_ghost@example.com", wrong_pw, now=t1 + timedelta(minutes=3, seconds=idx)
            )
            self.assertIsNone(u_ghost)
        self.assertIn("Too many attempts", str(err_ghost))
        self.assertFalse(auth_mod.is_login_locked("nonexistent_ghost@example.com", now=t1 + timedelta(minutes=4)))
        self.assertFalse(auth_mod.is_login_locked("citizen@example.com", now=t1 + timedelta(minutes=4)))

        u_real, err_real = auth_mod.authenticate_user("citizen@example.com", test_pw, now=t1 + timedelta(minutes=4))
        self.assertIsNotNone(u_real)
        self.assertIsNone(err_real)

        # Distinct "Verification code required" error when signup verification is pending or blank OTP verified
        reg = auth_mod.register(
            "pending_otp_u", "Pending User", test_pw, email="pending.otp@example.com", require_email=True
        )
        auth_mod.send_email_otp("pending.otp@example.com", "signup", user_id=reg["id"])
        u_pend, err_pend = auth_mod.authenticate_user("pending.otp@example.com", test_pw)
        self.assertIsNone(u_pend)
        self.assertEqual(err_pend, "Verification code required")
        with self.assertRaisesRegex(ValueError, "^Verification code required$"):
            auth_mod.verify_email_otp("pending.otp@example.com", "signup", "")

    def test_streamlit_console_otp_and_debug_login_panel(self):
        from streamlit.testing.v1 import AppTest

        def _run_ui():
            test_pw = generate_temp_password(14)
            app_path = str(Path(__file__).resolve().parents[1] / "app.py")
            at = AppTest.from_file(app_path, default_timeout=60)
            at.secrets["SEED_PASSWORD"] = test_pw
            at.secrets["SMTP_MODE"] = "console"
            at.secrets["DEBUG_LOGIN"] = "true"
            at.run(timeout=60)
            self.assertEqual(len(at.exception), 0, f"App startup raised exceptions: {[e.message for e in at.exception]}")

            # Temporary debug panel renders when DEBUG_LOGIN="true" without leaking passwords/hashes
            md_text = "\n".join(m.value for m in at.markdown)
            self.assertIn("bootstrap ran:** yes", md_text)
            self.assertIn("SEED_PASSWORD detected:** yes", md_text)
            self.assertNotIn(test_pw, md_text)
            self.assertNotIn("$argon2", md_text)

            # Staff login triggers console OTP prompt and rejects blank OTP cleanly
            at.text_input(key="login_username").set_value("admin@example.com")
            at.text_input(key="login_password").set_value(test_pw)
            at.button[0].click()
            at.run()
            self.assertEqual(len(at.error), 0, f"Unexpected UI error: {[e.value for e in at.error]}")

            dev_caps = [c.value for c in at.caption if "Console OTP" in c.value]
            self.assertTrue(dev_caps, "Expected dev-mode console OTP prompt for staff login")
            otp_code = dev_caps[0].split("`")[1].strip()

            at.text_input(key="staff_otp_code").set_value("")
            at.button[0].click()
            at.run()
            self.assertIn("Verification code required", [e.value for e in at.error])

            at.text_input(key="staff_otp_code").set_value(otp_code)
            at.button[0].click()
            at.run()
            self.assertIsNotNone(at.session_state["user"])
            self.assertEqual(at.session_state["user"]["email"], "admin@example.com")
            self.assertEqual(at.session_state["user"]["role"], "admin")

        _preserve_local_modules(_run_ui)

    def test_phase1_timestamps_lock_no_extend_admin_scope_and_reset_console_otp(self):
        import time

        from core.logging_setup import get_logger
        from core.utils import format_utc, parse_utc

        # Timestamp parser supports ISO 8601 (T/microseconds/Z) & SQLite space formats in UTC
        dt_t = parse_utc("2026-12-23T13:16:23.654321Z")
        dt_sp = parse_utc("2026-12-23 13:16:23")
        self.assertIsNotNone(dt_t)
        self.assertIsNotNone(dt_sp)
        self.assertEqual(dt_t.tzinfo, timezone.utc)
        self.assertEqual(format_utc(dt_sp), "2026-12-23T13:16:23Z")

        lg = get_logger("phase1_test")
        for h in lg.parent.handlers if lg.parent else []:
            if h.formatter is not None:
                self.assertIs(h.formatter.converter, time.gmtime)

        test_pw = generate_temp_password(14)
        db_mod.bootstrap_app(password=test_pw)

        with closing(db_mod.get_connection()) as conn:
            tbl_cnt = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
            dept_cnt = conn.execute("SELECT COUNT(*) FROM departments WHERE is_active = 1").fetchone()[0]
            sla_cnt = conn.execute("SELECT COUNT(*) FROM sla_policies").fetchone()[0]
            adm = conn.execute("SELECT id, district_id, mandal_id, department_id FROM users WHERE username='admin'").fetchone()
            off = conn.execute("SELECT id, district_id, mandal_id, department_id FROM users WHERE username='officer'").fetchone()
            aj = conn.execute("SELECT district_id, department_id FROM admin_jurisdictions WHERE user_id=?", (adm["id"],)).fetchone()
            uj = conn.execute("SELECT COUNT(*) FROM user_jurisdictions WHERE user_id=?", (adm["id"],)).fetchone()[0]

        self.assertGreaterEqual(tbl_cnt, 40)
        self.assertEqual(dept_cnt, 6)
        self.assertEqual(sla_cnt, 18)
        self.assertEqual((adm["district_id"], adm["mandal_id"], adm["department_id"]), (off["district_id"], off["mandal_id"], off["department_id"]))
        self.assertIsNotNone(aj)
        self.assertGreaterEqual(uj, 1)
        self.assertFalse(db_mod.has_pending_seed_password_reset())

        # Failed attempt WHILE locked must NOT extend locked_until
        t0 = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
        for idx in range(5):
            auth_mod.authenticate_user("admin@example.com", "Wrong!1234", now=t0 + timedelta(seconds=idx))
        with closing(db_mod.get_connection()) as conn:
            lock_initial = conn.execute("SELECT locked_until FROM users WHERE id=?", (adm["id"],)).fetchone()["locked_until"]
        auth_mod.authenticate_user("admin@example.com", "Wrong!1234", now=t0 + timedelta(minutes=8))
        with closing(db_mod.get_connection()) as conn:
            lock_after = conn.execute("SELECT locked_until FROM users WHERE id=?", (adm["id"],)).fetchone()["locked_until"]
        self.assertEqual(lock_initial, lock_after)

        # Password reset respects console OTP, email_verified=1, and per-user_id rate limit across username/email
        reset_res = auth_mod.request_password_reset("admin", now=t0, return_details=True)
        self.assertEqual(len(reset_res["dev_otp"]), 6)
        for _ in range(4):
            auth_mod.request_password_reset("admin@example.com", now=t0 + timedelta(minutes=1))
        with self.assertRaisesRegex(ValueError, "Too many password reset requests"):
            auth_mod.request_password_reset("admin", now=t0 + timedelta(minutes=2))


if __name__ == "__main__":
    unittest.main()
