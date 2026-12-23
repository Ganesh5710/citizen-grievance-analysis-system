"use client";

import React, { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, MapPin } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type {
  LocationOption,
  PincodeLookupResult,
  StructuredAddressValue,
} from "@/lib/types";

interface Props {
  value: StructuredAddressValue;
  onChange: (next: StructuredAddressValue) => void;
  onMetaChange?: (meta: {
    areaRequired: boolean;
    villageMissingMandal: boolean;
  }) => void;
}

export function StructuredAddressPicker({
  value,
  onChange,
  onMetaChange,
}: Props) {
  const [states, setStates] = useState<LocationOption[]>([]);
  const [districts, setDistricts] = useState<LocationOption[]>([]);
  const [towns, setTowns] = useState<LocationOption[]>([]);
  const [areas, setAreas] = useState<LocationOption[]>([]);
  const [editedFields, setEditedFields] = useState<Set<string>>(new Set());

  const [pinError, setPinError] = useState<string>("");
  const [pinInfo, setPinInfo] = useState<PincodeLookupResult | null>(null);
  const [pinConflict, setPinConflict] = useState<PincodeLookupResult | null>(
    null,
  );

  // Resolve DEFAULT_COUNTRY automatically under the hood
  useEffect(() => {
    let active = true;
    apiFetch<{ countries: LocationOption[]; default_country_id: number | null }>(
      "/api/locations/countries",
    )
      .then((res) => {
        if (!active) return;
        if (value.country_id === null && res.countries.length > 0) {
          const defId = res.default_country_id ?? res.countries[0].id;
          onChange({ ...value, country_id: defId });
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Load states when country changes
  useEffect(() => {
    if (value.country_id === null) {
      setStates([]);
      return;
    }
    let active = true;
    apiFetch<{ states: LocationOption[]; default_state_id: number | null }>(
      `/api/locations/states?country_id=${value.country_id}`,
    )
      .then((res) => {
        if (!active) return;
        setStates(res.states);
        if (
          res.states.length > 0 &&
          (value.state_id === null ||
            !res.states.some((s) => s.id === value.state_id))
        ) {
          const defState = res.default_state_id ?? res.states[0].id;
          onChange({ ...value, state_id: defState });
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value.country_id]);

  // Load districts when state changes
  useEffect(() => {
    if (value.state_id === null) {
      setDistricts([]);
      return;
    }
    let active = true;
    apiFetch<LocationOption[]>(
      `/api/locations/districts?state_id=${value.state_id}`,
    )
      .then((list) => {
        if (active) setDistricts(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.state_id]);

  // Load towns/villages directly under selected district
  useEffect(() => {
    if (value.district_id === null) {
      setTowns([]);
      setAreas([]);
      return;
    }
    let active = true;
    const qs = new URLSearchParams({ district_id: String(value.district_id) });
    apiFetch<LocationOption[]>(`/api/locations/towns-villages?${qs.toString()}`)
      .then((list) => {
        if (active) setTowns(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.district_id]);

  // Load areas scoped to pincode or district + town/village
  useEffect(() => {
    if (value.district_id === null && !/^\d{6}$/.test(value.pincode)) {
      setAreas([]);
      return;
    }
    let active = true;
    if (
      /^\d{6}$/.test(value.pincode) &&
      pinInfo &&
      (value.district_id === null || pinInfo.district_id === value.district_id)
    ) {
      const pinAreas: LocationOption[] = pinInfo.areas.map((a) => ({
        id: a.area_id,
        name: a.area_name,
        district_id: pinInfo.district_id,
        mandal_id: a.mandal_id ?? null,
        town_village_id: a.town_village_id ?? null,
        pincode: pinInfo.pincode,
        latitude: a.latitude ?? null,
        longitude: a.longitude ?? null,
      }));
      const matched =
        value.town_village_id !== null
          ? pinAreas.filter((a) => a.town_village_id === value.town_village_id)
          : pinAreas;
      setAreas(matched.length > 0 ? matched : pinAreas);
      return;
    }
    if (value.district_id === null || value.town_village_id === null) {
      setAreas([]);
      return;
    }
    const qs = new URLSearchParams({
      district_id: String(value.district_id),
      town_village_id: String(value.town_village_id),
    });
    apiFetch<LocationOption[]>(`/api/locations/areas?${qs.toString()}`)
      .then((list) => {
        if (active) setAreas(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.district_id, value.town_village_id, value.pincode, pinInfo]);

  const selectedTownObj = towns.find((t) => t.id === value.town_village_id);
  const villageMissingMandal = Boolean(
    selectedTownObj &&
      (selectedTownObj.mandal_id === null ||
        selectedTownObj.mandal_id === undefined),
  );

  useEffect(() => {
    onMetaChange?.({
      areaRequired: areas.length > 0,
      villageMissingMandal,
    });
  }, [areas.length, villageMissingMandal, onMetaChange]);

  const pincodeDisagrees = (info: PincodeLookupResult): boolean => {
    if (
      editedFields.has("state") &&
      value.state_id !== null &&
      value.state_id !== info.state_id
    ) {
      return true;
    }
    if (value.district_id !== null && value.district_id !== info.district_id) {
      return true;
    }
    if (value.town_village_id !== null) {
      const tvSet = new Set(
        info.areas
          .map((a) => a.town_village_id)
          .filter((id): id is number => id !== null && id !== undefined),
      );
      if (tvSet.size > 0 && !tvSet.has(value.town_village_id)) {
        return true;
      }
    }
    if (
      value.area_id !== null &&
      !info.areas.some((a) => a.area_id === value.area_id)
    ) {
      return true;
    }
    return false;
  };

  const applyPincodeResult = (
    info: PincodeLookupResult,
    rawPin: string,
    preserveEdited: boolean,
  ) => {
    const edited = preserveEdited ? editedFields : new Set<string>();
    if (!preserveEdited) setEditedFields(new Set());

    const nextState =
      !edited.has("state") || value.state_id === null
        ? info.state_id
        : value.state_id;
    const nextDist =
      !edited.has("district") || value.district_id === null
        ? info.district_id
        : value.district_id;

    let nextTv = value.town_village_id;
    let nextMandal = value.mandal_id;
    if (!edited.has("tv") || value.town_village_id === null) {
      const tvSet = Array.from(
        new Set(
          info.areas
            .map((a) => a.town_village_id)
            .filter((id): id is number => id !== null && id !== undefined),
        ),
      );
      nextTv = tvSet.length === 1 ? tvSet[0] : null;
      const matchedArea = info.areas.find((a) => a.town_village_id === nextTv);
      nextMandal = matchedArea?.mandal_id ?? null;
    }

    let nextArea = value.area_id;
    if (!edited.has("area") || value.area_id === null) {
      const candAreas =
        nextTv !== null
          ? info.areas.filter((a) => a.town_village_id === nextTv)
          : info.areas;
      if (candAreas.length === 1) {
        nextArea = candAreas[0].area_id;
      } else if (info.areas.length === 1) {
        nextArea = info.areas[0].area_id;
      } else {
        nextArea = null;
      }
    }

    const distMatch = districts.find((d) => d.id === nextDist);
    setPinConflict(null);
    setPinInfo(info);
    onChange({
      ...value,
      pincode: rawPin,
      country_id: info.country_id,
      state_id: nextState,
      district_id: nextDist,
      district_name: distMatch?.name ?? info.district_name,
      mandal_id: nextMandal,
      town_village_id: nextTv,
      area_id: nextArea,
    });
  };

  const handlePincodeInput = async (raw: string) => {
    const cleaned = raw.replace(/\s+/g, "").slice(0, 6);
    onChange({ ...value, pincode: cleaned });
    setPinError("");
    setPinConflict(null);
    if (!cleaned) {
      setPinInfo(null);
      return;
    }
    if (!/^\d{6}$/.test(cleaned)) {
      setPinInfo(null);
      if (cleaned.length === 6) setPinError("Pincode must be exactly 6 digits.");
      return;
    }
    try {
      const info = await apiFetch<PincodeLookupResult>(
        `/api/locations/pincode/${cleaned}`,
      );
      if (pincodeDisagrees(info)) {
        setPinInfo(info);
        setPinConflict(info);
      } else {
        applyPincodeResult(info, cleaned, true);
      }
    } catch (err) {
      setPinInfo(null);
      setPinError(
        err instanceof Error
          ? err.message
          : "Pincode not found in official India Post directory.",
      );
    }
  };

  const selectedDistName =
    districts.find((d) => d.id === value.district_id)?.name ?? "";
  const selectedTownName = selectedTownObj?.name ?? "";
  const selectedAreaName =
    areas.find((a) => a.id === value.area_id)?.name ?? "";
  const selectedStateName =
    states.find((s) => s.id === value.state_id)?.name ?? "";

  const summaryParts = [
    selectedAreaName,
    selectedTownName,
    selectedDistName,
    selectedStateName,
    value.pincode.trim(),
  ].filter(Boolean);

  return (
    <div className="space-y-4">
      <div>
        <div className="flex items-center gap-2 text-sm font-semibold">
          <MapPin className="h-4 w-4 text-blue-500" />
          <span>Address Details</span>
        </div>
        <p className="mt-1 text-xs cgs-muted">
          Your address is visible only to you and the staff handling your complaint.
        </p>
      </div>

      {/* 1. Pincode (6 digits, optional, auto-fills the rest) */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            Pincode (6 digits, optional — auto-fills address)
          </label>
          <input
            type="text"
            maxLength={6}
            value={value.pincode}
            onChange={(e) => void handlePincodeInput(e.target.value)}
            placeholder="e.g. 522002"
            className="cgs-input"
          />
        </div>
        <div className="md:col-span-2 flex items-end">
          {pinError && (
            <p className="text-xs font-medium text-rose-500">{pinError}</p>
          )}
          {!pinError && pinInfo && (
            <p className="flex items-center gap-1.5 text-xs text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 className="h-3.5 w-3.5" />
              Matched: {pinInfo.district_name}, {pinInfo.state_name} (
              {pinInfo.areas.length} area{pinInfo.areas.length === 1 ? "" : "s"})
            </p>
          )}
        </div>
      </div>

      {pinConflict && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
          <div className="flex items-center gap-2 text-amber-700 dark:text-amber-300">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              Pincode {pinConflict.pincode} belongs to{" "}
              <strong>{pinConflict.district_name}</strong>,{" "}
              {pinConflict.state_name}, which disagrees with your selected location.
            </span>
          </div>
          <button
            type="button"
            onClick={() => applyPincodeResult(pinConflict, value.pincode, false)}
            className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
          >
            Use Pincode Location ({pinConflict.district_name})
          </button>
        </div>
      )}

      {/* 2. State & 3. District */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            State
          </label>
          <select
            className="cgs-input"
            value={value.state_id ?? ""}
            onChange={(e) => {
              const sid = e.target.value ? Number(e.target.value) : null;
              setEditedFields(new Set(["state"]));
              setPinInfo(null);
              setPinConflict(null);
              onChange({
                ...value,
                state_id: sid,
                district_id: null,
                mandal_id: null,
                town_village_id: null,
                area_id: null,
                pincode: "",
              });
            }}
          >
            {states.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            District *
          </label>
          <select
            className="cgs-input"
            value={value.district_id ?? ""}
            onChange={(e) => {
              const did = e.target.value ? Number(e.target.value) : null;
              const dObj = districts.find((d) => d.id === did);
              setEditedFields((prev) => {
                const next = new Set(prev);
                next.add("district");
                next.delete("tv");
                next.delete("area");
                return next;
              });
              setPinInfo(null);
              setPinConflict(null);
              onChange({
                ...value,
                district_id: did,
                district_name: dObj?.name ?? "",
                mandal_id: null,
                town_village_id: null,
                area_id: null,
                pincode: "",
              });
            }}
          >
            <option value="">-- Select District --</option>
            {districts.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 4. Town / Village & 5. Area / Locality */}
      {value.district_id !== null && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs font-medium cgs-muted">
              Town / Village *
            </label>
            <select
              className="cgs-input"
              value={value.town_village_id ?? ""}
              onChange={(e) => {
                const tid = e.target.value ? Number(e.target.value) : null;
                const tObj = towns.find((t) => t.id === tid);
                setEditedFields((prev) => {
                  const next = new Set(prev);
                  next.add("tv");
                  next.delete("area");
                  return next;
                });
                setPinConflict(null);
                onChange({
                  ...value,
                  town_village_id: tid,
                  mandal_id: tObj?.mandal_id ?? null,
                  area_id: null,
                });
              }}
            >
              <option value="">-- Select Town / Village --</option>
              {towns.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
            {villageMissingMandal && (
              <p className="mt-1 text-xs font-medium text-rose-500">
                Selected Town / Village has no mapped mandal and cannot be saved.
              </p>
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium cgs-muted">
              Area / Locality {areas.length > 0 ? "*" : "(optional)"}
            </label>
            {areas.length > 0 ? (
              <select
                className="cgs-input"
                value={value.area_id ?? ""}
                onChange={(e) => {
                  const aid = e.target.value ? Number(e.target.value) : null;
                  const aObj = areas.find((a) => a.id === aid);
                  setEditedFields((prev) => {
                    const next = new Set(prev);
                    next.add("area");
                    return next;
                  });
                  onChange({
                    ...value,
                    area_id: aid,
                    pincode:
                      aObj?.pincode && !value.pincode
                        ? aObj.pincode
                        : value.pincode,
                  });
                }}
              >
                <option value="">-- Select Area / Locality --</option>
                {areas.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                    {a.pincode ? ` (${a.pincode})` : ""}
                  </option>
                ))}
              </select>
            ) : (
              <p className="rounded-lg border border-dashed border-[var(--cgs-border)] px-3 py-2 text-xs cgs-muted">
                No sub-areas listed for this town/village (optional).
              </p>
            )}
          </div>
        </div>
      )}

      {summaryParts.length > 0 && (
        <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
          <span className="font-semibold">Address Summary: </span>
          <span>{summaryParts.join(", ")}</span>
        </div>
      )}
    </div>
  );
}
