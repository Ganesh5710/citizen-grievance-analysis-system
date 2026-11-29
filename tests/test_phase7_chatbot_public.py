"""
tests/test_phase7_chatbot_public.py
Verification suite for Master Spec Phase 7:
  - Public ticket status verification: first 3 characters of registered email OR last 4 digits of mobile
  - Anti-enumeration & rejection of domain/wrong email suffixes
  - Citizen Assistant Chatbot (core/chatbot.py): ticket lookup, status summary, SLA/appeal help,
    strict cross-citizen IDOR isolation, permission enforcement, and AppTest rendering
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

import core.auth as auth_mod
import core.chatbot as bot_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.public_status as pub_mod


class TestPhase7ChatbotAndPublicLookup(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("CGS_DB_PATH", "CGS_UPLOADS_DIR", "SMTP_MODE", "CGS_SUBMISSION_COOLDOWN_SECONDS")
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase7_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase7.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        db_mod.init_db()

        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            sid = int(conn.execute("INSERT INTO states (country_id, name, is_active) VALUES (1, 'Andhra Pradesh', 1)").lastrowid)
            self.d_gnt = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Guntur', 1)", (sid,)).lastrowid)
            self.m_mgl = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Mangalagiri', 1)", (self.d_gnt,)).lastrowid)
            self.tv1 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Nowluru', 1)", (self.m_mgl, self.d_gnt)).lastrowid)
            self.ar1 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Nowluru B.O', 16.43, 80.56, 1)", (self.d_gnt, self.m_mgl, self.tv1)).lastrowid)
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522503', ?, ?, ?)", (self.ar1, self.d_gnt, sid))
        db_mod.init_db()

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        self.water_id = depts["Water"]

        self.cit1 = auth_mod.register(
            "alice_cit", "Alice Citizen", "AlicePass!2026",
            phone="9876543210", email="alice.citizen@example.com",
        )
        self.cit2 = auth_mod.register(
            "bob_cit", "Bob Citizen", "BobPass!2026",
            phone="9123456789", email="bob.other@example.com",
        )
        self.sh = auth_mod.redeem_invite_token(
            auth_mod.create_setup_invite("sh7@ap.gov.in", "State Head 7", role="state_head")["token"],
            "StrongSH7!2026",
        )

        self.inc1 = comp_mod.submit_complaint(
            self.cit1, self.water_id,
            "Water pipe burst near Nowluru school for 2 days", "Street 2",
            pincode="522503", area_id=self.ar1,
        )
        self.inc2 = comp_mod.submit_complaint(
            self.cit2, self.water_id,
            "Secret municipal drainage issue for Bob only", "Lane 9",
            pincode="522503", area_id=self.ar1,
        )

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_01_public_lookup_first3_email_and_last4_mobile(self):
        # First 3 characters of registered email ("ali" / "ALI") succeed
        res_email = pub_mod.lookup_public_status(self.inc1, "ALI", client_key="c_email")
        self.assertEqual(res_email["incident_id"], self.inc1)
        self.assertEqual(res_email["department"], "Water")
        self.assertNotIn("email", res_email)
        self.assertNotIn("phone", res_email)

        # Last 4 digits of registered mobile ("3210") succeed
        res_mob = pub_mod.lookup_public_status(self.inc1, "3210", client_key="c_mob")
        self.assertEqual(res_mob["incident_id"], self.inc1)

        # Old suffix tricks (".com" / "izen") or wrong prefix ("bob") must fail uniformly
        for bad_hint in (".com", "izen", "bob", "9999", "ab"):
            with self.assertRaises(ValueError):
                pub_mod.lookup_public_status(self.inc1, bad_hint, client_key="c_bad")

    def test_02_citizen_chatbot_grounded_and_idor_safe(self):
        # Specific own ticket lookup
        r1 = bot_mod.answer_citizen_query(self.cit1, f"What is the status of {self.inc1}?")
        self.assertEqual(r1["referenced_incidents"], [self.inc1])
        self.assertIn(self.inc1, r1["reply"])
        self.assertIn("Water", r1["reply"])

        # Cross-citizen IDOR probe: Alice asks about Bob's ticket ID -> blocked without existence leak
        r_idor = bot_mod.answer_citizen_query(self.cit1, f"Check ticket {self.inc2}")
        self.assertEqual(r_idor["referenced_incidents"], [])
        self.assertIn("could not find", r_idor["reply"].lower())
        self.assertNotIn("Bob", r_idor["reply"])
        self.assertNotIn("Secret", r_idor["reply"])

        # General status summary, SLA/escalation, appeal guide, empty query
        r_sum = bot_mod.answer_citizen_query(self.cit1, "What is the status of my complaints?")
        self.assertIn(self.inc1, r_sum["reply"])
        self.assertNotIn(self.inc2, r_sum["reply"])

        r_sla = bot_mod.answer_citizen_query(self.cit1, "When is my SLA due and how does escalation work?")
        self.assertIn("SLA", r_sla["reply"])

        r_app = bot_mod.answer_citizen_query(self.cit1, "How do I appeal or reopen?")
        self.assertIn("Appeal", r_app["reply"])

        r_empty = bot_mod.answer_citizen_query(self.cit1, "   ")
        self.assertIn("Ticket ID", r_empty["reply"])

        # Staff / unauthenticated caller lacks view_own_complaints -> PermissionError
        with self.assertRaises(PermissionError):
            bot_mod.answer_citizen_query(None, "hello")
        with self.assertRaises(PermissionError):
            bot_mod.answer_citizen_query(self.sh, "status")

    def test_03_citizen_apptest_with_assistant_tab_renders_cleanly(self):
        at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=25)
        at.session_state["user"] = self.cit1
        at.run()
        self.assertEqual(len(at.exception), 0, f"Citizen AppTest error: {[e.message for e in at.exception]}")


if __name__ == "__main__":
    unittest.main()
