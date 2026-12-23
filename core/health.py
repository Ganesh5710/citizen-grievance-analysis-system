"""
System health-check helper for uptime monitoring, Docker HEALTHCHECK, and ?health=1 UI route.
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
from typing import Any

from core.config import PROJECT_ROOT, get_secret_or_env
import core.database as _db
from core.utils import utc_now_str


def _is_dir_writable(path: Path) -> bool:
    """Verify directory writability without breaking when permissions are read-only."""
    if not os.access(path, os.W_OK):
        return False
    probe = path / f".write_probe_{os.getpid()}"
    try:
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def get_health_status() -> dict[str, Any]:
    """Verify database connectivity, active ML model presence, and upload directory writability."""
    now_str = utc_now_str()
    checks: dict[str, Any] = {}
    overall_ok = True
    has_error = False

    # 1. Database connectivity + table check
    try:
        with closing(_db.get_connection()) as conn:
            conn.execute("SELECT 1").fetchone()
            c_cnt = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            l_cnt = conn.execute("SELECT COUNT(*) FROM pincodes").fetchone()[0]
        checks["database"] = {
            "status": "ok",
            "backend": _db.get_database_backend(),
            "complaints": int(c_cnt),
            "pincodes": int(l_cnt),
        }
    except Exception as exc:
        overall_ok = False
        has_error = True
        checks["database"] = {"status": "error", "detail": str(exc)}

    # 2. ML model artifact availability (active_model.json)
    models_dir = Path(get_secret_or_env("ML_MODELS_DIR", str(PROJECT_ROOT / "ml" / "models")))
    active_meta = models_dir / "active_model.json"
    if active_meta.exists():
        try:
            from ml.classifier import HybridMLClassifier

            clf = HybridMLClassifier(models_dir)
            if clf._bundle is not None:
                checks["ml_model"] = {
                    "status": "ok",
                    "mode": "trained_active",
                    "version": clf._loaded_version,
                }
            else:
                checks["ml_model"] = {
                    "status": "degraded_fallback",
                    "mode": "rule_based_fallback",
                    "detail": "active_model.json present but artifact failed to load",
                }
        except Exception as exc:
            checks["ml_model"] = {
                "status": "degraded_fallback",
                "mode": "rule_based_fallback",
                "detail": str(exc),
            }
    else:
        checks["ml_model"] = {"status": "degraded_fallback", "mode": "rule_based_fallback"}

    # 3. Upload storage readiness
    from core.images import get_storage_backend

    storage_backend = get_storage_backend()
    if storage_backend == "db":
        checks["uploads_dir"] = {"status": "ok", "storage_backend": "db", "writable": True}
    elif storage_backend == "gcs":
        checks["uploads_dir"] = {"status": "ok", "storage_backend": "gcs", "writable": True}
    else:
        up_dir = Path(get_secret_or_env("CGS_UPLOADS_DIR", str(PROJECT_ROOT / "uploads")))
        try:
            up_dir.mkdir(parents=True, exist_ok=True)
            writable = _is_dir_writable(up_dir)
            if writable:
                checks["uploads_dir"] = {"status": "ok", "storage_backend": "local", "writable": True}
            else:
                overall_ok = False
                checks["uploads_dir"] = {"status": "degraded", "storage_backend": "local", "writable": False}
        except Exception as exc:
            overall_ok = False
            checks["uploads_dir"] = {
                "status": "degraded",
                "storage_backend": "local",
                "writable": False,
                "detail": str(exc),
            }

    if overall_ok:
        top_status = "ok"
    elif has_error:
        top_status = "error"
    else:
        top_status = "degraded"

    return {
        "status": top_status,
        "timestamp_utc": now_str,
        "checks": checks,
    }
