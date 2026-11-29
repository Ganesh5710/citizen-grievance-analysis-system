"""
tests/test_phase6_master_analytics.py
Verification suite for Master Spec Phase 6:
  - get_district_ranking_metrics & get_mandal_ranking_metrics (scope isolation & counts)
  - get_public_transparency_by_area (<5 suppression & zero PII)
  - AppTest rendering with @st.fragment(run_every=30) live KPIs across all 5 roles + public tab
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

import core.analytics_geo as ag_mod
import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.oversight as ov_mod


class TestPhase6MasterAnalytics(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("CGS_DB_PATH", "CGS_UPLOADS_DIR", "SMTP_MODE", "CGS_SUBMISSION_COOLDOWN_SECONDS")
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase6_analytics_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase6.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        db_mod.init_db()

        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            sid = int(conn.execute("INSERT INTO states (country_id, name, is_active) VALUES (1, 'Andhra Pradesh', 1)").lastrowid)
            self.d_gnt = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Guntur', 1)", (sid,)).lastrowid)
            self.d_krs = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Krishna', 1)", (sid,)).lastrowid)
            self.m_mgl = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Mangalagiri', 1)", (self.d_gnt,)).lastrowid)
            self.m_ten = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Tenali', 1)", (self.d_gnt,)).lastrowid)
            self.m_vja = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Vijayawada', 1)", (self.d_krs,)).lastrowid)
            self.tv1 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Nowluru', 1)", (self.m_mgl, self.d_gnt)).lastrowid)
            self.tv2 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Atmakuru', 1)", (self.m_mgl, self.d_gnt)).lastrowid)
            self.tv3 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Patamata', 1)", (self.m_vja, self.d_krs)).lastrowid)
            self.ar1 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Nowluru B.O', 16.43, 80.56, 1)", (self.d_gnt, self.m_mgl, self.tv1)).lastrowid)
            self.ar2 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Atmakuru B.O', 16.44, 80.58, 1)", (self.d_gnt, self.m_mgl, self.tv2)).lastrowid)
            self.ar3 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Patamata S.O', 16.49, 80.66, 1)", (self.d_krs, self.m_vja, self.tv3)).lastrowid)
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522503', ?, ?, ?)", (self.ar1, self.d_gnt, sid))
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522504', ?, ?, ?)", (self.ar2, self.d_gnt, sid))
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('520010', ?, ?, ?)", (self.ar3, self.d_krs, sid))
        db_mod.init_db()

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        self.water_id = depts["Water"]

        self.sh = auth_mod.redeem_invite_token(
            auth_mod.create_setup_invite("sh6@ap.gov.in", "State Head 6", role="state_head")["token"],
            "StrongSH6!2026",
        )
        self.sa_gnt = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(self.sh, email="sa.gnt6@ap.gov.in", full_name="SA Guntur 6", district_id=self.d_gnt)["token"],
            "StrongSA6!2026",
        )
        self.adm_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(self.sa_gnt, email="adm.mgl6@ap.gov.in", full_name="Admin MGL 6", mandal_id=self.m_mgl)["token"],
            "StrongAdm6!2026",
        )
        self.emp_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                self.adm_mgl,
                email="emp.mgl6@ap.gov.in",
                full_name="Emp MGL 6",
                department_id=self.water_id,
                town_village_ids=[self.tv1],
            )["token"],
            "StrongEmp6!2026",
        )
        self.cit = auth_mod.register("p6_cit", "Citizen Six", "CitPass6!2026", email="cit6@example.com")

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _submit_at(self, *, district_id: int, mandal_id: int, town_id: int, area_id: int, pincode: str, desc: str) -> dict:
        inc = comp_mod.submit_complaint(
            self.cit,
            self.water_id,
            desc,
            "Street 1",
            district_id=district_id,
            mandal_id=mandal_id,
            town_village_id=town_id,
            area_id=area_id,
            pincode=pincode,
        )
        return next(c for c in comp_mod.get_complaints(self.cit) if c["incident_id"] == inc)

    def test_01_district_and_mandal_ranking_metrics(self):
        c1 = self._submit_at(
            district_id=self.d_gnt, mandal_id=self.m_mgl, town_id=self.tv1, area_id=self.ar1, pincode="522503",
            desc="Severe main line leak in Nowluru lane",
        )
        c2 = self._submit_at(
            district_id=self.d_krs, mandal_id=self.m_vja, town_id=self.tv3, area_id=self.ar3, pincode="520010",
            desc="Water contamination near Patamata canal",
        )
        # Assign and resolve c1 within SLA; make c2 overdue
        comp_mod.assign_complaint(self.adm_mgl, c1["id"], self.emp_mgl["id"], remark="Assign")
        comp_mod.update_task_status(self.emp_mgl, c1["id"], "In Progress", "Repair work started at site")
        comp_mod.update_task_status(self.emp_mgl, c1["id"], "Resolved", "Main pipeline leak repaired and tested")

        future_now = datetime.now(timezone.utc) + timedelta(days=10)
        dist_rank = ov_mod.get_district_ranking_metrics(self.sh, now=future_now)
        by_name = {r["district"]: r for r in dist_rank}
        self.assertEqual(by_name["Guntur"]["total"], 1)
        self.assertEqual(by_name["Guntur"]["overdue"], 0)
        self.assertEqual(by_name["Guntur"]["sla_compliance_pct"], 100.0)
        self.assertEqual(by_name["Guntur"]["active_super_admins"], 1)
        # Tenali mandal has no admin yet
        self.assertEqual(by_name["Guntur"]["vacant_mandals"], 1)

        self.assertEqual(by_name["Krishna"]["total"], 1)
        self.assertEqual(by_name["Krishna"]["overdue"], 1)
        self.assertEqual(by_name["Krishna"]["active_super_admins"], 0)

        # Mandal ranking for sa_gnt must only include Guntur mandals
        gnt_mandals = ov_mod.get_mandal_ranking_metrics(self.sa_gnt, now=future_now)
        self.assertTrue(all(r["district"] == "Guntur" for r in gnt_mandals))
        self.assertIn("Mangalagiri", {r["mandal"] for r in gnt_mandals})
        self.assertNotIn("Vijayawada", {r["mandal"] for r in gnt_mandals})

        # State head sees all mandals
        all_mandals = ov_mod.get_mandal_ranking_metrics(self.sh, now=future_now)
        self.assertIn("Vijayawada", {r["mandal"] for r in all_mandals})

        # Employee & citizen cannot view admin oversight rankings
        with self.assertRaises(PermissionError):
            ov_mod.get_district_ranking_metrics(self.emp_mgl)
        with self.assertRaises(PermissionError):
            ov_mod.get_mandal_ranking_metrics(self.cit)

        # Keep reference to c2 unused warning clean
        self.assertEqual(c2["district_id"], self.d_krs)

    def test_02_public_transparency_by_area_suppression(self):
        # 5 complaints in Nowluru B.O -> visible; 2 complaints in Atmakuru B.O -> suppressed (<5)
        nowluru_descs = [
            "Burst drinking water pipe flooding main crossroad",
            "Contaminated muddy tap water coming from overhead tank",
            "Broken gate valve leaking continuously near school gate",
            "No municipal water supply in northern colony lanes for 4 days",
            "Open manhole cover next to drinking water borewell pump",
        ]
        for desc in nowluru_descs:
            self._submit_at(
                district_id=self.d_gnt, mandal_id=self.m_mgl, town_id=self.tv1, area_id=self.ar1, pincode="522503",
                desc=desc,
            )
        atmakuru_descs = [
            "Damaged street handpump handle near temple road",
            "Low water pressure in evening supply near market",
        ]
        for desc in atmakuru_descs:
            self._submit_at(
                district_id=self.d_gnt, mandal_id=self.m_mgl, town_id=self.tv2, area_id=self.ar2, pincode="522504",
                desc=desc,
            )

        res = ag_mod.get_public_transparency_by_area()
        self.assertEqual(res["total_complaints"], 7)
        self.assertEqual(res["suppressed_groups_count"], 1)
        self.assertEqual(len(res["visible_areas"]), 1)
        row = res["visible_areas"][0]
        self.assertEqual(row["area"], "Nowluru B.O")
        self.assertEqual(row["total"], 5)
        for pii_key in ("citizen_id", "full_name", "email", "mobile", "description", "landmark"):
            self.assertNotIn(pii_key, row)

    def test_03_apptest_renders_all_roles_and_public_without_error(self):
        self._submit_at(
            district_id=self.d_gnt, mandal_id=self.m_mgl, town_id=self.tv1, area_id=self.ar1, pincode="522503",
            desc="Water line leak in Nowluru street 4",
        )
        app_path = str(Path(__file__).resolve().parents[1] / "app.py")

        # Public view (logged out)
        at_pub = AppTest.from_file(app_path, default_timeout=25)
        at_pub.run()
        self.assertEqual(len(at_pub.exception), 0, f"Public AppTest error: {[e.message for e in at_pub.exception]}")

        # Logged-in views for all 5 roles
        for role_user in (self.cit, self.emp_mgl, self.adm_mgl, self.sa_gnt, self.sh):
            at = AppTest.from_file(app_path, default_timeout=25)
            at.session_state["user"] = role_user
            at.run()
            self.assertEqual(
                len(at.exception),
                0,
                f"Role {role_user['role']} AppTest error: {[e.message for e in at.exception]}",
            )


if __name__ == "__main__":
    unittest.main()
