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
  showFreeText?: boolean;
}

export function StructuredAddressPicker({
  value,
  onChange,
  showFreeText = true,
}: Props) {
  const [countries, setCountries] = useState<LocationOption[]>([]);
  const [states, setStates] = useState<LocationOption[]>([]);
  const [districts, setDistricts] = useState<LocationOption[]>([]);
  const [mandals, setMandals] = useState<LocationOption[]>([]);
  const [towns, setTowns] = useState<LocationOption[]>([]);
  const [areas, setAreas] = useState<LocationOption[]>([]);

  const [pinError, setPinError] = useState<string>("");
  const [pinInfo, setPinInfo] = useState<PincodeLookupResult | null>(null);
  const [pinConflict, setPinConflict] = useState<PincodeLookupResult | null>(
    null,
  );
  const [digipinWarning, setDigipinWarning] = useState<string>("");

  // Load countries on mount
  useEffect(() => {
    let active = true;
    apiFetch<{ countries: LocationOption[]; default_country_id: number | null }>(
      "/api/locations/countries",
    )
      .then((res) => {
        if (!active) return;
        setCountries(res.countries);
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

  // Load mandals and towns when district changes
  useEffect(() => {
    if (value.district_id === null) {
      setMandals([]);
      setTowns([]);
      setAreas([]);
      return;
    }
    let active = true;
    apiFetch<LocationOption[]>(
      `/api/locations/mandals?district_id=${value.district_id}`,
    )
      .then((list) => {
        if (active) setMandals(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.district_id]);

  useEffect(() => {
    if (value.district_id === null) {
      setTowns([]);
      return;
    }
    let active = true;
    const qs = new URLSearchParams({ district_id: String(value.district_id) });
    if (value.mandal_id !== null) qs.set("mandal_id", String(value.mandal_id));
    apiFetch<LocationOption[]>(`/api/locations/towns-villages?${qs.toString()}`)
      .then((list) => {
        if (active) setTowns(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.district_id, value.mandal_id]);

  // Load areas scoped to pincode/district/mandal/town
  useEffect(() => {
    if (value.district_id === null && !/^\d{6}$/.test(value.pincode)) {
      setAreas([]);
      return;
    }
    let active = true;
    const qs = new URLSearchParams();
    if (/^\d{6}$/.test(value.pincode) && pinInfo) {
      qs.set("pincode", value.pincode);
    } else {
      if (value.district_id !== null) qs.set("district_id", String(value.district_id));
      if (value.mandal_id !== null) qs.set("mandal_id", String(value.mandal_id));
      if (value.town_village_id !== null) qs.set("town_village_id", String(value.town_village_id));
    }
    apiFetch<LocationOption[]>(`/api/locations/areas?${qs.toString()}`)
      .then((list) => {
        if (active) setAreas(list);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [value.district_id, value.mandal_id, value.town_village_id, value.pincode, pinInfo]);

  // DIGIPIN check against selected area/district centroid
  useEffect(() => {
    const dp = value.digipin.trim();
    if (!dp) {
      setDigipinWarning("");
      return;
    }
    const areaObj = areas.find((a) => a.id === value.area_id);
    const distObj = districts.find((d) => d.id === value.district_id);
    const lat = areaObj?.latitude ?? distObj?.latitude ?? null;
    const lon = areaObj?.longitude ?? distObj?.longitude ?? null;
    const qs = new URLSearchParams({ digipin: dp });
    if (lat !== null && lat !== undefined && lon !== null && lon !== undefined) {
      qs.set("lat", String(lat));
      qs.set("lon", String(lon));
    }
    const timer = setTimeout(() => {
      apiFetch<{ warning?: string }>(`/api/locations/digipin-check?${qs.toString()}`)
        .then((res) => setDigipinWarning(res.warning || ""))
        .catch(() => {});
    }, 300);
    return () => clearTimeout(timer);
  }, [value.digipin, value.area_id, value.district_id, areas, districts]);

  const applyPincodeResult = (info: PincodeLookupResult, rawPin: string) => {
    const single = info.areas.length === 1 ? info.areas[0] : null;
    const distMatch = districts.find((d) => d.id === info.district_id);
    setPinConflict(null);
    setPinInfo(info);
    onChange({
      ...value,
      pincode: rawPin,
      country_id: info.country_id,
      state_id: info.state_id,
      district_id: info.district_id,
      district_name: distMatch?.name ?? info.district_name,
      mandal_id: single?.mandal_id ?? null,
      town_village_id: single?.town_village_id ?? null,
      area_id: single?.area_id ?? null,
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
      if (value.district_id !== null && value.district_id !== info.district_id) {
        setPinInfo(info);
        setPinConflict(info);
      } else {
        applyPincodeResult(info, cleaned);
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
  const selectedMandalName =
    mandals.find((m) => m.id === value.mandal_id)?.name ?? "";
  const selectedTownName =
    towns.find((t) => t.id === value.town_village_id)?.name ?? "";
  const selectedAreaName =
    areas.find((a) => a.id === value.area_id)?.name ?? "";
  const selectedStateName =
    states.find((s) => s.id === value.state_id)?.name ?? "";
  const selectedCountryName =
    countries.find((c) => c.id === value.country_id)?.name ?? "";

  const summaryParts = [
    value.house_no.trim(),
    value.street.trim(),
    value.landmark.trim(),
    selectedAreaName,
    selectedTownName,
    selectedMandalName,
    selectedDistName,
    selectedStateName,
    value.pincode.trim(),
    selectedCountryName,
    value.digipin.trim() ? `DIGIPIN: ${value.digipin.trim().toUpperCase()}` : "",
  ].filter(Boolean);

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2 text-sm font-semibold">
        <MapPin className="h-4 w-4 text-blue-500" />
        <span>Structured Address (Andhra Pradesh / India Post Directory)</span>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            6-Digit Pincode (auto-fills address)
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
              <strong>{pinConflict.district_name}</strong>, which differs from
              your selected district.
            </span>
          </div>
          <button
            type="button"
            onClick={() => applyPincodeResult(pinConflict, value.pincode)}
            className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
          >
            Use Pincode Location ({pinConflict.district_name})
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            Country
          </label>
          <select
            className="cgs-input"
            value={value.country_id ?? ""}
            onChange={(e) => {
              const cid = e.target.value ? Number(e.target.value) : null;
              setPinInfo(null);
              setPinConflict(null);
              onChange({
                ...value,
                country_id: cid,
                state_id: null,
                district_id: null,
                mandal_id: null,
                town_village_id: null,
                area_id: null,
                pincode: "",
              });
            }}
          >
            {countries.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="mb-1 block text-xs font-medium cgs-muted">
            State
          </label>
          <select
            className="cgs-input"
            value={value.state_id ?? ""}
            onChange={(e) => {
              const sid = e.target.value ? Number(e.target.value) : null;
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

      {value.district_id !== null && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          {mandals.length > 0 && (
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Sub-district / Mandal
              </label>
              <select
                className="cgs-input"
                value={value.mandal_id ?? ""}
                onChange={(e) =>
                  onChange({
                    ...value,
                    mandal_id: e.target.value ? Number(e.target.value) : null,
                    town_village_id: null,
                    area_id: null,
                  })
                }
              >
                <option value="">-- All / Select Mandal --</option>
                {mandals.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          {towns.length > 0 && (
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Town / Village
              </label>
              <select
                className="cgs-input"
                value={value.town_village_id ?? ""}
                onChange={(e) =>
                  onChange({
                    ...value,
                    town_village_id: e.target.value
                      ? Number(e.target.value)
                      : null,
                    area_id: null,
                  })
                }
              >
                <option value="">-- All / Select Town or Village --</option>
                {towns.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          {areas.length > 0 && (
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Area / Locality (Post Office)
              </label>
              <select
                className="cgs-input"
                value={value.area_id ?? ""}
                onChange={(e) => {
                  const aid = e.target.value ? Number(e.target.value) : null;
                  const aObj = areas.find((a) => a.id === aid);
                  onChange({
                    ...value,
                    area_id: aid,
                    pincode: aObj?.pincode ? aObj.pincode : value.pincode,
                  });
                }}
              >
                <option value="">-- Select Area --</option>
                {areas.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                    {a.pincode ? ` (${a.pincode})` : ""}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>
      )}

      {showFreeText && (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                House / Door / Flat Number (optional)
              </label>
              <input
                type="text"
                maxLength={80}
                value={value.house_no}
                onChange={(e) =>
                  onChange({ ...value, house_no: e.target.value })
                }
                placeholder="e.g. D.No. 4-12 / Flat 202"
                className="cgs-input"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Street / Colony / Road (optional if Landmark given)
              </label>
              <input
                type="text"
                maxLength={150}
                value={value.street}
                onChange={(e) => onChange({ ...value, street: e.target.value })}
                placeholder="e.g. Arundelpet 2nd Line"
                className="cgs-input"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Landmark / Locality Description (required if no Street)
              </label>
              <input
                type="text"
                maxLength={200}
                value={value.landmark}
                onChange={(e) =>
                  onChange({ ...value, landmark: e.target.value })
                }
                placeholder="e.g. Opposite ZP High School / Near Water Tank"
                className="cgs-input"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                DIGIPIN (optional, 10 chars)
              </label>
              <input
                type="text"
                maxLength={14}
                value={value.digipin}
                onChange={(e) =>
                  onChange({ ...value, digipin: e.target.value })
                }
                placeholder="e.g. 4T396F42L7"
                className="cgs-input"
              />
            </div>
          </div>

          {digipinWarning && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-xs text-amber-700 dark:text-amber-300">
              {digipinWarning}
            </div>
          )}

          {summaryParts.length > 0 && (
            <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
              <span className="font-semibold">Address Summary: </span>
              <span>{summaryParts.join(", ")}</span>
            </div>
          )}
        </>
      )}
    </div>
  );
}
