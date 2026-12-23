"""
core/analytics_geo.py
District / mandal / pincode filtering, coordinate fallback to area centroid
for hotspot maps/heatmaps, and anonymized Public Transparency Dashboard (<5 hidden).
"""

from __future__ import annotations

from contextlib import closing
from typing import Any

import core.database as _db
from core.permissions import require
from core.sla import parse_utc


def _bucket_stats(rows: list[Any], key_fn) -> tuple[list[dict[str, Any]], int]:
    buckets: dict[Any, dict[str, Any]] = {}
    for r in rows:
        key = key_fn(r)
        b = buckets.setdefault(key, {
            "total": 0,
            "resolved": 0,
            "awaiting_assignment": 0,
            "in_progress": 0,
            "res_hours": [],
        })
        b["total"] += 1
        st = r["status"]
        if st in ("Resolved", "Closed"):
            b["resolved"] += 1
        elif st in ("Submitted", "Awaiting Assignment", "Pending"):
            b["awaiting_assignment"] += 1
        elif st in ("Assigned", "In Progress", "Reopened", "Paused"):
            b["in_progress"] += 1
        if r["resolved_at"] and r["created_at"]:
            cdt = parse_utc(r["created_at"])
            rdt = parse_utc(r["resolved_at"])
            if cdt is not None and rdt is not None and rdt >= cdt:
                b["res_hours"].append((rdt - cdt).total_seconds() / 3600.0)

    visible: list[dict[str, Any]] = []
    suppressed = 0
    for key, b in buckets.items():
        cnt = b["total"]
        if cnt < 5:
            suppressed += 1
            continue
        hrs = b["res_hours"]
        visible.append({
            "key": key,
            "total": cnt,
            "resolved": b["resolved"],
            "awaiting_assignment": b["awaiting_assignment"],
            "in_progress": b["in_progress"],
            "resolution_rate_pct": round((b["resolved"] / cnt) * 100.0, 1) if cnt > 0 else 0.0,
            "avg_resolution_hours": round(sum(hrs) / len(hrs), 1) if hrs else None,
        })
    visible.sort(key=lambda x: (-x["total"], str(x["key"])))
    return visible, suppressed


def filter_complaints_by_location(
    complaints: list[dict],
    *,
    country_id: int | None = None,
    state_id: int | None = None,
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    area_id: int | None = None,
    pincode: str | None = None,
    digipin_flagged_only: bool = False,
) -> list[dict]:
    """Filter role-scoped complaint dicts by full address hierarchy, pincode, and DIGIPIN flag."""
    out = complaints
    if country_id is not None:
        out = [c for c in out if c.get("country_id") == int(country_id)]
    if state_id is not None:
        out = [c for c in out if c.get("state_id") == int(state_id)]
    if district_id is not None:
        out = [c for c in out if c.get("district_id") == int(district_id)]
    if mandal_id is not None:
        out = [c for c in out if c.get("mandal_id") == int(mandal_id)]
    if town_village_id is not None:
        out = [c for c in out if c.get("town_village_id") == int(town_village_id)]
    if area_id is not None:
        out = [c for c in out if c.get("area_id") == int(area_id)]
    pin = str(pincode or "").strip()
    if pin:
        out = [c for c in out if str(c.get("pincode") or "").strip() == pin]
    if digipin_flagged_only:
        out = [c for c in out if bool(c.get("digipin_flagged"))]
    return out


def extract_map_points(complaints: list[dict]) -> list[dict]:
    """
    Return mappable points for staff hotspot visualizations using stored coordinates:
    DIGIPIN decode -> area centroid -> district centroid (never citizen map-pin).
    """
    prio_w = {"High": 3.0, "Medium": 2.0, "Low": 1.0}
    points = []
    for c in complaints:
        lat = c.get("latitude")
        lon = c.get("longitude")
        if lat is None or lon is None:
            continue
        src = c.get("coord_source") or (
            "digipin" if c.get("digipin_lat") is not None else "area_centroid"
        )
        points.append({
            "incident_id": c.get("incident_id"),
            "department": c.get("department"),
            "priority": c.get("priority"),
            "status": c.get("status"),
            "district": c.get("district_name") or "",
            "area": c.get("area_name") or "",
            "pincode": c.get("pincode") or "",
            "source": src,
            "is_centroid": src in ("area_centroid", "district_centroid"),
            "weight": prio_w.get(c.get("priority"), 1.0),
            "lat": float(lat),
            "lon": float(lon),
            "latitude": float(lat),
            "longitude": float(lon),
        })
    return points


def get_public_transparency_by_district(actor: dict | None = None) -> dict[str, Any]:
    """
    Publicly accessible (view_public_dashboard='*') anonymized summary grouped by district.
    Strictly hides any district group with fewer than 5 complaints (< 5) to protect anonymity.
    Returns zero PII. SQLite & PostgreSQL compatible.
    """
    require(actor, "view_public_dashboard")
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT COALESCE(dist.name, 'Unspecified District') AS district_name,
                   c.status, c.created_at, c.resolved_at
            FROM complaints c
            LEFT JOIN districts dist ON dist.id = c.district_id
            WHERE c.is_deleted = 0
              AND COALESCE(c.is_spam, 0) = 0
              AND COALESCE(c.is_demo_spike, 0) = 0
            """
        ).fetchall()

    visible_raw, suppressed_count = _bucket_stats(rows, lambda r: r["district_name"])
    visible_groups = [
        {
            "district": item.pop("key"),
            **item,
        }
        for item in visible_raw
    ]
    return {
        "total_complaints": len(rows),
        "visible_districts": visible_groups,
        "suppressed_groups_count": suppressed_count,
    }


def get_public_transparency_by_area(
    actor: dict | None = None,
    *,
    district_name: str | None = None,
) -> dict[str, Any]:
    """
    Publicly accessible per-ward/area transparency breakdown.
    Strictly hides any area/ward with fewer than 5 complaints (< 5); returns zero PII.
    """
    require(actor, "view_public_dashboard")
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT COALESCE(dist.name, 'Unspecified District') AS district_name,
                   COALESCE(ar.name, COALESCE(tv.name, COALESCE(w.name, 'General Area'))) AS area_label,
                   c.status, c.created_at, c.resolved_at
            FROM complaints c
            LEFT JOIN districts dist ON dist.id = c.district_id
            LEFT JOIN areas ar ON ar.id = c.area_id
            LEFT JOIN towns_villages tv ON tv.id = c.town_village_id
            LEFT JOIN wards w ON w.id = c.ward_id
            WHERE c.is_deleted = 0
              AND COALESCE(c.is_spam, 0) = 0
              AND COALESCE(c.is_demo_spike, 0) = 0
            """
        ).fetchall()

    if district_name:
        rows = [r for r in rows if r["district_name"] == district_name]

    visible_raw, suppressed_count = _bucket_stats(rows, lambda r: (r["district_name"], r["area_label"]))
    visible_areas = []
    for item in visible_raw:
        dist_n, area_n = item.pop("key")
        visible_areas.append({
            "district": dist_n,
            "area": area_n,
            **item,
        })
    return {
        "total_complaints": len(rows),
        "visible_areas": visible_areas,
        "suppressed_groups_count": suppressed_count,
    }


def get_public_transparency_summary(
    actor: dict | None = None,
    *,
    district_name: str | None = None,
) -> dict[str, Any]:
    """Return combined district + ward/area public transparency metrics with < 5 suppression."""
    dist_data = get_public_transparency_by_district(actor)
    area_data = get_public_transparency_by_area(actor, district_name=district_name)
    return {
        "total_complaints": dist_data["total_complaints"],
        "visible_districts": dist_data["visible_districts"],
        "visible_areas": area_data["visible_areas"],
        "suppressed_groups_count": dist_data["suppressed_groups_count"] + area_data["suppressed_groups_count"],
    }
