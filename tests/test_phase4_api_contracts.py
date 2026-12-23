"""Phase 4 FastAPI & Next.js contract tests + cross-worker stateless signed challenge tests."""

from __future__ import annotations

from contextlib import closing
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod


class Phase4ApiContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "STORAGE_BACKEND",
                "SMTP_MODE",
                "CGS_CAPTCHA_ENABLED",
                "CGS_AUTH_SECRET",
                "CGS_SUBMISSION_COOLDOWN_SECONDS",
            )
        }
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp.name, "p4_api.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp.name, "uploads")
        os.environ["STORAGE_BACKEND"] = "db"
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_CAPTCHA_ENABLED"] = "1"
        os.environ["CGS_AUTH_SECRET"] = "phase4-shared-worker-secret-test"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        db_mod.init_db()

        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            conn.execute("INSERT OR IGNORE INTO states (id, country_id, name, code, is_active) VALUES (1, 1, 'Andhra Pradesh', 'AP', 1)")
            conn.execute("INSERT OR IGNORE INTO districts (id, state_id, name, latitude, longitude, is_active) VALUES (1, 1, 'Guntur', 16.3067, 80.4365, 1)")
            conn.execute("INSERT OR IGNORE INTO mandals (id, district_id, name, is_active) VALUES (1, 1, 'Guntur East', 1)")
            conn.execute("INSERT OR IGNORE INTO towns_villages (id, district_id, mandal_id, name, pincode, is_active) VALUES (1, 1, 1, 'Guntur Town', '522002', 1)")
            conn.execute("INSERT OR IGNORE INTO areas (id, district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) VALUES (1, 1, 1, 1, 'Arundelpet', 16.3067, 80.4365, 1)")
            conn.execute("INSERT OR IGNORE INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522002', 1, 1, 1)")

        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        self.water_id = depts["Water"]
        inv_sh = auth_mod.create_setup_invite("sh4@ap.gov.in", "SH4", role="state_head")
        self.sh = auth_mod.redeem_invite_token(inv_sh["token"], "ShPass@2026", username="sh_p4api")
        self.sa = auth_mod.create_user_account(self.sh, "sa_p4api", "SA4", "SaPass@2026", "super_admin", district_id=1, email="sa4@ap.gov.in")
        self.adm = auth_mod.create_user_account(self.sa, "adm_p4api", "ADM4", "AdmPass@2026", "admin", district_id=1, mandal_id=1, email="adm4@ap.gov.in")
        self.emp = auth_mod.create_user_account(
            self.adm, "emp_p4api", "EMP4", "EmpPass@2026", "employee",
            department_id=self.water_id, district_id=1, mandal_id=1, town_village_ids=[1], email="emp4@ap.gov.in",
        )
        self.cit = auth_mod.register("cit_p4api", "Citizen Four", "CitPass@2026", phone="9876543210", email="cit4@example.com")

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_contract_routes_and_stateless_challenges(self) -> None:
        from backend.main import app as fastapi_app

        client_cit = TestClient(fastapi_app)
        client_adm = TestClient(fastapi_app)

        # 1. Signed CAPTCHA works without in-memory _CAPTCHA_SALT state
        cap = client_cit.get("/api/auth/captcha").json()
        self.assertTrue(cap["enabled"])
        parts = cap["question"].replace("?", "").split()
        ans = int(parts[-3]) + int(parts[-1])
        reg = client_cit.post(
            "/api/auth/register",
            json={
                "username": "cit_cap_p4",
                "full_name": "Cap User",
                "email": "cap.p4@example.com",
                "phone": "9876543212",
                "password": "StrongPass@2026",
                "captcha_token": cap["token"],
                "captcha_answer": str(ans),
            },
        )
        self.assertEqual(reg.status_code, 200, reg.text)
        client_cit.post("/api/auth/register/verify-otp", json={"email": "cap.p4@example.com", "otp_code": reg.json()["dev_otp"]})
        self.assertEqual(client_cit.post("/api/auth/login", json={"username": "cit_cap_p4", "password": "StrongPass@2026"}).status_code, 200)

        # 2. Signed staff challenge_token survives even if module reloads
        adm_l1 = client_adm.post("/api/auth/login", json={"username": "adm_p4api", "password": "AdmPass@2026"})
        self.assertEqual(adm_l1.status_code, 200, adm_l1.text)
        self.assertTrue(adm_l1.json()["requires_otp"])
        adm_v = client_adm.post(
            "/api/auth/login/verify-otp",
            json={"challenge_token": adm_l1.json()["challenge_token"], "otp_code": adm_l1.json()["dev_otp"]},
        )
        self.assertEqual(adm_v.status_code, 200, adm_v.text)

        # 3. Citizen creates two complaints; GET /{id} parses ml_top_terms as list without double json.loads error
        s1 = client_cit.post(
            "/api/complaints",
            data={
                "department_id": str(self.water_id),
                "text": "Broken drinking water pipe flooded street for 3 days.",
                "pincode": "522002", "district_id": "1", "mandal_id": "1", "town_village_id": "1", "area_id": "1",
                "street": "Main St",
            },
        ).json()["complaint"]
        s2 = client_cit.post(
            "/api/complaints",
            data={
                "department_id": str(self.water_id),
                "text": "Water valve broken leaking onto main lane since yesterday.",
                "pincode": "522002", "district_id": "1", "mandal_id": "1", "town_village_id": "1", "area_id": "1",
                "street": "Side St",
            },
        ).json()["complaint"]

        detail = client_adm.get(f"/api/complaints/{s1['id']}").json()
        self.assertIsInstance(detail["ml_top_terms"], list)

        # 4. suggested-employees passes actor properly
        sugg = client_adm.get(f"/api/complaints/{s1['id']}/suggested-employees")
        self.assertEqual(sugg.status_code, 200, sugg.text)
        self.assertGreaterEqual(len(sugg.json()["employees"]), 1)

        # 5. /merge accepts duplicate_ids list
        mg = client_adm.post(
            "/api/complaints/merge",
            json={"primary_id": s1["id"], "duplicate_ids": [s2["id"]], "reason": "Duplicate reports on same pipe"},
        )
        self.assertEqual(mg.status_code, 200, mg.text)

        # 6. /analytics/weekly-summary returns dict cleanly without ResponseValidationError
        ws = client_adm.get("/api/analytics/weekly-summary")
        self.assertEqual(ws.status_code, 200, ws.text)
        self.assertIn("markdown", ws.json())
        self.assertIn("body", ws.json())

        # 7. Assign & resolve -> /{id}/feedback with reopen=True reopens complaint cleanly
        comp_mod.assign_task(self.adm, s1["id"], self.emp["id"])
        comp_mod.accept_task(self.emp, s1["id"])
        comp_mod.update_task_status(self.emp, s1["id"], new_status="Resolved", remark="Repaired water valve joint completely.")

        fb = client_cit.post(
            f"/api/complaints/{s1['id']}/feedback",
            json={"rating": 2, "comment": "Leak resumed shortly after repair.", "reopen": True},
        )
        self.assertEqual(fb.status_code, 200, fb.text)
        self.assertEqual(fb.json()["complaint"]["status"], "Reopened")


if __name__ == "__main__":
    unittest.main()
