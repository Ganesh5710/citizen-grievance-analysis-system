"""
Structured AP / India Post / LGD location cascade, pincode lookup, DIGIPIN check, and village coverage routes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.deps import ensure_locations_bootstrapped, get_current_user
from core.locations import (
    DEFAULT_LGD_CSV,
    DEFAULT_LOCATION_CSV,
    create_urban_body_unit,
    get_areas,
    get_countries,
    get_default_country,
    get_default_state,
    get_districts,
    get_jurisdiction_units,
    get_location_stats,
    get_mandal_village_coverage,
    get_mandals,
    get_states,
    get_towns_villages,
    lookup_pincode,
    reload_locations_admin,
    set_district_self_claim,
    set_village_coverage,
)
from geo.digipin import check_digipin_against_location

router = APIRouter(prefix="/api/locations", tags=["locations"])


class UrbanBodyCreateRequest(BaseModel):
    district_id: int
    name: str = Field(..., min_length=2, max_length=120)


class DistrictSelfClaimRequest(BaseModel):
    allow_self_claim: bool


class VillageCoverageUpdateRequest(BaseModel):
    town_village_id: int
    size_category: str = Field(..., pattern="^(small|medium|large)$")
    target_employees: int | None = None


@router.get("/countries")
def list_countries(active_only: bool = True) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    countries = get_countries(active_only=active_only)
    default_c = get_default_country()
    return {"countries": countries, "default_country_id": default_c["id"] if default_c else None}


@router.get("/states")
def list_states(country_id: int | None = None, active_only: bool = True) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    states = get_states(country_id=country_id, active_only=active_only)
    default_s = get_default_state(country_id=country_id)
    return {"states": states, "default_state_id": default_s["id"] if default_s else None}


@router.get("/districts")
def list_districts(state_id: int | None = None, active_only: bool = True) -> list[dict[str, Any]]:
    ensure_locations_bootstrapped()
    return get_districts(state_id=state_id, active_only=active_only)


@router.get("/mandals")
def list_mandals(district_id: int = Query(...), active_only: bool = True) -> list[dict[str, Any]]:
    return get_mandals(district_id=district_id, active_only=active_only)


@router.get("/towns-villages")
def list_towns_villages(
    district_id: int | None = None,
    mandal_id: int | None = None,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    return get_towns_villages(district_id=district_id, mandal_id=mandal_id, active_only=active_only)


@router.get("/areas")
def list_areas(
    district_id: int | None = None,
    mandal_id: int | None = None,
    town_village_id: int | None = None,
    pincode: str | None = None,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    if pincode and pincode.strip():
        pin_info = lookup_pincode(pincode.strip())
        if not pin_info:
            return []
        return [
            {
                "id": a["area_id"],
                "name": a["area_name"],
                "district_id": pin_info["district_id"],
                "mandal_id": a.get("mandal_id"),
                "town_village_id": a.get("town_village_id"),
                "pincode": pin_info["pincode"],
                "latitude": a.get("latitude"),
                "longitude": a.get("longitude"),
            }
            for a in pin_info.get("areas", [])
        ]
    if district_id is None:
        return []
    return get_areas(
        district_id=district_id,
        mandal_id=mandal_id,
        town_village_id=town_village_id,
        active_only=active_only,
    )


@router.get("/pincode/{pincode}")
def get_pincode_info(pincode: str) -> dict[str, Any]:
    ensure_locations_bootstrapped()
    info = lookup_pincode(pincode.strip())
    if info is None:
        raise ValueError(f"Pincode '{pincode}' was not found in the official India Post directory.")
    return info


@router.get("/digipin-check")
def check_digipin(
    digipin: str = "",
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    return check_digipin_against_location(digipin, lat, lon)


@router.get("/stats")
def location_stats(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return get_location_stats(user)


@router.get("/units")
def list_jurisdiction_units(
    district_id: int | None = None,
    unit_type: str | None = None,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    return get_jurisdiction_units(district_id=district_id, unit_type=unit_type, active_only=active_only)


@router.post("/reload")
def reload_locations(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    res = reload_locations_admin(
        user,
        str(DEFAULT_LOCATION_CSV),
        lgd_csv_path=(str(DEFAULT_LGD_CSV) if DEFAULT_LGD_CSV.exists() else None),
    )
    return res


@router.post("/urban-bodies")
def add_urban_body(
    payload: UrbanBodyCreateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return create_urban_body_unit(user, payload.district_id, payload.name.strip())


@router.put("/districts/{district_id}/self-claim")
def toggle_district_self_claim(
    district_id: int,
    payload: DistrictSelfClaimRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_district_self_claim(user, district_id, payload.allow_self_claim)


@router.get("/village-coverage")
def list_village_coverage(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return get_mandal_village_coverage(user)


@router.put("/village-coverage")
def update_village_coverage(
    payload: VillageCoverageUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_village_coverage(
        user,
        payload.town_village_id,
        payload.size_category,
        target_employees=(int(payload.target_employees) if payload.target_employees and payload.target_employees > 0 else None),
    )
