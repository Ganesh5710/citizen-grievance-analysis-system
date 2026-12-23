"""
Public (unauthenticated) endpoints: health check, public ticket status/QR,
privacy-aggregated transparency metrics, DPDP privacy notice, and scheduled escalation runner.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response

from analytics.anomaly import detect_anomalies
from backend.deps import ensure_locations_bootstrapped
from core.analytics_geo import get_public_transparency_by_area, get_public_transparency_by_district
from core.departments import get_active_departments
from core.health import get_health_status
from core.oversight import run_unassigned_escalation_check
from core.privacy import get_privacy_notice_markdown, purge_expired_personal_data
from core.public_status import generate_ticket_qr_png, lookup_public_status
from core.sla import run_escalation_check, run_priority_aging_check

router = APIRouter(prefix="/api", tags=["public"])


@router.get("/health")
def health_check(response: Response) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    status = get_health_status()
    if status.get("status") != "ok":
        response.status_code = 503
    return status


@router.get("/public/departments")
def public_departments() -> list[dict[str, Any]]:
    return get_active_departments()


@router.get("/public/track")
def public_track_ticket(
    request: Request,
    ticket: str = Query(..., min_length=3),
    code: str = Query(..., min_length=3, max_length=8),
) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "web"
    return lookup_public_status(ticket.strip(), code.strip(), client_key=client_ip)


@router.get("/public/qr/{incident_id}")
def public_ticket_qr(incident_id: str, request: Request) -> Response:
    base_url = str(request.base_url).rstrip("/")
    png_bytes = generate_ticket_qr_png(incident_id.strip(), base_url=base_url)
    return Response(content=png_bytes, media_type="image/png")


@router.get("/public/transparency")
def public_transparency() -> dict[str, Any]:
    ensure_locations_bootstrapped()
    return {
        "districts": get_public_transparency_by_district(),
        "areas": get_public_transparency_by_area(),
    }


@router.get("/public/privacy")
def public_privacy_notice() -> dict[str, str]:
    return {"markdown": get_privacy_notice_markdown()}


@router.api_route("/cron/escalations", methods=["GET", "POST"])
def cron_run_escalations(request: Request) -> dict[str, Any]:
    cron_secret = os.environ.get("CRON_SECRET", "").strip()
    if not cron_secret or request.headers.get("authorization") != f"Bearer {cron_secret}":
        raise HTTPException(status_code=401, detail="Unauthorized")
    unassigned = run_unassigned_escalation_check()
    sla = run_escalation_check()
    aging = run_priority_aging_check()
    retention = purge_expired_personal_data()
    anomalies = detect_anomalies(notify=True)
    return {
        "ok": True,
        "unassigned_escalations": unassigned,
        "sla_escalations": sla,
        "priority_aging": aging,
        "retention_anonymized": retention["anonymized_count"],
        "anomalies_detected": len(anomalies) if isinstance(anomalies, list) else anomalies,
    }
