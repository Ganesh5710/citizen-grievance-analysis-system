"""
tests/test_phase1_hierarchy.py
Verification suite for Master Spec Phase 1 (5-Tier Role Hierarchy & Jurisdiction Units):
  - state_head > super_admin (district) > admin (mandal/urban_body) > employee (villages) > user
  - Strict 1-tier downward creation & invite workflow (no skipping tiers, no cross-scope, domain allowlist)
  - Read-only enforcement on complaints for state_head; read-only config/ML for super_admin
  - District super_admin cross-mandal reassignment, mandatory-reason status override & soft-delete
  - Mandal village_coverage defaults (1/2/3), vacancy reporting, and upward deactivation cascade
  - Non-destructive 4-tier -> 5-tier migration preserving old rows + audit trail
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.locations as loc_mod
import core.ml_service as ml_svc
import core.oversight as ov_mod
import core.priority_rules as pr_mod
import core.sla as sla_mod


class TestPhase1MasterHierarchy(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "SMTP_MODE",
                "CGS_STAFF_EMAIL_DOMAINS",
                "SEED_ADMIN_EMAIL",
                "CGS_SUBMISSION_COOLDOWN_SECONDS",
            )
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase1_hierarchy_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase1.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        os.environ.pop("CGS_STAFF_EMAIL_DOMAINS", None)
        db_mod.init_db()

        # Build two districts (Guntur, Krishna), mandals (Mangalagiri, Tenali, Vijayawada),
        # towns/villages, and areas/pincodes inside SQLite
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            s_cur = conn.execute("INSERT INTO states (country_id, name, is_active) VALUES (1, 'Andhra Pradesh', 1)")
            self.state_id = int(s_cur.lastrowid)

            self.d_gnt = int(conn.execute(
                "INSERT INTO districts (state_id, name, is_active, allow_self_claim) VALUES (?, 'Guntur', 1, 0)",
                (self.state_id,),
            ).lastrowid)
            self.d_krs = int(conn.execute(
                "INSERT INTO districts (state_id, name, is_active, allow_self_claim) VALUES (?, 'Krishna', 1, 0)",
                (self.state_id,),
            ).lastrowid)

            self.m_mgl = int(conn.execute(
                "INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Mangalagiri', 1)",
                (self.d_gnt,),
            ).lastrowid)
            self.m_tnl = int(conn.execute(
                "INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Tenali', 1)",
                (self.d_gnt,),
            ).lastrowid)
            self.m_vja = int(conn.execute(
                "INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Vijayawada', 1)",
                (self.d_krs,),
            ).lastrowid)

            self.tv_mgl_1 = int(conn.execute(
                "INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Nowluru', 1)",
                (self.m_mgl, self.d_gnt),
            ).lastrowid)
            self.tv_mgl_2 = int(conn.execute(
                "INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Atmakuru', 1)",
                (self.m_mgl, self.d_gnt),
            ).lastrowid)
            self.tv_tnl_1 = int(conn.execute(
                "INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Angalakuduru', 1)",
                (self.m_tnl, self.d_gnt),
            ).lastrowid)
            self.tv_vja_1 = int(conn.execute(
                "INSERT INTO towns_villages (mandal_id, district_id, name, is_active) VALUES (?, ?, 'Patamata', 1)",
                (self.m_vja, self.d_krs),
            ).lastrowid)

            self.ar_mgl = int(conn.execute(
                "INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (?, ?, ?, 'Nowluru B.O', 16.43, 80.56, 1)",
                (self.d_gnt, self.m_mgl, self.tv_mgl_1),
            ).lastrowid)
            self.ar_tnl = int(conn.execute(
                "INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (?, ?, ?, 'Angalakuduru B.O', 16.25, 80.64, 1)",
                (self.d_gnt, self.m_tnl, self.tv_tnl_1),
            ).lastrowid)
            self.ar_vja = int(conn.execute(
                "INSERT INTO areas (district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (?, ?, ?, 'Patamata S.O', 16.49, 80.66, 1)",
                (self.d_krs, self.m_vja, self.tv_vja_1),
            ).lastrowid)
            conn.execute(
                "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522503', ?, ?, ?)",
                (self.ar_mgl, self.d_gnt, self.state_id),
            )
            conn.execute(
                "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522211', ?, ?, ?)",
                (self.ar_tnl, self.d_gnt, self.state_id),
            )
            conn.execute(
                "INSERT INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('520010', ?, ?, ?)",
                (self.ar_vja, self.d_krs, self.state_id),
            )
        # Re-run init_db to ensure jurisdiction_units sync includes freshly added test districts/mandals
        db_mod.init_db()

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        self.water_id = depts["Water"]
        self.roads_id = depts["Roads"]

        # Bootstrap first state_head without default passwords
        inv_sh = auth_mod.create_setup_invite("state.head@ap.gov.in", "State Head AP", role="state_head")
        self.state_head = auth_mod.redeem_invite_token(inv_sh["token"], "StateHead!2026")
        self.citizen = auth_mod.register("p1m_citizen", "Citizen Test", "Citizen!2026", email="cit@example.com")

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_01_strict_downward_invites_domain_allowlist_and_scope(self):
        # Enforce optional official email domain allowlist
        os.environ["CGS_STAFF_EMAIL_DOMAINS"] = "ap.gov.in"
        with self.assertRaises(ValueError):
            auth_mod.invite_staff_member(
                self.state_head,
                email="outsider@gmail.com",
                full_name="Bad Domain",
                employee_id="AP-SA-001",
                district_id=self.d_gnt,
            )

        # state_head cannot skip tier to invite admin or employee directly
        with self.assertRaises(PermissionError):
            auth_mod.invite_staff_member(
                self.state_head,
                email="skip@ap.gov.in",
                full_name="Skip Tier",
                role="admin",
                district_id=self.d_gnt,
                mandal_id=self.m_mgl,
            )

        # state_head invites District Super Admins for Guntur & Krishna
        inv_sa_gnt = auth_mod.invite_staff_member(
            self.state_head,
            email="sa.guntur@ap.gov.in",
            full_name="Guntur Super Admin",
            employee_id="AP-SA-GNT",
            district_id=self.d_gnt,
        )
        sa_gnt = auth_mod.redeem_invite_token(inv_sa_gnt["token"], "SuperGnt!2026")
        self.assertEqual(sa_gnt["role"], "super_admin")
        self.assertEqual(sa_gnt["district_id"], self.d_gnt)

        inv_sa_krs = auth_mod.invite_staff_member(
            self.state_head,
            email="sa.krishna@ap.gov.in",
            full_name="Krishna Super Admin",
            employee_id="AP-SA-KRS",
            district_id=self.d_krs,
        )
        sa_krs = auth_mod.redeem_invite_token(inv_sa_krs["token"], "SuperKrs!2026")

        # Guntur super_admin CANNOT invite Krishna mandal admin (cross-district) or employee (skip tier)
        with self.assertRaises(PermissionError):
            auth_mod.invite_staff_member(
                sa_gnt,
                email="adm.vja@ap.gov.in",
                full_name="Cross Dist Admin",
                district_id=self.d_krs,
                mandal_id=self.m_vja,
            )
        with self.assertRaises(PermissionError):
            auth_mod.invite_staff_member(
                sa_gnt,
                email="skip.emp@ap.gov.in",
                full_name="Skip To Emp",
                role="employee",
                department_id=self.water_id,
                district_id=self.d_gnt,
                mandal_id=self.m_mgl,
                town_village_ids=[self.tv_mgl_1],
            )

        # Guntur super_admin creates an urban_body & invites Mandal Admins in Guntur
        ub = loc_mod.create_urban_body_unit(sa_gnt, self.d_gnt, "Mangalagiri-Tadepalli MC")
        self.assertEqual(ub["unit_type"], "urban_body")

        inv_adm_mgl = auth_mod.invite_staff_member(
            sa_gnt,
            email="adm.mgl@ap.gov.in",
            full_name="Mangalagiri Admin",
            employee_id="AP-ADM-MGL",
            mandal_id=self.m_mgl,
        )
        adm_mgl = auth_mod.redeem_invite_token(inv_adm_mgl["token"], "AdminMgl!2026")
        self.assertEqual(adm_mgl["role"], "admin")
        self.assertEqual(adm_mgl["mandal_id"], self.m_mgl)

        inv_adm_tnl = auth_mod.invite_staff_member(
            sa_gnt,
            email="adm.tnl@ap.gov.in",
            full_name="Tenali Admin",
            employee_id="AP-ADM-TNL",
            mandal_id=self.m_tnl,
        )
        adm_tnl = auth_mod.redeem_invite_token(inv_adm_tnl["token"], "AdminTnl!2026")

        # Mangalagiri admin invites employee covering Nowluru + Atmakuru villages
        inv_emp = auth_mod.invite_staff_member(
            adm_mgl,
            email="emp.mgl@ap.gov.in",
            full_name="MGL Water Employee",
            employee_id="AP-EMP-MGL1",
            department_id=self.water_id,
            town_village_ids=[self.tv_mgl_1, self.tv_mgl_2],
        )
        emp_mgl = auth_mod.redeem_invite_token(inv_emp["token"], "EmpMgl!2026")
        self.assertEqual(emp_mgl["role"], "employee")
        self.assertEqual(set(emp_mgl["town_village_ids"]), {self.tv_mgl_1, self.tv_mgl_2})

        # Mangalagiri admin CANNOT invite employee for Tenali village (cross-mandal)
        with self.assertRaises(ValueError):
            auth_mod.invite_staff_member(
                adm_mgl,
                email="emp.bad@ap.gov.in",
                full_name="Bad Cross Village",
                department_id=self.water_id,
                town_village_ids=[self.tv_tnl_1],
            )
        # Emp cannot invite anyone
        with self.assertRaises(PermissionError):
            auth_mod.invite_staff_member(
                emp_mgl, email="nope@ap.gov.in", full_name="Nope"
            )
        # Cannot deactivate self or last active state_head
        with self.assertRaises(ValueError):
            auth_mod.set_user_active(self.state_head, self.state_head["id"], False)
        with self.assertRaises(ValueError):
            auth_mod.change_user_role(self.state_head, self.state_head["id"], "super_admin")
        # super_admin cannot deactivate peer district super_admin
        with self.assertRaises(PermissionError):
            auth_mod.set_user_active(sa_gnt, sa_krs["id"], False)

        # Keep linters satisfied with unused vars if needed
        self.assertIsNotNone(adm_tnl["id"])

    def test_02_complaint_scopes_readonly_statehead_and_cross_mandal_superadmin(self):
        inv_sa_gnt = auth_mod.invite_staff_member(
            self.state_head, email="sa.g@ap.gov.in", full_name="SA G", district_id=self.d_gnt
        )
        sa_gnt = auth_mod.redeem_invite_token(inv_sa_gnt["token"], "SuperGnt!2026")
        inv_sa_krs = auth_mod.invite_staff_member(
            self.state_head, email="sa.k@ap.gov.in", full_name="SA K", district_id=self.d_krs
        )
        sa_krs = auth_mod.redeem_invite_token(inv_sa_krs["token"], "SuperKrs!2026")

        inv_adm_mgl = auth_mod.invite_staff_member(
            sa_gnt, email="am@ap.gov.in", full_name="Adm M", mandal_id=self.m_mgl
        )
        adm_mgl = auth_mod.redeem_invite_token(inv_adm_mgl["token"], "AdminM!2026")
        inv_adm_tnl = auth_mod.invite_staff_member(
            sa_gnt, email="at@ap.gov.in", full_name="Adm T", mandal_id=self.m_tnl
        )
        adm_tnl = auth_mod.redeem_invite_token(inv_adm_tnl["token"], "AdminT!2026")

        emp_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                adm_mgl,
                email="em@ap.gov.in",
                full_name="Emp M",
                department_id=self.water_id,
                town_village_ids=[self.tv_mgl_1],
            )["token"],
            "EmpM!2026",
        )
        emp_tnl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                adm_tnl,
                email="et@ap.gov.in",
                full_name="Emp T",
                department_id=self.water_id,
                town_village_ids=[self.tv_tnl_1],
            )["token"],
            "EmpT!2026",
        )

        # Citizens file in Mangalagiri (Guntur), Tenali (Guntur), and Patamata (Krishna)
        inc_mgl = comp_mod.submit_complaint(
            self.citizen, self.water_id, "Mangalagiri water main burst 4 days", "Nowluru",
            pincode="522503", area_id=self.ar_mgl,
        )
        inc_tnl = comp_mod.submit_complaint(
            self.citizen, self.water_id, "Tenali drinking pipe broken 2 days", "Tenali",
            pincode="522211", area_id=self.ar_tnl,
        )
        inc_vja = comp_mod.submit_complaint(
            self.citizen, self.water_id, "Vijayawada Patamata valve leak 3 days", "Patamata",
            pincode="520010", area_id=self.ar_vja,
        )

        all_sh = {c["incident_id"]: c for c in comp_mod.get_complaints(self.state_head)}
        self.assertEqual(set(all_sh.keys()), {inc_mgl, inc_tnl, inc_vja})
        c_mgl = all_sh[inc_mgl]
        c_tnl = all_sh[inc_tnl]
        c_vja = all_sh[inc_vja]

        # state_head is STRICTLY READ-ONLY on complaints (cannot assign, update, override, delete)
        with self.assertRaises(PermissionError):
            comp_mod.assign_task(self.state_head, c_mgl["id"], emp_mgl["id"])
        with self.assertRaises(PermissionError):
            comp_mod.update_complaint(self.state_head, c_mgl["id"], new_status="In Progress")
        with self.assertRaises(PermissionError):
            comp_mod.delete_complaint(self.state_head, c_mgl["id"], "State head cannot delete")

        # Guntur super_admin sees Guntur only (both Mangalagiri & Tenali), blocked from Krishna
        gnt_ids = {c["incident_id"] for c in comp_mod.get_complaints(sa_gnt)}
        self.assertEqual(gnt_ids, {inc_mgl, inc_tnl})
        with self.assertRaises(PermissionError):
            comp_mod.get_complaint_detail(sa_gnt, c_vja["id"])
        with self.assertRaises(PermissionError):
            comp_mod.delete_complaint(sa_gnt, c_vja["id"], "Cross district blocked")

        # super_admin can READ policies/ML/SLA, CANNOT modify them
        self.assertIsInstance(ml_svc.list_ml_models(sa_gnt), list)
        with self.assertRaises(PermissionError):
            dept_mod.create_department(sa_gnt, "BlockedDept", "Not allowed")
        with self.assertRaises(PermissionError):
            sla_mod.update_sla_policy(sa_gnt, self.water_id, "High", 8)
        with self.assertRaises(PermissionError):
            pr_mod.save_priority_rules(sa_gnt, {"default": {"medium_min_hours": 12, "high_min_hours": 72}})
        with self.assertRaises(PermissionError):
            ml_svc.retrain_ml_models(sa_gnt)

        # state_head CAN manage global SLA & departments
        custom_d = dept_mod.create_department(self.state_head, "Parks", "Parks & public gardens")
        self.assertEqual(custom_d["name"], "Parks")
        sla_mod.update_sla_policy(self.state_head, self.water_id, "High", 6)

        # Mandal admin is isolated strictly to its own mandal
        mgl_ids = {c["incident_id"] for c in comp_mod.get_complaints(adm_mgl)}
        self.assertEqual(mgl_ids, {inc_mgl})
        with self.assertRaises(PermissionError):
            comp_mod.get_complaint_detail(adm_mgl, c_tnl["id"])
        with self.assertRaises(ValueError):
            comp_mod.assign_task(adm_mgl, c_mgl["id"], emp_tnl["id"])

        # District super_admin CAN reassign across mandals inside its district
        reassigned = comp_mod.assign_task(
            sa_gnt, c_mgl["id"], emp_tnl["id"], reason="Cross-mandal surge backup"
        )
        self.assertEqual(reassigned["assigned_to"], emp_tnl["id"])

        # Super Admin overrides status WITH mandatory reason (>=5 chars)
        with self.assertRaises(ValueError):
            comp_mod.override_complaint_status(sa_gnt, c_mgl["id"], "In Progress", "no")
        overridden = comp_mod.override_complaint_status(
            sa_gnt, c_mgl["id"], "In Progress", "Escalated field team deployed immediately"
        )
        self.assertEqual(overridden["status"], "In Progress")

        # Soft-delete inside own district requires >=5 char reason
        with self.assertRaises(ValueError):
            comp_mod.delete_complaint(sa_gnt, c_tnl["id"], "bad")
        comp_mod.delete_complaint(sa_gnt, c_tnl["id"], "Duplicate test cleanup inside district")
        self.assertNotIn(inc_tnl, {c["incident_id"] for c in comp_mod.get_complaints(sa_gnt)})

        # Avoid unused warning on sa_krs
        self.assertEqual(sa_krs["district_id"], self.d_krs)

    def test_03_village_coverage_vacancies_and_upward_deactivation_cascade(self):
        sa_gnt = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                self.state_head, email="sa.cov@ap.gov.in", full_name="SA Cov", district_id=self.d_gnt
            )["token"],
            "SuperCov!2026",
        )
        adm_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                sa_gnt, email="adm.cov@ap.gov.in", full_name="Adm Cov", mandal_id=self.m_mgl
            )["token"],
            "AdmCov!2026",
        )
        emp_mgl = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(
                adm_mgl,
                email="emp.cov@ap.gov.in",
                full_name="Emp Cov",
                department_id=self.water_id,
                town_village_ids=[self.tv_mgl_1],
            )["token"],
            "EmpCov!2026",
        )

        # Configure village coverage sizes (small=1, medium=2, large=3 defaults)
        with self.assertRaises(PermissionError):
            loc_mod.set_village_coverage(sa_gnt, self.tv_mgl_1, "large")
        with self.assertRaises(PermissionError):
            loc_mod.set_village_coverage(adm_mgl, self.tv_tnl_1, "large")

        vc = loc_mod.set_village_coverage(adm_mgl, self.tv_mgl_1, "large")
        self.assertEqual(vc["target_employees"], 3)
        cov_rows = loc_mod.get_mandal_village_coverage(adm_mgl)
        nowluru = next(r for r in cov_rows if r["town_village_id"] == self.tv_mgl_1)
        self.assertEqual(nowluru["assigned_count"], 1)
        self.assertEqual(nowluru["vacancy_gap"], 2)

        # Staff vacancies reflect Krishna lacking super_admin & Tenali lacking admin & Nowluru understaffed
        vacs = auth_mod.get_staff_vacancies(self.state_head)
        self.assertTrue(any(v["district_id"] == self.d_krs for v in vacs["vacant_districts"]))
        self.assertTrue(any(v["mandal_id"] == self.m_tnl for v in vacs["vacant_mandals"]))
        self.assertTrue(any(v["town_village_id"] == self.tv_mgl_1 for v in vacs["understaffed_villages"]))

        # Assign complaint to emp_mgl, then deactivate emp_mgl -> returns to Awaiting Assignment & notifies adm_mgl
        inc = comp_mod.submit_complaint(
            self.citizen, self.water_id, "Pipeline break near school gate", "Nowluru",
            pincode="522503", area_id=self.ar_mgl,
        )
        c_row = next(c for c in comp_mod.get_complaints(adm_mgl) if c["incident_id"] == inc)
        comp_mod.assign_task(adm_mgl, c_row["id"], emp_mgl["id"], instructions="Fix pipeline")

        auth_mod.set_user_active(adm_mgl, emp_mgl["id"], False)
        after_emp_deact = comp_mod.get_complaint_detail(adm_mgl, c_row["id"])
        self.assertEqual(after_emp_deact["status"], "Awaiting Assignment")
        self.assertIsNone(after_emp_deact["assigned_to"])

        with closing(db_mod.get_connection()) as conn:
            adm_notifs = conn.execute(
                "SELECT title, message FROM notifications WHERE user_id = ?",
                (adm_mgl["id"],),
            ).fetchall()
        self.assertTrue(any("Vacancy" in n["title"] for n in adm_notifs))

        # Reassign complaint via sa_gnt or inspect upward cascade when adm_mgl is deactivated -> notifies sa_gnt
        auth_mod.set_user_active(sa_gnt, adm_mgl["id"], False)
        sa_notifs = ov_mod.get_super_admin_notifications(sa_gnt, unread_only=False)
        self.assertTrue(any("Mandal Admin Vacancy" in n["title"] for n in sa_notifs))

        # Vacancy fallback: if district super_admin is also vacant, deactivating super_admin alerts state_head
        auth_mod.set_user_active(self.state_head, sa_gnt["id"], False)
        sh_notifs = ov_mod.get_super_admin_notifications(self.state_head, unread_only=False)
        self.assertTrue(any("District Super Admin Vacancy" in n["title"] for n in sh_notifs))

        audits = auth_mod.get_audit_logs(self.state_head, limit=20)
        self.assertTrue(any(a["action"] == "USER_ACTIVE_CHANGED" for a in audits))

    def test_04_non_destructive_legacy_4_tier_migration_and_apptest(self):
        # Create a legacy 4-tier database where old 'superadmin' is global (district_id=None)
        mig_path = os.path.join(self._tmp_dir, "legacy_4tier.db")
        conn = sqlite3.connect(mig_path)
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user','employee','admin','super_admin')),
                department_id INTEGER,
                district_id INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now'))
            );
            INSERT INTO users (username, full_name, password_hash, salt, role, district_id, is_active)
            VALUES ('legacy_sa', 'Legacy SuperAdmin', 'h1', 's1', 'super_admin', NULL, 1),
                   ('legacy_adm', 'Legacy Admin', 'h2', 's2', 'admin', NULL, 1),
                   ('legacy_cit', 'Legacy Citizen', 'h3', 's3', 'user', NULL, 1);
            """
        )
        conn.commit()
        conn.close()

        os.environ["CGS_DB_PATH"] = mig_path
        db_mod.init_db()

        with closing(db_mod.get_connection()) as c2:
            sa_row = c2.execute("SELECT role, needs_jurisdiction FROM users WHERE username = 'legacy_sa'").fetchone()
            adm_row = c2.execute("SELECT role, needs_jurisdiction FROM users WHERE username = 'legacy_adm'").fetchone()
            cit_row = c2.execute("SELECT role FROM users WHERE username = 'legacy_cit'").fetchone()
            mig_audit = c2.execute("SELECT actor, new_value FROM audit_logs WHERE action = 'MIGRATE_ROLE_5_TIER'").fetchall()

        self.assertEqual(sa_row["role"], "state_head")
        self.assertEqual(adm_row["role"], "admin")
        self.assertEqual(adm_row["needs_jurisdiction"], 1)
        self.assertEqual(cit_row["role"], "user")
        self.assertTrue(any(r["actor"] == "system" and r["new_value"] == "state_head" for r in mig_audit))

        # Smoke test AppTest for state_head on main DB
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase1.db")
        at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=25)
        at.session_state["user"] = self.state_head
        at.run()
        self.assertEqual(len(at.exception), 0, f"state_head AppTest failed: {[e.message for e in at.exception]}")


if __name__ == "__main__":
    unittest.main()
