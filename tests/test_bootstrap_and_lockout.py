"""
tests/test_bootstrap_and_lockout.py
Pytest / unittest proof suite verifying:
  1. Idempotent startup bootstrap on a fresh DB (reading SEED_PASSWORD from st.secrets or env,
     or generating/logging a random password once), run twice, and logging in as all 4 roles.
  2. One-time RESET_LOGIN_LOCKS="true" recovery flag behavior vs unset.
  3. Per-account 5-attempt lockout with 15-minute expiry timestamp, computed remaining-minute
     countdowns, and counter reset on successful login.
  4. Attempts against nonexistent usernames cannot lock out real accounts.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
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


class TestBootstrapAndLockout(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "DATABASE_URL",
                "SEED_PASSWORD",
                "RESET_LOGIN_LOCKS",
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

    def test_fresh_db_double_bootstrap_via_st_secrets_and_all_four_logins(self):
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

        expected_roles = {
            "superadmin@example.com": "super_admin",
            "admin@example.com": "admin",
            "officer@example.com": "employee",
            "citizen@example.com": "user",
        }
        with closing(db_mod.get_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(cnt, 4)

        for email, exp_role in expected_roles.items():
            user, err = auth_mod.authenticate_user(email, secret_pw)
            self.assertIsNotNone(user, f"Login failed for {email}: {err}")
            self.assertIsNone(err)
            self.assertEqual(user["role"], exp_role)
            self.assertTrue(user["is_active"])
            self.assertTrue(user["email_verified"])

    def test_bootstrap_random_password_logged_once_and_idempotent_without_secret(self):
        fake_st = SimpleNamespace(secrets={})
        boot_logger = logging.getLogger("cgs.database.bootstrap")
        records: list[str] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        cap = _Capture()
        boot_logger.addHandler(cap)
        try:
            with patch.dict(sys.modules, {"streamlit": fake_st}):
                first = db_mod.bootstrap_app()
                second = db_mod.bootstrap_app()
        finally:
            boot_logger.removeHandler(cap)

        self.assertEqual(len(first), 4)
        self.assertEqual(second, {})
        gen_pw = first["admin@example.com"]
        self.assertTrue(any(gen_pw in msg for msg in records))
        for email in first:
            u, err = auth_mod.authenticate_user(email, gen_pw)
            self.assertIsNotNone(u, f"Random bootstrap login failed for {email}: {err}")
            self.assertIsNone(err)

    def test_five_wrong_passwords_lock_expire_and_good_login_resets_counter(self):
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

        # Real remaining minutes are computed dynamically while locked (5th attempt was at t0 + 4s)
        u1, err1 = auth_mod.authenticate_user(
            "admin@example.com", test_pw, now=t0 + timedelta(minutes=1, seconds=10)
        )
        self.assertIsNone(u1)
        self.assertEqual(err1, "Too many attempts, try again in 14 minutes")

        u2, err2 = auth_mod.authenticate_user(
            "admin", test_pw, now=t0 + timedelta(minutes=10, seconds=10)
        )
        self.assertIsNone(u2)
        self.assertEqual(err2, "Too many attempts, try again in 5 minutes")

        # After 15 minutes timeout passes, account is unlocked automatically
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=15, seconds=5)))
        u_ok, err_ok = auth_mod.authenticate_user(
            "admin@example.com", test_pw, now=t0 + timedelta(minutes=15, seconds=5)
        )
        self.assertIsNotNone(u_ok)
        self.assertIsNone(err_ok)

        # Failed counter is zeroed on success: 4 more failures still allow a valid 5th login
        t1 = t0 + timedelta(minutes=20)
        for idx in range(4):
            u_fail, err_fail = auth_mod.authenticate_user(
                "admin@example.com", wrong_pw, now=t1 + timedelta(seconds=idx)
            )
            self.assertIsNone(u_fail)
            self.assertEqual(err_fail, "Wrong email or password")
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t1 + timedelta(seconds=10)))
        u_reset_ok, err_reset_ok = auth_mod.authenticate_user(
            "admin@example.com", test_pw, now=t1 + timedelta(seconds=10)
        )
        self.assertIsNotNone(u_reset_ok)
        self.assertIsNone(err_reset_ok)

        # Next 4 wrong attempts do NOT lock prematurely because counter reset to 0
        t2 = t1 + timedelta(minutes=1)
        for idx in range(4):
            _, err_post = auth_mod.authenticate_user("admin@example.com", wrong_pw, now=t2 + timedelta(seconds=idx))
            self.assertEqual(err_post, "Wrong email or password")
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t2 + timedelta(seconds=10)))

    def test_locked_out_nonexistent_username_never_locks_real_user(self):
        test_pw = generate_temp_password(14)
        wrong_pw = generate_temp_password(12) + "Z"
        db_mod.bootstrap_app(password=test_pw)

        t0 = datetime(2026, 12, 10, 14, 0, 0, tzinfo=timezone.utc)
        last_unknown_err = None
        for idx in range(12):
            u_ghost, err_ghost = auth_mod.authenticate_user(
                "nonexistent_ghost@example.com",
                wrong_pw,
                now=t0 + timedelta(seconds=idx),
            )
            self.assertIsNone(u_ghost)
            last_unknown_err = err_ghost

        # Unknown global rate limit may rate-limit unknown probes without locking nonexistent key or real users
        self.assertIn("Too many attempts", str(last_unknown_err))
        self.assertFalse(auth_mod.is_login_locked("nonexistent_ghost@example.com", now=t0 + timedelta(minutes=1)))
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))

        with closing(db_mod.get_connection()) as conn:
            ghost_rows = conn.execute(
                "SELECT COUNT(*) FROM login_attempts WHERE lower(username) = 'nonexistent_ghost@example.com'"
            ).fetchone()[0]
        self.assertEqual(ghost_rows, 0)

        for real_email in ("admin@example.com", "citizen@example.com", "superadmin@example.com"):
            u_real, err_real = auth_mod.authenticate_user(
                real_email, test_pw, now=t0 + timedelta(minutes=1)
            )
            self.assertIsNotNone(u_real, f"Real user {real_email} was affected by nonexistent attempts: {err_real}")
            self.assertIsNone(err_real)

    def test_reset_login_locks_secret_clears_locks_only_when_true(self):
        test_pw = generate_temp_password(14)
        wrong_pw = generate_temp_password(12) + "Q"
        fake_st_unset = SimpleNamespace(secrets={"SEED_PASSWORD": test_pw})

        with patch.dict(sys.modules, {"streamlit": fake_st_unset}):
            db_mod.bootstrap_app()

        t0 = datetime(2026, 12, 10, 15, 0, 0, tzinfo=timezone.utc)
        for idx in range(5):
            auth_mod.authenticate_user("admin@example.com", wrong_pw, now=t0 + timedelta(seconds=idx))
        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))

        # Unset RESET_LOGIN_LOCKS leaves existing lock intact
        with patch.dict(sys.modules, {"streamlit": fake_st_unset}):
            db_mod.bootstrap_app()
        self.assertTrue(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))

        # RESET_LOGIN_LOCKS = "true" clears all locks & counters on startup
        fake_st_reset = SimpleNamespace(secrets={"SEED_PASSWORD": test_pw, "RESET_LOGIN_LOCKS": "true"})
        with patch.dict(sys.modules, {"streamlit": fake_st_reset}):
            db_mod.bootstrap_app()
        self.assertFalse(auth_mod.is_login_locked("admin@example.com", now=t0 + timedelta(minutes=1)))

        u_ok, err_ok = auth_mod.authenticate_user("admin@example.com", test_pw, now=t0 + timedelta(minutes=1))
        self.assertIsNotNone(u_ok)
        self.assertIsNone(err_ok)

    def test_streamlit_app_startup_bootstraps_fresh_db_and_logs_in(self):
        from streamlit.testing.v1 import AppTest

        pkg_prefixes = ("core", "analytics", "geo", "ml", "nlp", "notifications", "ui")
        saved_modules = {
            k: v
            for k, v in sys.modules.items()
            if k in pkg_prefixes or k.startswith(tuple(f"{p}." for p in pkg_prefixes))
        }
        try:
            test_pw = generate_temp_password(14)
            app_path = str(Path(__file__).resolve().parents[1] / "app.py")
            at = AppTest.from_file(app_path, default_timeout=60)
            at.secrets["SEED_PASSWORD"] = test_pw
            at.secrets["SMTP_MODE"] = "console"
            at.run(timeout=60)
            self.assertEqual(
                len(at.exception), 0, f"App startup raised exceptions: {[e.message for e in at.exception]}"
            )

            at.text_input(key="login_username").set_value("admin@example.com")
            at.text_input(key="login_password").set_value(test_pw)
            at.button[0].click()
            at.run()
            self.assertEqual(len(at.error), 0, f"Unexpected UI error: {[e.value for e in at.error]}")
            dev_caps = [c.value for c in at.caption if "Console OTP" in c.value]
            self.assertTrue(dev_caps, "Expected dev-mode console OTP prompt for admin login")
            otp_code = dev_caps[0].split("`")[1].strip()
            at.text_input(key="staff_otp_code").set_value(otp_code)
            at.button[0].click()
            at.run()
            self.assertIsNotNone(at.session_state["user"])
            self.assertEqual(at.session_state["user"]["email"], "admin@example.com")
            self.assertEqual(at.session_state["user"]["role"], "admin")
        finally:
            for mod_name, mod_obj in saved_modules.items():
                sys.modules[mod_name] = mod_obj


if __name__ == "__main__":
    unittest.main()
