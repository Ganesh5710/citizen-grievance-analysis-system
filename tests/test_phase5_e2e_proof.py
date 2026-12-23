"""
Phase 5 Mandatory End-to-End Proof Suite:
  1. AppTest login on a fresh DB for all 4 seeded roles (staff via console OTP).
  2. Full lifecycle: citizen signup w/ console OTP -> structured addr + photo submit ->
     admin view/assign -> employee accept/resolve -> citizen confirm w/ rating ->
     public tracking w/ hint -> CSV/XLSX/PDF export -> DPDP export & anonymize ->
     escalation cron.
  3. Lockout (5 fails, no extend while locked, expiry, success reset, unknown isolation,
     RESET_LOGIN_LOCKS clears all lock sources), double bootstrap, cross-mandal denial.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.privacy as priv_mod
import core.public_status as pub_mod
import core.reports as rep_mod
from core.security import generate_temp_password
from core.utils import parse_utc
import scripts.run_escalations as esc_script


def _preserve_local_modules(fn):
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


def _make_png(color=(25, 110, 200)) -> tuple[str, bytes]:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buf, format="PNG")
    return ("photo.png", buf.getvalue())


class TestPhase5EndToEndProof(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "DATABASE_URL",
                "SEED_PASSWORD",
                "RESET_LOGIN_LOCKS",
                "DEBUG_LOGIN",
                "SMTP_MODE",
                "STORAGE_BACKEND",
                "CGS_LOCKOUT_MAX_ATTEMPTS",
                "CGS_LOCKOUT_MINUTES",
                "CGS_SUBMISSION_COOLDOWN_SECONDS",
            )
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase5_proof_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase5.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("SEED_PASSWORD", None)
        os.environ.pop("RESET_LOGIN_LOCKS", None)
        os.environ.pop("DEBUG_LOGIN", None)
        os.environ["SMTP_MODE"] = "console"
        os.environ["STORAGE_BACKEND"] = "local"
        os.environ["CGS_LOCKOUT_MAX_ATTEMPTS"] = "5"
        os.environ["CGS_LOCKOUT_MINUTES"] = "15"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"

    def tearDown(self) -> None:
        for k, val in self._saved_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_01_apptest_fresh_db_logs_in_all_four_seeded_accounts_with_console_otp(self) -> None:
        from streamlit.testing.v1 import AppTest

        secret_pw = generate_temp_password(14)
        app_path = str(Path(__file__).resolve().parents[1] / "app.py")

        expected = [
            ("superadmin@example.com", "super_admin", True),
            ("admin@example.com", "admin", True),
            ("officer@example.com", "employee", True),
            ("citizen@example.com", "user", False),
        ]

        def _run_all():
            for email, role, expects_otp in expected:
                at = AppTest.from_file(app_path, default_timeout=60)
                at.secrets["SEED_PASSWORD"] = secret_pw
                at.secrets["SMTP_MODE"] = "console"
                at.run(timeout=60)
                self.assertEqual(len(at.exception), 0, f"Startup error for {email}: {[e.message for e in at.exception]}")

                at.text_input(key="login_username").set_value(email)
                at.text_input(key="login_password").set_value(secret_pw)
                at.button[0].click()
                at.run(timeout=60)
                self.assertEqual(len(at.exception), 0, f"Login error for {email}: {[e.message for e in at.exception]}")
                self.assertEqual(len(at.error), 0, f"Unexpected error banner for {email}: {[e.value for e in at.error]}")

                if expects_otp:
                    dev_caps = [c.value for c in at.caption if "Console OTP" in c.value]
                    self.assertTrue(dev_caps, f"Expected console OTP prompt for {email}")
                    otp_code = dev_caps[0].split("`")[1].strip()
                    at.text_input(key="staff_otp_code").set_value(otp_code)
                    at.button[0].click()
                    at.run(timeout=60)
                    self.assertEqual(len(at.exception), 0, f"Dashboard error after OTP for {email}: {[e.message for e in at.exception]}")

                user_state = at.session_state["user"]
                self.assertIsNotNone(user_state, f"Session missing user for {email}")
                self.assertEqual(user_state["email"], email)
                self.assertEqual(user_state["role"], role)

        _preserve_local_modules(_run_all)

    def test_02_end_to_end_civic_lifecycle_exports_privacy_and_escalation_cron(self) -> None:
        seed_pw = generate_temp_password(14)
        fake_st = SimpleNamespace(secrets={"SEED_PASSWORD": seed_pw})
        with patch.dict(sys.modules, {"streamlit": fake_st}):
            db_mod.bootstrap_app()

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        adm = auth_mod.login("admin@example.com", seed_pw)
        emp = auth_mod.login("officer@example.com", seed_pw)
        assert adm is not None and emp is not None

        adm_dist = int(adm["district_id"])
        adm_mandal = int(adm["mandal_id"])
        with closing(db_mod.get_connection()) as conn, conn:
            tv_row = conn.execute(
                "SELECT id, pincode FROM towns_villages WHERE district_id = ? AND mandal_id = ? LIMIT 1",
                (adm_dist, adm_mandal),
            ).fetchone()
            if tv_row is None:
                conn.execute(
                    "INSERT INTO towns_villages (district_id, mandal_id, name, pincode, is_active) VALUES (?, ?, 'Demo Town', '522002', 1)",
                    (adm_dist, adm_mandal),
                )
                tv_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            else:
                tv_id = int(tv_row["id"])
            ar_row = conn.execute(
                "SELECT id FROM areas WHERE district_id = ? AND mandal_id = ? LIMIT 1",
                (adm_dist, adm_mandal),
            ).fetchone()
            if ar_row is None:
                conn.execute(
                    "INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Demo Area', 16.3067, 80.4365, 1)",
                    (adm_dist, adm_mandal, tv_id),
                )
                area_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            else:
                area_id = int(ar_row["id"])
            pin_row = conn.execute("SELECT pincode FROM pincodes WHERE area_id = ? LIMIT 1", (area_id,)).fetchone()
            if pin_row is None:
                conn.execute(
                    "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522099', ?, ?, (SELECT state_id FROM districts WHERE id = ?))",
                    (area_id, adm_dist, adm_dist),
                )
                pincode = "522099"
            else:
                pincode = str(pin_row["pincode"])

        # 1. Citizen signup with console OTP
        cit_pw = generate_temp_password(14)
        cit = auth_mod.register(
            "e2e_cit", "Kiran Rao", cit_pw,
            phone="9876543210", email="kiran.e2e@example.com", require_email=True,
        )
        self.assertFalse(cit["is_active"])
        otp_info = auth_mod.send_email_otp(cit["email"], "signup", user_id=cit["id"])
        self.assertTrue(otp_info["dev_otp"])
        auth_mod.verify_email_otp(cit["email"], "signup", otp_info["dev_otp"])
        cit_authed, err = auth_mod.authenticate_user("kiran.e2e@example.com", cit_pw)
        self.assertIsNone(err)
        self.assertIsNotNone(cit_authed)

        # 2. Submit complaint with structured address & 1 photo
        inc_id = comp_mod.submit_complaint(
            cit_authed,
            depts["Water"],
            "Main water pipe burst near market for 3 days.",
            files=[_make_png()],
            pincode=pincode,
            district_id=adm_dist,
            mandal_id=adm_mandal,
            town_village_id=tv_id,
            area_id=area_id,
            street="Market Road",
        )
        adm_queue = comp_mod.get_complaints(adm)
        comp = next(c for c in adm_queue if c["incident_id"] == inc_id)
        self.assertEqual(comp["status"], "Awaiting Assignment")
        self.assertEqual(comp["photo_count"], 1)

        # 3. Admin assigns -> Employee accepts & resolves -> Citizen confirms with rating
        assigned = comp_mod.assign_task(adm, comp["id"], emp["id"], instructions="Inspect main valve.")
        self.assertEqual(assigned["status"], "Assigned")
        accepted = comp_mod.accept_task(emp, comp["id"])
        self.assertEqual(accepted["status"], "In Progress")
        resolved = comp_mod.update_task_status(
            emp, comp["id"], new_status="Resolved", remark="Replaced burst joint and restored pressure."
        )
        self.assertEqual(resolved["status"], "Resolved")
        closed = comp_mod.submit_feedback(cit_authed, comp["id"], accepted=True, rating=5, comment="Fast resolution!")
        self.assertEqual(closed["status"], "Closed")

        # 4. Public status tracking with contact hints (phone last4 & email first3)
        pub_mob = pub_mod.lookup_public_status(inc_id, "3210", client_key="e2e-pub-1")
        pub_em = pub_mod.lookup_public_status(inc_id, "kir", client_key="e2e-pub-2")
        self.assertEqual(pub_mob["status"], "Closed")
        self.assertEqual(pub_em["status"], "Closed")

        # 5. CSV, XLSX, and PDF exports
        csv_bytes = rep_mod.export_complaints_csv(adm)
        xlsx_bytes = rep_mod.export_complaints_xlsx(adm)
        pdf_bytes = rep_mod.export_complaints_pdf(adm)
        self.assertIn(inc_id.encode("utf-8"), csv_bytes)
        self.assertTrue(xlsx_bytes.startswith(b"PK"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        # 6. DPDP export + anonymize
        exp_j = json.loads(priv_mod.export_own_data(cit_authed, "json")["content"])
        exp_c = priv_mod.export_own_data(cit_authed, "csv")["content"]
        self.assertEqual(len(exp_j["complaints"]), 1)
        self.assertIn(inc_id, exp_c)
        priv_mod.anonymize_own_account(cit_authed, "E2E completion erasure")
        self.assertIsNone(auth_mod.login("e2e_cit", cit_pw))

        # 7. Escalation cron runs cleanly
        self.assertEqual(esc_script.main(), 0)

    def test_03_lockout_bootstrap_double_run_reset_locks_and_cross_mandal_isolation(self) -> None:
        seed_pw = generate_temp_password(14)
        fake_st = SimpleNamespace(secrets={"SEED_PASSWORD": seed_pw})
        with patch.dict(sys.modules, {"streamlit": fake_st}):
            db_mod.bootstrap_app()
            db_mod.bootstrap_app()

        t0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        for i in range(5):
            _, err = auth_mod.authenticate_user("admin@example.com", "Wrong!Pass1", now=t0 + timedelta(seconds=i))
            self.assertIsNotNone(err)

        # Locked after 5 failures; retry during lock must NOT extend locked_until
        _, err_locked = auth_mod.authenticate_user("admin@example.com", seed_pw, now=t0 + timedelta(minutes=1))
        self.assertIn("Too many attempts", err_locked)
        with closing(db_mod.get_connection()) as conn:
            lu1 = parse_utc(
                conn.execute("SELECT locked_until FROM users WHERE lower(email) = 'admin@example.com'").fetchone()["locked_until"]
            )
        auth_mod.authenticate_user("admin@example.com", "StillWrong!1", now=t0 + timedelta(minutes=8))
        with closing(db_mod.get_connection()) as conn:
            lu2 = parse_utc(
                conn.execute("SELECT locked_until FROM users WHERE lower(email) = 'admin@example.com'").fetchone()["locked_until"]
            )
        self.assertEqual(lu1, lu2)

        # Lock expires after timeout and success resets failed counter
        u_ok, err_ok = auth_mod.authenticate_user("admin@example.com", seed_pw, now=t0 + timedelta(minutes=16))
        self.assertIsNone(err_ok)
        self.assertIsNotNone(u_ok)
        with closing(db_mod.get_connection()) as conn:
            u_row = conn.execute(
                "SELECT failed_login_attempts, locked_until FROM users WHERE lower(email) = 'admin@example.com'"
            ).fetchone()
            self.assertEqual(u_row["failed_login_attempts"], 0)
            self.assertIsNone(u_row["locked_until"])

        # Unknown username flood cannot lock a real account
        for idx in range(10):
            auth_mod.authenticate_user(f"nonexistent_{idx}@example.com", "Bad!Pass1", now=t0 + timedelta(minutes=20, seconds=idx))
        cit_ok, err_cit = auth_mod.authenticate_user("citizen@example.com", seed_pw, now=t0 + timedelta(minutes=20, seconds=30))
        self.assertIsNone(err_cit)
        self.assertIsNotNone(cit_ok)

        # Seed lock/OTP/reset rows -> RESET_LOGIN_LOCKS clears EVERY lock source while preserving __cgs_hmac_secret__
        for i in range(5):
            auth_mod.authenticate_user("officer@example.com", "Wrong!Pass1", now=t0 + timedelta(minutes=30, seconds=i))
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute(
                "INSERT INTO password_reset_rate_limits (identifier, attempt_count, window_start) VALUES ('__cgs_hmac_secret__', 0, 'keep')"
            )
        auth_mod.send_email_otp("citizen@example.com", "signup", user_id=cit_ok["id"], now=t0 + timedelta(minutes=31))
        fake_st_reset = SimpleNamespace(secrets={"SEED_PASSWORD": seed_pw, "RESET_LOGIN_LOCKS": "true"})
        with patch.dict(sys.modules, {"streamlit": fake_st_reset}):
            db_mod.bootstrap_app()
        with closing(db_mod.get_connection()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_otps").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM password_reset_codes").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM users WHERE failed_login_attempts != 0 OR locked_until IS NOT NULL").fetchone()[0],
                0,
            )
            self.assertIsNotNone(
                conn.execute("SELECT window_start FROM password_reset_rate_limits WHERE identifier = '__cgs_hmac_secret__'").fetchone()
            )

        # Cross-mandal isolation: Mandal 2 Admin cannot act on Mandal 1 complaint
        sa = auth_mod.login("superadmin@example.com", seed_pw)
        adm_seed = auth_mod.login("admin@example.com", seed_pw)
        d_id = int(adm_seed["district_id"])
        m1_id = int(adm_seed["mandal_id"])
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'P5 Other Mandal', 1)", (d_id,))
            m2_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            ar_row = conn.execute(
                "SELECT id FROM areas WHERE district_id = ? AND (mandal_id IS NULL OR mandal_id = ?) LIMIT 1",
                (d_id, m1_id),
            ).fetchone()
            if ar_row is None:
                conn.execute(
                    "INSERT INTO areas (district_id, mandal_id, name, is_active) VALUES (?, ?, 'P5 Area', 1)",
                    (d_id, m1_id),
                )
                ar_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            else:
                ar_id = int(ar_row["id"])
            pin_row = conn.execute("SELECT pincode FROM pincodes WHERE area_id = ? LIMIT 1", (ar_id,)).fetchone()
            if pin_row is None:
                conn.execute(
                    "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522088', ?, ?, (SELECT state_id FROM districts WHERE id = ?))",
                    (ar_id, d_id, d_id),
                )
                pin_val = "522088"
            else:
                pin_val = str(pin_row["pincode"])

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        adm_m1 = auth_mod.create_user_account(sa, "p5_admm1", "Adm M1", generate_temp_password(12), "admin", district_id=d_id, mandal_id=m1_id, email="p5m1@ap.gov.in")
        adm_m2 = auth_mod.create_user_account(sa, "p5_admm2", "Adm M2", generate_temp_password(12), "admin", district_id=d_id, mandal_id=m2_id, email="p5m2@ap.gov.in")
        inc = comp_mod.submit_complaint(
            cit_ok, depts["Water"], "Pipe broken near Mandal 1 school for 2 days.",
            "School St", pincode=pin_val, district_id=d_id, mandal_id=m1_id, area_id=ar_id,
        )
        comp = next(c for c in comp_mod.get_complaints(adm_m1) if c["incident_id"] == inc)
        with self.assertRaises(PermissionError):
            comp_mod.assign_task(adm_m2, comp["id"], None, reason="Cross mandal blocked")


if __name__ == "__main__":
    unittest.main()
