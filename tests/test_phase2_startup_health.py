"""Phase 2 verification tests: lazy heavy imports, ML artifact path portability, and health HTTP 503."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import core.database as _db
from core.health import get_health_status
from ml.classifier import HybridMLClassifier


class Phase2StartupAndHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("CGS_DB_PATH")
        self._old_up = os.environ.get("CGS_UPLOADS_DIR")
        self._old_ml = os.environ.get("ML_MODELS_DIR")
        self._old_sb = os.environ.get("STORAGE_BACKEND")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp.name, "test.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp.name, "uploads")
        os.environ["STORAGE_BACKEND"] = "local"
        _db.init_db()

    def tearDown(self) -> None:
        for k, v in (
            ("CGS_DB_PATH", self._old_db),
            ("CGS_UPLOADS_DIR", self._old_up),
            ("ML_MODELS_DIR", self._old_ml),
            ("STORAGE_BACKEND", self._old_sb),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_heavy_packages_remain_lazy_on_startup_imports(self) -> None:
        code = (
            "import sys\n"
            "import core.auth, core.reports, ml.classifier, ml.trainer, analytics.forecast, core.clusters, app\n"
            "loaded = [m for m in ('matplotlib','folium','statsmodels','lime','sentence_transformers') if m in sys.modules]\n"
            "assert not loaded, f'Heavy packages eagerly imported: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_active_model_json_resolves_relative_and_windows_paths(self) -> None:
        clf = HybridMLClassifier()
        self.assertIsNotNone(clf._bundle, "Active ML model should load from relative active_model.json")
        self.assertEqual(clf._loaded_version, "20261128_054732")

        # Simulate stale Windows backslash path stored inside active_model.json
        tmp_models = Path(self._tmp.name) / "models"
        tmp_models.mkdir(parents=True, exist_ok=True)
        real_art = next((Path(__file__).resolve().parent.parent / "ml" / "models").glob("grievance_ml_*.joblib"))
        copied_art = tmp_models / real_art.name
        copied_art.write_bytes(real_art.read_bytes())
        (tmp_models / "active_model.json").write_text(
            json.dumps(
                {
                    "version": "20261128_054732",
                    "artifact_path": rf"C:\stale\machine\ml\models\{real_art.name}",
                }
            ),
            encoding="utf-8",
        )
        clf_win = HybridMLClassifier(tmp_models)
        self.assertIsNotNone(clf_win._bundle)
        self.assertEqual(clf_win._loaded_version, "20261128_054732")

    def test_health_checks_active_model_and_returns_503_when_degraded(self) -> None:
        h_ok = get_health_status()
        self.assertEqual(h_ok["status"], "ok")
        self.assertEqual(h_ok["checks"]["ml_model"]["status"], "ok")
        self.assertEqual(h_ok["checks"]["ml_model"]["mode"], "trained_active")

        from backend.main import app as fastapi_app

        client = TestClient(fastapi_app)
        with patch("core.health._is_dir_writable", return_value=False):
            h_deg = get_health_status()
            self.assertEqual(h_deg["status"], "degraded")
            self.assertEqual(h_deg["checks"]["uploads_dir"]["status"], "degraded")
            resp = client.get("/api/health")
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(resp.json()["status"], "degraded")


if __name__ == "__main__":
    unittest.main()
