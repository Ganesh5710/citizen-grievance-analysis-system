"""
tests/test_phase4_workflow_gaps.py
Verification suite for Master Spec Phase 4:
  - Image storage backends (STORAGE_BACKEND=db and gcs -> db graceful fallback)
  - Cross-village employee suggestion inside mandal (`suggest_employees_ranked`)
  - SLA Pause/Resume (excludes paused time, shifts due_at, blocks breach during pause) & is_near_breach
  - 4-tier vacancy-skipping escalation chain (4h unassigned & L1/L2/L3 SLA breaches)
  - Bulk assign & bulk close operations
  - Citizen Appeals (submit once on Closed ticket, district super_admin decide/reopen/reject)
"""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta
from io import BytesIO
import os
import shutil
import tempfile
import unittest

from PIL import Image

import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.images as img_mod
import core.oversight as ov_mod
import core.sla as sla_mod


class _FakeUpload:
    def __init__(self, name: str, data: bytes):
        self.name = name
        self._data = data

    def getvalue(self) -> bytes:
        return self._data

    def read(self) -> bytes:
        return self._data


def _make_png_bytes(color=(30, 144, 255)) -> bytes:
    im = Image.new("RGB", (64, 64), color)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class TestPhase4WorkflowGaps(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("CGS_DB_PATH", "CGS_UPLOADS_DIR", "STORAGE_BACKEND", "SMTP_MODE", "CGS_SUBMISSION_COOLDOWN_SECONDS")
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase4_wf_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase4.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["STORAGE_BACKEND"] = "local"
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        db_mod.init_db()

        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            sid = int(conn.execute("INSERT INTO states (country_id, name, is_active) VALUES (1, 'Andhra Pradesh', 1)").lastrowid)
            self.d_gnt = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Guntur', 1)", (sid,)).lastrowid)
            self.d_krs = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Krishna', 1)", (sid,)).lastrowid)
            self.m_mgl = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Mangalagiri', 1)", (self.d_gnt,)).lastrowid)
            self.m_vja = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Vijayawada', 1)", (self.d_krs,)).lastrowid)
            self.tv1 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Nowluru', 1)", (self.m_mgl, self.d_gnt)).lastrowid)
            self.tv2 = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Atmakuru', 1)", (self.m_mgl, self.d_gnt)).lastrowid)
            self.tv_v = int(conn.execute("INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Patamata', 1)", (self.m_vja, self.d_krs)).lastrowid)
            self.ar1 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Nowluru B.O', 16.43, 80.56, 1)", (self.d_gnt, self.m_mgl, self.tv1)).lastrowid)
            self.ar2 = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Atmakuru B.O', 16.44, 80.58, 1)", (self.d_gnt, self.m_mgl, self.tv2)).lastrowid)
            self.ar_v = int(conn.execute("INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (?, ?, ?, 'Patamata S.O', 16.49, 80.66, 1)", (self.d_krs, self.m_vja, self.tv_v)).lastrowid)
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522503', ?, ?, ?)", (self.ar1, self.d_gnt, sid))
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522504', ?, ?, ?)", (self.ar2, self.d_gnt, sid))
            conn.execute("INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('520010', ?, ?, ?)", (self.ar_v, self.d_krs, sid))
        db_mod.init_db()

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        self.water_id = depts["Water"]

        self.sh = auth_mod.redeem_invite_token(
            auth_mod.create_setup_invite("sh4@ap.gov.in", "State Head 4", role="state_head")["token"],
            "StrongSH4!2026",
        )
        self.sa_gnt = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(self.sh, email="sa.gnt4@ap.gov.in", full_name="SA Guntur 4", district_id=self.d_gnt)["token"],
            "StrongSA4!2026",
        )
        self.sa_krs = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(self.sh, email="sa.krs4@ap.gov.in", full_name="SA Krishna 4", district_id=self.d_krs)["token"],
            "StrongSAK4!2026",
        )
        self.adm_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(self.sa_gnt, email="adm.mgl4@ap.gov.in", full_name="Admin MGL 4", mandal_id=self.m_mgl)["token"],
            "StrongAdm4!2026",
        )
        # Employee covers Atmakuru (tv2) only
        self.emp_tv2 = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                self.adm_mgl,
                email="emp.tv2@ap.gov.in",
                full_name="Emp Atmakuru",
                department_id=self.water_id,
                town_village_ids=[self.tv2],
            )["token"],
            "StrongEmp4!2026",
        )
        self.cit = auth_mod.register("p4_cit", "Citizen Four", "CitPass4!2026", email="cit4@example.com")

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_01_db_and_gcs_fallback_image_storage_backends(self):
        os.environ["STORAGE_BACKEND"] = "db"
        png = _make_png_bytes((200, 60, 40))
        inc_db = comp_mod.submit_complaint(
            self.cit,
            self.water_id,
            "Water valve leaking onto street for 2 days",
            "Nowluru",
            files=[_FakeUpload("leak.png", png)],
            pincode="522503",
            area_id=self.ar1,
        )
        c_db = next(c for c in comp_mod.get_complaints(self.cit) if c["incident_id"] == inc_db)
        imgs_db = img_mod.get_images(self.cit, c_db["id"])
        self.assertEqual(len(imgs_db), 1)
        self.assertEqual(imgs_db[0]["storage_backend"], "db")
        self.assertGreater(len(imgs_db[0]["data"]), 50)
        # No local file created in uploads/<id>
        self.assertFalse((img_mod.get_uploads_dir() / str(c_db["id"])).exists())

        # GCS without credentials/bucket safely falls back to DB bytes without crashing
        os.environ["STORAGE_BACKEND"] = "gcs"
        inc_gcs = comp_mod.submit_complaint(
            self.cit,
            self.water_id,
            "Broken drain slab near school corner 3 days",
            "Nowluru",
            files=[_FakeUpload("drain.png", png)],
            pincode="522503",
            area_id=self.ar1,
        )
        c_gcs = next(c for c in comp_mod.get_complaints(self.cit) if c["incident_id"] == inc_gcs)
        imgs_gcs = img_mod.get_images(self.cit, c_gcs["id"])
        self.assertEqual(len(imgs_gcs), 1)
        self.assertEqual(imgs_gcs[0]["storage_backend"], "db")
        self.assertGreater(len(imgs_gcs[0]["data"]), 50)

    def test_02_cross_village_ranking_and_bulk_assign_close(self):
        # Ticket is in Nowluru (tv1), while emp_tv2 covers Atmakuru (tv2) in same mandal -> ranked as cross_village
        inc1 = comp_mod.submit_complaint(
            self.cit, self.water_id, "Pipeline pressure very low in Nowluru 3 days", "Nowluru",
            pincode="522503", area_id=self.ar1,
        )
        inc2 = comp_mod.submit_complaint(
            self.cit, self.water_id, "Street tap damaged in Atmakuru 4 days", "Atmakuru",
            pincode="522504", area_id=self.ar2,
        )
        comps = {c["incident_id"]: c for c in comp_mod.get_complaints(self.adm_mgl)}
        c1, c2 = comps[inc1], comps[inc2]

        ranked_tv1 = comp_mod.suggest_employees_ranked(self.adm_mgl, c1["id"])
        self.assertEqual(len(ranked_tv1), 1)
        self.assertTrue(ranked_tv1[0]["cross_village"])

        ranked_tv2 = comp_mod.suggest_employees_ranked(self.adm_mgl, c2["id"])
        self.assertEqual(len(ranked_tv2), 1)
        self.assertFalse(ranked_tv2[0]["cross_village"])
        self.assertTrue(ranked_tv2[0]["same_village"])

        # Bulk assign both to emp_tv2, then bulk close both
        b_assign = comp_mod.bulk_assign_complaints(
            self.adm_mgl, [c1["id"], c2["id"]], self.emp_tv2["id"], reason="Batched field visit"
        )
        self.assertEqual(set(b_assign["assigned"]), {c1["id"], c2["id"]})
        self.assertEqual(b_assign["errors"], [])

        with self.assertRaises(ValueError):
            comp_mod.bulk_close_complaints(self.adm_mgl, [c1["id"], c2["id"]], "short")

        b_close = comp_mod.bulk_close_complaints(
            self.adm_mgl, [c1["id"], c2["id"]], "Consolidated field verification completed successfully"
        )
        self.assertEqual(set(b_close["closed"]), {c1["id"], c2["id"]})

    def test_03_sla_pause_resume_and_4_tier_vacancy_skipping_escalation(self):
        # Set High SLA to 10h
        sla_mod.update_sla_policy(self.sh, self.water_id, "High", 10)
        inc = comp_mod.submit_complaint(
            self.cit, self.water_id, "Major water pipe burst since 1 week", "Nowluru",
            pincode="522503", area_id=self.ar1,
        )
        c = next(x for x in comp_mod.get_complaints(self.adm_mgl) if x["incident_id"] == inc)
        t_created = sla_mod.parse_utc(c["created_at"])
        t_orig_due = sla_mod.parse_utc(c["due_at"])

        # Near breach check when 2 hours before due_at (< 4h AND < 25%)
        c_near = comp_mod.get_complaint_detail(self.adm_mgl, c["id"], now=t_orig_due - timedelta(hours=2))
        self.assertTrue(c_near["is_near_breach"])

        # Pause SLA for 6 hours -> status becomes Paused; escalation check at original due + 2h does NOT escalate
        comp_mod.assign_task(self.adm_mgl, c["id"], self.emp_tv2["id"])
        with self.assertRaises(ValueError):
            comp_mod.pause_complaint_sla(self.adm_mgl, c["id"], "no", now=t_created + timedelta(hours=2))
        paused = comp_mod.pause_complaint_sla(
            self.adm_mgl, c["id"], "Awaiting road cutting permit from PWD", now=t_created + timedelta(hours=2)
        )
        self.assertEqual(paused["status"], "Paused")

        esc_paused = sla_mod.run_escalation_check(now=t_orig_due + timedelta(hours=2))
        self.assertEqual(esc_paused["escalated_to_1"], 0)

        # Resume after 6 hours -> restores pre-pause status ('Assigned') & shifts due_at +6h
        resumed = comp_mod.resume_complaint_sla(
            self.adm_mgl, c["id"], "PWD permit approved", now=t_created + timedelta(hours=8)
        )
        self.assertEqual(resumed["status"], "Assigned")
        self.assertEqual(resumed["total_paused_seconds"], 6 * 3600)
        self.assertEqual(sla_mod.parse_utc(resumed["due_at"]), t_orig_due + timedelta(hours=6))

        # Vacancy skipping escalation: deactivate mandal admin AND district super_admin -> Level 1 skips right to state_head!
        auth_mod.set_user_active(self.sa_gnt, self.adm_mgl["id"], False)
        auth_mod.set_user_active(self.sh, self.sa_gnt["id"], False)

        # 50h past shifted due_at triggers escalation directly notifying active state_head
        shifted_due = sla_mod.parse_utc(resumed["due_at"])
        esc_vac = sla_mod.run_escalation_check(now=shifted_due + timedelta(hours=50))
        self.assertGreaterEqual(esc_vac["escalated_to_3"], 1)
        sh_notifs = ov_mod.get_super_admin_notifications(self.sh, unread_only=False)
        self.assertTrue(any(f"#{inc}" in (n.get("incident_id") or "") or f"#{inc}" in n["title"] for n in sh_notifs))

        # 4h unassigned vacancy skipping on Krishna (no krishna complaint yet -> test Guntur unassigned with vacant sa_gnt)
        inc_un = comp_mod.submit_complaint(
            self.cit, self.water_id, "Drainage overflow unassigned test 3 days", "Nowluru",
            pincode="522503", area_id=self.ar1,
        )
        c_un = next(x for x in comp_mod.get_complaints(self.sh) if x["incident_id"] == inc_un)
        ov_mod.run_unassigned_escalation_check(
            now=sla_mod.parse_utc(c_un["created_at"]) + timedelta(hours=5),
            threshold_hours=4.0,
        )
        with closing(db_mod.get_connection()) as conn:
            notes = conn.execute(
                "SELECT new_value FROM complaint_updates WHERE complaint_id = ? AND field_name = 'unassigned_escalation'",
                (c_un["id"],),
            ).fetchall()
        self.assertTrue(any("state_head" in r["new_value"] for r in notes))

    def test_04_citizen_appeal_closed_ticket_and_district_superadmin_decision(self):
        inc = comp_mod.submit_complaint(
            self.cit, self.water_id, "Water tank pipe rusting near park 4 days", "Atmakuru",
            pincode="522504", area_id=self.ar2,
        )
        c = next(x for x in comp_mod.get_complaints(self.adm_mgl) if x["incident_id"] == inc)

        # Cannot appeal an open complaint
        with self.assertRaises(ValueError):
            comp_mod.submit_complaint_appeal(self.cit, c["id"], "Appeal too early should fail")

        # Close complaint cleanly via admin
        comp_mod.update_complaint(
            self.adm_mgl,
            c["id"],
            new_status="Closed",
            remark="Marked resolved and closed after inspection",
            override_reason="Marked resolved and closed after inspection",
        )

        # Citizen appeals Closed ticket -> Pending appeal sent to District Super Admin
        ap = comp_mod.submit_complaint_appeal(
            self.cit, c["id"], "Pipe is still dripping water continuously outside house"
        )
        self.assertEqual(ap["status"], "Pending")

        # Duplicate appeal rejected
        with self.assertRaises(ValueError):
            comp_mod.submit_complaint_appeal(self.cit, c["id"], "Second appeal must be rejected cleanly")

        # Mandal admin and cross-district super_admin CANNOT decide appeal
        with self.assertRaises(PermissionError):
            comp_mod.decide_complaint_appeal(self.adm_mgl, ap["id"], "Rejected", "Mandal admin blocked")
        with self.assertRaises(PermissionError):
            comp_mod.decide_complaint_appeal(self.sa_krs, ap["id"], "Rejected", "Cross district blocked")

        # District Super Admin (Guntur) upholds & reopens ticket cleanly
        ap_list = comp_mod.get_appeals_for_district(self.sa_gnt, status_filter="Pending")
        self.assertTrue(any(a["id"] == ap["id"] for a in ap_list))

        decided = comp_mod.decide_complaint_appeal(
            self.sa_gnt, ap["id"], "Upheld_Reopened", "Verified leak persists; reopening for urgent repair"
        )
        self.assertEqual(decided["status"], "Upheld_Reopened")

        reopened = comp_mod.get_complaint_detail(self.cit, c["id"])
        self.assertEqual(reopened["status"], "Reopened")
        self.assertIsNone(reopened["assigned_to"])


if __name__ == "__main__":
    unittest.main()
