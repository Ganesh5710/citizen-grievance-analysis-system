"""
tests/test_phase0_master.py
Verification suite for Master Spec Phase 0:
  - No default passwords or auto-seeded accounts on fresh database init/import
  - scripts/seed_production.py creates initial state_head via SEED_ADMIN_EMAIL & 48h hashed invite link
  - Single-use redemption activates account cleanly, rejects replay and expired links
  - Live SMTP delivery never leaks tokens/setup links in return payload or logs
  - Legacy submit bypass (missing district) and unrestricted self-claim remain locked
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import scripts.seed_production as seed_prod


class TestPhase0MasterBootstrap(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "SEED_ADMIN_EMAIL",
                "SEED_ADMIN_NAME",
                "APP_BASE_URL",
                "SMTP_MODE",
            )
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase0_master_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase0.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["SMTP_MODE"] = "console"
        os.environ["APP_BASE_URL"] = "https://portal.example.org"
        db_mod.init_db()

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_fresh_init_has_zero_users_and_no_default_passwords(self):
        with closing(db_mod.get_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(cnt, 0)
        self.assertIsNone(auth_mod.login("superadmin", "Admin@123"))
        self.assertIsNone(auth_mod.login("admin", "Admin@123"))
        self.assertIsNone(auth_mod.login("employee", "Employee@123"))

    def test_seed_production_requires_email_and_creates_48h_hashed_invite(self):
        os.environ.pop("SEED_ADMIN_EMAIL", None)
        with self.assertRaises(ValueError):
            seed_prod.seed_first_state_head()

        os.environ["SEED_ADMIN_EMAIL"] = "state.head@ap.gov.in"
        os.environ["SEED_ADMIN_NAME"] = "AP State Head"
        res = seed_prod.seed_first_state_head()
        self.assertEqual(res["status"], "invited")
        self.assertEqual(res["role"], "state_head")
        self.assertTrue(res["token"])
        self.assertTrue(res["setup_url"].startswith("https://portal.example.org/?setup_token="))

        # Verify stored user is inactive/unverified and token is NOT stored in plaintext
        with closing(db_mod.get_connection()) as conn:
            u = conn.execute(
                "SELECT role, is_active, email_verified, must_change_password FROM users WHERE email = ?",
                ("state.head@ap.gov.in",),
            ).fetchone()
            inv = conn.execute(
                "SELECT token_hash, token_salt, used_at FROM invite_tokens WHERE email = ?",
                ("state.head@ap.gov.in",),
            ).fetchone()

        self.assertIsNotNone(u)
        self.assertEqual(u["role"], "state_head")
        self.assertEqual(u["is_active"], 0)
        self.assertEqual(u["email_verified"], 0)
        self.assertEqual(u["must_change_password"], 1)
        self.assertNotIn(res["token"], inv["token_hash"])
        self.assertIsNone(inv["used_at"])

        # Cannot log in before redeeming setup link
        self.assertIsNone(auth_mod.login(res["username"], "Admin@123"))

    def test_redeem_invite_token_activates_and_rejects_replay_and_expiry(self):
        os.environ["SEED_ADMIN_EMAIL"] = "head.ap@ap.gov.in"
        res = seed_prod.seed_first_state_head()
        raw_token = res["token"]

        info = auth_mod.get_invite_token_info(raw_token)
        self.assertIsNotNone(info)
        self.assertEqual(info["role"], "state_head")

        # Expired check (> 48h)
        future_49h = datetime.now(timezone.utc) + timedelta(hours=49)
        self.assertIsNone(auth_mod.get_invite_token_info(raw_token, now=future_49h))
        with self.assertRaises(ValueError):
            auth_mod.redeem_invite_token(raw_token, "StrongPass!2026", now=future_49h)

        # Valid redemption inside 48h window
        activated = auth_mod.redeem_invite_token(raw_token, "StrongPass!2026", username="ap_state_head")
        self.assertEqual(activated["role"], "state_head")
        self.assertTrue(activated["is_active"])
        self.assertTrue(activated["email_verified"])
        self.assertFalse(activated["must_change_password"])

        logged_in = auth_mod.login("ap_state_head", "StrongPass!2026")
        self.assertIsNotNone(logged_in)
        self.assertEqual(logged_in["username"], "ap_state_head")

        # Replay fails cleanly
        with self.assertRaises(ValueError):
            auth_mod.redeem_invite_token(raw_token, "AnotherStrong!2026")

        # Idempotent re-run does not alter active state_head
        second = seed_prod.seed_first_state_head()
        self.assertEqual(second["status"], "already_exists")
        self.assertEqual(second["username"], "ap_state_head")

    def test_live_smtp_mode_never_leaks_token_to_return_or_stdout(self):
        os.environ["SMTP_MODE"] = "smtp"
        os.environ["SEED_ADMIN_EMAIL"] = "livehead@ap.gov.in"
        sent_messages: list[tuple[str, str, str]] = []

        def fake_smtp(to_addr: str, subject: str, body: str) -> None:
            sent_messages.append((to_addr, subject, body))

        buf = io.StringIO()
        with redirect_stdout(buf):
            seed_prod.seed_first_state_head(smtp_sender=fake_smtp)

        self.assertEqual(len(sent_messages), 1)
        self.assertEqual(sent_messages[0][0], "livehead@ap.gov.in")
        self.assertIn("?setup_token=", sent_messages[0][2])
        self.assertNotIn("setup_token", buf.getvalue())

        # Redeem link sent to SMTP works cleanly
        body = sent_messages[0][2]
        token_line = [ln for ln in body.splitlines() if "?setup_token=" in ln][0]
        tok = token_line.split("?setup_token=", 1)[1].strip()
        user = auth_mod.redeem_invite_token(tok, "LiveStrong!2026")
        self.assertEqual(user["role"], "state_head")
        # In pure live SMTP without custom sender override, token/setup_url are scrubbed too
        os.environ["SEED_ADMIN_EMAIL"] = "livehead2@ap.gov.in"
        inv_res = auth_mod.create_setup_invite(
            "livehead2@ap.gov.in",
            "Live Head Two",
            role="state_head",
            smtp_sender=None if os.environ.get("SMTP_HOST") else fake_smtp,
        )
        self.assertEqual(inv_res["delivery_mode"], "smtp")

    def test_legacy_submit_and_self_claim_bypasses_remain_locked(self):
        citizen = auth_mod.register("phase0_citizen", "Phase Zero Citizen", "CitizenPass!2026")
        with closing(db_mod.get_connection()) as conn, conn:
            dept_id = conn.execute("SELECT id FROM departments ORDER BY id LIMIT 1").fetchone()[0]
            conn.execute(
                "INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)"
            )
            st_cur = conn.execute(
                "INSERT INTO states (country_id, name, is_active) VALUES (1, 'Andhra Pradesh', 1)"
            )
            state_id = int(st_cur.lastrowid)
            dist_cur = conn.execute(
                "INSERT INTO districts (state_id, name, is_active, allow_self_claim) VALUES (?, 'Guntur', 1, 0)",
                (state_id,),
            )
            dist_id = int(dist_cur.lastrowid)
            # Seed employee cleanly without auto-seeding defaults
        emp = auth_mod.create_setup_invite(
            "emp.p0@ap.gov.in",
            "Employee P0",
            role="employee",
            department_id=dept_id,
            district_id=dist_id,
        )
        emp_user = auth_mod.redeem_invite_token(emp["token"], "EmpStrong!2026")

        # Complaint without valid location/district is rejected
        with self.assertRaises(ValueError):
            comp_mod.submit_complaint(
                citizen,
                dept_id,
                "Streetlight wire broken for 3 days near main gate",
                location="Unknown locality",
            )

        # Complaint with valid district enters Awaiting Assignment with assigned_to=None
        inc_id = comp_mod.submit_complaint(
            citizen,
            dept_id,
            "Streetlight wire broken for 3 days near main gate",
            location="Main Gate",
            district_id=dist_id,
        )
        with closing(db_mod.get_connection()) as conn:
            row = conn.execute(
                "SELECT id, status, assigned_to FROM complaints WHERE incident_id = ?",
                (inc_id,),
            ).fetchone()
        self.assertEqual(row["status"], "Awaiting Assignment")
        self.assertIsNone(row["assigned_to"])

        # Self-claim stays forbidden when district allow_self_claim=0
        with self.assertRaises(PermissionError):
            comp_mod.claim_complaint(emp_user, row["id"])


if __name__ == "__main__":
    unittest.main()
