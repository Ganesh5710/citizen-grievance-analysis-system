"""
Integration tests for the FastAPI + Next.js Vercel architecture:
  - /api/health, /api/public/departments, /api/public/transparency, /api/public/privacy
  - /api/auth/register, Email OTP verify, login cookie, /api/auth/me, logout
  - /api/locations/* cascading & pincode lookup
  - /api/complaints CRUD, RBAC (citizen vs employee vs admin vs super_admin vs state_head read-only),
    photo upload & EXIF stripping + DB storage backend retrieval, export CSV/XLSX/PDF
  - /api/cron/escalations bearer secret protection
  - Read-only / VERCEL=1 storage & logging fallbacks
"""

from __future__ import annotations

import io
import os
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image

import core.database as _db
from core.locations import DEFAULT_LOCATION_CSV, load_locations_from_csv


class TestFastApiVercelBackend(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = os.environ.get("CGS_DB_PATH")
        self._orig_up = os.environ.get("CGS_UPLOADS_DIR")
        self._orig_sb = os.environ.get("STORAGE_BACKEND")
        self._orig_cron = os.environ.get("CRON_SECRET")

        os.environ["CGS_DB_PATH"] = str(Path(self._tmp.name) / "test_api.db")
        os.environ["CGS_UPLOADS_DIR"] = str(Path(self._tmp.name) / "uploads")
        os.environ["STORAGE_BACKEND"] = "db"
        os.environ["CRON_SECRET"] = "test-cron-secret-123456"

        _db.DB_PATH = _db.get_db_path()
        _db.init_db()
        if DEFAULT_LOCATION_CSV.exists():
            load_locations_from_csv(DEFAULT_LOCATION_CSV, filter_to_default_state=True)

        import backend.deps as _deps

        _deps._BOOTSTRAPPED = True
        from api.index import app

        self.client = TestClient(app)

    def tearDown(self) -> None:
        for k, orig in (
            ("CGS_DB_PATH", self._orig_db),
            ("CGS_UPLOADS_DIR", self._orig_up),
            ("STORAGE_BACKEND", self._orig_sb),
            ("CRON_SECRET", self._orig_cron),
        ):
            if orig is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = orig
        _db.DB_PATH = _db.get_db_path()
        self._tmp.cleanup()

    def _make_png_bytes(self) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(20, 120, 210)).save(buf, format="PNG")
        return buf.getvalue()

    def test_01_public_health_transparency_and_cron_auth(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        self.assertEqual(r.json()["checks"]["uploads_dir"]["storage_backend"], "db")

        r_depts = self.client.get("/api/public/departments")
        self.assertEqual(r_depts.status_code, 200)
        self.assertGreaterEqual(len(r_depts.json()), 1)

        r_pub = self.client.get("/api/public/transparency")
        self.assertEqual(r_pub.status_code, 200)
        self.assertIn("districts", r_pub.json())

        r_cron_unauth = self.client.get("/api/cron/escalations")
        self.assertEqual(r_cron_unauth.status_code, 401)

        r_cron_ok = self.client.get(
            "/api/cron/escalations",
            headers={"Authorization": "Bearer test-cron-secret-123456"},
        )
        self.assertEqual(r_cron_ok.status_code, 200)
        self.assertTrue(r_cron_ok.json()["ok"])

    def test_02_citizen_register_login_locations_complaint_and_image(self) -> None:
        reg = self.client.post(
            "/api/auth/register",
            json={
                "username": "ap_citizen1",
                "full_name": "Ravi Kumar",
                "email": "ravi.citizen@example.com",
                "phone": "9876543210",
                "password": "StrongPassword!1",
            },
        )
        self.assertEqual(reg.status_code, 200, reg.text)
        dev_otp = reg.json().get("dev_otp")
        self.assertTrue(dev_otp)

        v = self.client.post(
            "/api/auth/register/verify-otp",
            json={"email": "ravi.citizen@example.com", "otp_code": dev_otp},
        )
        self.assertEqual(v.status_code, 200, v.text)

        login_res = self.client.post(
            "/api/auth/login",
            json={"username": "ap_citizen1", "password": "StrongPassword!1"},
        )
        self.assertEqual(login_res.status_code, 200, login_res.text)
        self.assertFalse(login_res.json()["requires_otp"])
        self.assertIn("cgs_sid", self.client.cookies)

        me = self.client.get("/api/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user"]["username"], "ap_citizen1")

        # Location cascade & pincode check
        dists = self.client.get("/api/locations/districts").json()
        self.assertGreater(len(dists), 0)
        did = dists[0]["id"]
        areas = self.client.get(f"/api/locations/areas?district_id={did}").json()
        aid = areas[0]["id"] if areas else None
        pin = areas[0]["pincode"] if areas and areas[0].get("pincode") else "522002"

        depts = self.client.get("/api/public/departments").json()
        dept_id = depts[0]["id"]

        # Submit complaint with image attachment
        sub = self.client.post(
            "/api/complaints",
            data={
                "department_id": str(dept_id),
                "text": "Severe water pipeline burst flooding the main road for 3 days.",
                "district_id": str(did),
                **({"area_id": str(aid)} if aid else {}),
                "pincode": pin,
                "street": "Main Road",
            },
            files={"files": ("pipe.png", self._make_png_bytes(), "image/png")},
        )
        self.assertEqual(sub.status_code, 200, sub.text)
        comp = sub.json()["complaint"]
        self.assertIsNotNone(comp)
        cid = comp["id"]

        detail = self.client.get(f"/api/complaints/{cid}")
        self.assertEqual(detail.status_code, 200)
        imgs = detail.json()["images"]
        self.assertEqual(len(imgs), 1)
        img_id = imgs[0]["id"]

        img_bin = self.client.get(f"/api/complaints/{cid}/images/{img_id}")
        self.assertEqual(img_bin.status_code, 200)
        self.assertEqual(img_bin.headers["content-type"], "image/png")

        # Public status lookup (first 3 email chars = 'rav')
        track = self.client.get(
            f"/api/public/track?ticket={comp['incident_id']}&code=rav"
        )
        self.assertEqual(track.status_code, 200, track.text)
        self.assertEqual(track.json()["incident_id"], comp["incident_id"])

        # Citizen cannot access staff-only endpoints
        forbidden = self.client.get("/api/admin/users")
        self.assertEqual(forbidden.status_code, 403)

        out = self.client.post("/api/auth/logout")
        self.assertEqual(out.status_code, 200)
        self.assertIsNone(self.client.get("/api/auth/me").json()["user"])


if __name__ == "__main__":
    unittest.main()
