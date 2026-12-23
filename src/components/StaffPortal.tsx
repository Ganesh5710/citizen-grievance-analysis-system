"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertOctagon,
  BrainCircuit,
  Building2,
  ClipboardCheck,
  Download,
  Gavel,
  GitMerge,
  ListFilter,
  TrendingUp,
  Users,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { Complaint, Department, LocationOption, User } from "@/lib/types";
import { Badge, priorityVariant, statusVariant } from "./Badge";
import { ComplaintDetailModal } from "./ComplaintDetailModal";

interface Props {
  user: User;
}

type StaffTab =
  | "complaints"
  | "escalations"
  | "review"
  | "appeals"
  | "oversight"
  | "staff"
  | "governance"
  | "analytics";

export function StaffPortal({ user }: Props) {
  const [tab, setTab] = useState<StaffTab>("complaints");
  const [departments, setDepartments] = useState<Department[]>([]);
  const [districts, setDistricts] = useState<LocationOption[]>([]);

  // Complaints Queue
  const [complaints, setComplaints] = useState<Complaint[]>([]);
  const [kpis, setKpis] = useState({
    total: 0,
    open: 0,
    awaiting_assignment: 0,
    resolved: 0,
    overdue: 0,
  });
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("All");
  const [priorityFilter, setPriorityFilter] = useState("All");
  const [deptFilter, setDeptFilter] = useState("All");
  const [overdueOnly, setOverdueOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [totalCount, setTotalCount] = useState(0);
  const [activeId, setActiveId] = useState<number | null>(null);

  // Merge duplicates
  const [mergePrimaryId, setMergePrimaryId] = useState("");
  const [mergeDupIds, setMergeDupIds] = useState("");
  const [mergeReason, setMergeReason] = useState("");
  const [mergeMsg, setMergeMsg] = useState("");

  // Review Queue
  const [reviewItems, setReviewItems] = useState<
    Array<{
      id: number;
      complaint_id: number;
      incident_id: string;
      reason: string;
      status: string;
      current_department_name: string;
      ml_suggested_department?: string | null;
      ml_confidence?: number | null;
      suggested_department_name?: string;
      confidence?: number;
      complaint_text: string;
    }>
  >([]);

  // Appeals
  const [appeals, setAppeals] = useState<
    Array<{
      id: number;
      incident_id: string;
      department_name: string;
      district_name: string;
      reason: string;
      status: string;
      created_at: string;
    }>
  >([]);

  // Oversight
  const [oversight, setOversight] = useState<{
    admin_metrics: Array<Record<string, unknown>>;
    vacancies: Record<string, unknown>;
  } | null>(null);
  const [rankings, setRankings] = useState<{
    districts: Array<Record<string, unknown>>;
    mandals: Array<Record<string, unknown>>;
  }>({ districts: [], mandals: [] });

  // Staff / Users / Invite
  const [users, setUsers] = useState<User[]>([]);
  const [invEmail, setInvEmail] = useState("");
  const [invName, setInvName] = useState("");
  const [invPhone, setInvPhone] = useState("");
  const [invEmpCode, setInvEmpCode] = useState("");
  const [invDeptId, setInvDeptId] = useState<number | "">("");
  const [invDistId, setInvDistId] = useState<number | "">(
    user.district_id ?? "",
  );
  const [invMandalId, setInvMandalId] = useState<number | "">(
    user.mandal_id ?? "",
  );
  const [invMandals, setInvMandals] = useState<LocationOption[]>([]);
  const [invResult, setInvResult] = useState("");

  // Governance (State Head / Super Admin)
  const [locStats, setLocStats] = useState<Record<string, number> | null>(null);
  const [slaPolicies, setSlaPolicies] = useState<
    Array<{
      department_id: number;
      department_name?: string;
      priority: string;
      target_hours: number;
    }>
  >([]);
  const [mlModels, setMlModels] = useState<Array<Record<string, unknown>>>([]);
  const [newDeptName, setNewDeptName] = useState("");
  const [newDeptDesc, setNewDeptDesc] = useState("");
  const [newUrbanName, setNewUrbanName] = useState("");
  const [govMsg, setGovMsg] = useState("");

  // Village Coverage (Admin)
  const [coverageRows, setCoverageRows] = useState<
    Array<{
      town_village_id: number;
      village_name: string;
      size_category: string;
      target_employees: number;
      assigned_count: number;
      vacancy_gap: number;
    }>
  >([]);

  // Analytics & Forecast
  const [perfData, setPerfData] = useState<Record<string, unknown> | null>(null);
  const [forecastData, setForecastData] = useState<{
    history: Array<{ week_start: string; volume: number }>;
    forecast: Array<{ week_start: string; predicted_volume: number; predicted?: number }>;
  } | null>(null);
  const [anomalies, setAnomalies] = useState<Array<Record<string, unknown>>>(
    [],
  );

  const canManageUsers = ["admin", "super_admin", "state_head"].includes(
    user.role,
  );
  const canOversight = ["super_admin", "state_head"].includes(user.role);
  const isAdminOrSA = user.role === "admin" || user.role === "super_admin";
  const isStateHead = user.role === "state_head";

  useEffect(() => {
    apiFetch<Department[]>("/api/public/departments")
      .then(setDepartments)
      .catch(() => {});
    apiFetch<LocationOption[]>("/api/locations/districts")
      .then(setDistricts)
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (invDistId === "") {
      setInvMandals([]);
      return;
    }
    apiFetch<LocationOption[]>(`/api/locations/mandals?district_id=${invDistId}`)
      .then(setInvMandals)
      .catch(() => {});
  }, [invDistId]);

  const loadComplaints = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        page: String(page),
        page_size: "25",
      });
      if (statusFilter !== "All") qs.set("status", statusFilter);
      if (priorityFilter !== "All") qs.set("priority", priorityFilter);
      if (deptFilter !== "All") qs.set("department", deptFilter);
      if (overdueOnly || tab === "escalations") qs.set("overdue_only", "true");
      if (search.trim()) qs.set("search", search.trim());

      const res = await apiFetch<{
        items: Complaint[];
        total: number;
        kpis: {
          total: number;
          open: number;
          awaiting_assignment: number;
          resolved: number;
          overdue: number;
        };
      }>(`/api/complaints?${qs.toString()}`);
      setComplaints(res.items);
      setTotalCount(res.total);
      setKpis(res.kpis);
    } catch {
      // ignore transient poll error
    }
  }, [page, statusFilter, priorityFilter, deptFilter, overdueOnly, search, tab]);

  useEffect(() => {
    void loadComplaints();
    const id = setInterval(() => void loadComplaints(), 30000);
    return () => clearInterval(id);
  }, [loadComplaints]);

  const loadTabData = useCallback(async () => {
    try {
      if (tab === "review" && (isAdminOrSA || isStateHead)) {
        const res = await apiFetch<{ items: typeof reviewItems }>(
          "/api/admin/review-queue",
        );
        setReviewItems(res.items);
      } else if (tab === "appeals" && canOversight) {
        const res = await apiFetch<typeof appeals>("/api/admin/appeals");
        setAppeals(res);
      } else if (tab === "oversight" && canOversight) {
        const [ov, rk] = await Promise.all([
          apiFetch<typeof oversight>("/api/admin/oversight"),
          apiFetch<typeof rankings>("/api/analytics/rankings"),
        ]);
        setOversight(ov);
        setRankings(rk);
      } else if (tab === "staff" && canManageUsers) {
        const uList = await apiFetch<User[]>("/api/admin/users");
        setUsers(uList);
        if (user.role === "admin") {
          const cov = await apiFetch<typeof coverageRows>(
            "/api/locations/village-coverage",
          );
          setCoverageRows(cov);
        }
      } else if (tab === "governance" && (isStateHead || user.role === "super_admin")) {
        const [ls, sla, ml, depts] = await Promise.all([
          apiFetch<Record<string, number>>("/api/locations/stats"),
          apiFetch<typeof slaPolicies>("/api/admin/sla-policies"),
          apiFetch<Array<Record<string, unknown>>>("/api/admin/ml-models"),
          apiFetch<Department[]>("/api/admin/departments"),
        ]);
        setLocStats(ls);
        setSlaPolicies(sla);
        setMlModels(ml);
        setDepartments(depts);
      } else if (tab === "analytics") {
        const [perf, fc, anom] = await Promise.all([
          apiFetch<Record<string, unknown>>("/api/analytics/performance"),
          apiFetch<typeof forecastData>("/api/analytics/forecast"),
          apiFetch<Array<Record<string, unknown>>>("/api/analytics/anomalies"),
        ]);
        setPerfData(perf);
        setForecastData(fc);
        setAnomalies(anom);
      }
    } catch {
      // ignore
    }
  }, [tab, isAdminOrSA, isStateHead, canOversight, canManageUsers, user.role]);

  useEffect(() => {
    void loadTabData();
  }, [loadTabData]);

  const tabs: Array<{ id: StaffTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
    { id: "complaints", label: "Complaints", icon: ListFilter },
    { id: "escalations", label: `Escalations (${kpis.overdue})`, icon: AlertOctagon },
  ];
  if (isAdminOrSA || isStateHead) {
    tabs.push({ id: "review", label: "Review Queue", icon: ClipboardCheck });
  }
  if (canOversight) {
    tabs.push({ id: "appeals", label: "Appeals", icon: Gavel });
    tabs.push({ id: "oversight", label: "Oversight & Rankings", icon: Activity });
  }
  if (canManageUsers) {
    tabs.push({
      id: "staff",
      label:
        user.role === "admin"
          ? "Employees & Villages"
          : user.role === "super_admin"
            ? "Mandal Admins"
            : "District Super Admins",
      icon: Users,
    });
  }
  if (isStateHead || user.role === "super_admin") {
    tabs.push({
      id: "governance",
      label: isStateHead ? "Global Config & ML" : "Urban Bodies & Policies",
      icon: Building2,
    });
  }
  tabs.push({ id: "analytics", label: "Performance & Forecast", icon: TrendingUp });

  const childRole =
    user.role === "state_head"
      ? "super_admin"
      : user.role === "super_admin"
        ? "admin"
        : "employee";

  return (
    <div className="space-y-5">
      <div className="cgs-card p-5">
        <h2 className="text-xl font-bold">
          {user.role === "state_head"
            ? "State Head Governance Portal"
            : user.role === "super_admin"
              ? "District Super Admin Command Center"
              : user.role === "admin"
                ? "Mandal / Urban Admin Dashboard"
                : "Employee Task Dashboard"}
        </h2>
        <p className="mt-1 text-xs cgs-muted">
          <strong>{user.full_name}</strong>
          {user.department ? ` | Department: ${user.department}` : ""}
          {user.district || user.district_name
            ? ` | District: ${user.district || user.district_name}`
            : ""}
          {user.mandal || user.mandal_name
            ? ` | Mandal: ${user.mandal || user.mandal_name}`
            : ""}
          {isStateHead ? " | Read-Only on Complaints" : ""}
        </p>
      </div>

      {/* Live 30s KPI strip */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <div className="cgs-card p-3">
          <div className="text-xs cgs-muted">Total Scoped</div>
          <div className="text-xl font-bold">{kpis.total}</div>
        </div>
        <div className="cgs-card p-3">
          <div className="text-xs cgs-muted">Open</div>
          <div className="text-xl font-bold">{kpis.open}</div>
        </div>
        <div className="cgs-card p-3">
          <div className="text-xs cgs-muted">Awaiting Assignment</div>
          <div className="text-xl font-bold text-amber-500">
            {kpis.awaiting_assignment}
          </div>
        </div>
        <div className="cgs-card p-3">
          <div className="text-xs cgs-muted">Resolved / Closed</div>
          <div className="text-xl font-bold text-emerald-500">
            {kpis.resolved}
          </div>
        </div>
        <div className="cgs-card p-3">
          <div className="text-xs cgs-muted">SLA Overdue</div>
          <div className="text-xl font-bold text-rose-500">{kpis.overdue}</div>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-[var(--cgs-border)] pb-3">
        {tabs.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium ${
              tab === id
                ? "bg-blue-600 text-white"
                : "cgs-muted hover:bg-[var(--cgs-surface-muted)]"
            }`}
          >
            <Icon className="h-3.5 w-3.5" />
            {label}
          </button>
        ))}
      </div>

      {(tab === "complaints" || tab === "escalations") && (
        <div className="space-y-4">
          <div className="cgs-card p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap gap-2">
                <input
                  type="text"
                  placeholder="Search ID, text, address, citizen..."
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setPage(1);
                  }}
                  className="cgs-input w-56"
                />
                <select
                  className="cgs-input w-40"
                  value={statusFilter}
                  onChange={(e) => {
                    setStatusFilter(e.target.value);
                    setPage(1);
                  }}
                >
                  {[
                    "All",
                    "Awaiting Assignment",
                    "Assigned",
                    "In Progress",
                    "Resolved",
                    "Closed",
                    "Reopened",
                    "Escalated",
                  ].map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
                <select
                  className="cgs-input w-32"
                  value={priorityFilter}
                  onChange={(e) => {
                    setPriorityFilter(e.target.value);
                    setPage(1);
                  }}
                >
                  {["All", "High", "Medium", "Low"].map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
                <select
                  className="cgs-input w-44"
                  value={deptFilter}
                  onChange={(e) => {
                    setDeptFilter(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="All">All Departments</option>
                  {departments.map((d) => (
                    <option key={d.id} value={d.name}>
                      {d.name}
                    </option>
                  ))}
                </select>
                {tab === "complaints" && (
                  <label className="flex items-center gap-1.5 text-xs">
                    <input
                      type="checkbox"
                      checked={overdueOnly}
                      onChange={(e) => setOverdueOnly(e.target.checked)}
                    />
                    Overdue only
                  </label>
                )}
              </div>

              {user.role !== "employee" && (
                <div className="flex flex-wrap gap-1.5">
                  <a
                    href="/api/complaints/export/csv"
                    className="inline-flex items-center gap-1 rounded border border-[var(--cgs-border)] px-2.5 py-1.5 text-xs font-medium"
                  >
                    <Download className="h-3 w-3" /> CSV
                  </a>
                  <a
                    href="/api/complaints/export/xlsx"
                    className="inline-flex items-center gap-1 rounded border border-[var(--cgs-border)] px-2.5 py-1.5 text-xs font-medium"
                  >
                    <Download className="h-3 w-3" /> XLSX
                  </a>
                  <a
                    href="/api/complaints/export/pdf"
                    className="inline-flex items-center gap-1 rounded border border-[var(--cgs-border)] px-2.5 py-1.5 text-xs font-medium"
                  >
                    <Download className="h-3 w-3" /> PDF
                  </a>
                </div>
              )}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                  <tr>
                    <th className="py-2 pr-3">ID</th>
                    <th className="py-2 pr-3">Ticket</th>
                    <th className="py-2 pr-3">Dept</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Priority</th>
                    <th className="py-2 pr-3">Location</th>
                    <th className="py-2 pr-3">Assigned</th>
                    <th className="py-2">Open</th>
                  </tr>
                </thead>
                <tbody>
                  {complaints.map((c) => (
                    <tr
                      key={c.id}
                      className="border-b border-[var(--cgs-border)]/50"
                    >
                      <td className="py-2 pr-3 cgs-muted">{c.id}</td>
                      <td className="py-2 pr-3 font-mono font-semibold">
                        {c.incident_id}
                      </td>
                      <td className="py-2 pr-3">{c.department}</td>
                      <td className="py-2 pr-3">
                        <div className="flex items-center gap-1">
                          <Badge
                            label={c.status}
                            variant={statusVariant(c.status)}
                          />
                          {c.is_overdue && <Badge label="Overdue" variant="red" />}
                        </div>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge
                          label={c.priority}
                          variant={priorityVariant(c.priority)}
                        />
                      </td>
                      <td className="py-2 pr-3 max-w-[180px] truncate">
                        {c.mandal_name || c.district_name || "-"}
                      </td>
                      <td className="py-2 pr-3">
                        {c.assigned_employee_name || (
                          <span className="cgs-muted">Unassigned</span>
                        )}
                      </td>
                      <td className="py-2">
                        <button
                          type="button"
                          onClick={() => setActiveId(c.id)}
                          className="rounded bg-blue-600 px-2.5 py-1 text-xs font-semibold text-white"
                        >
                          Manage
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {totalCount > 25 && (
              <div className="flex items-center justify-between text-xs cgs-muted">
                <span>
                  Showing {(page - 1) * 25 + 1}–
                  {Math.min(page * 25, totalCount)} of {totalCount}
                </span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => p - 1)}
                    className="rounded border border-[var(--cgs-border)] px-2.5 py-1 disabled:opacity-40"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={page * 25 >= totalCount}
                    onClick={() => setPage((p) => p + 1)}
                    className="rounded border border-[var(--cgs-border)] px-2.5 py-1 disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>

          {isAdminOrSA && tab === "complaints" && (
            <div className="cgs-card p-4 space-y-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold">
                <GitMerge className="h-4 w-4 text-blue-500" />
                <span>Merge Duplicate Complaints</span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-4">
                <input
                  type="text"
                  placeholder="Primary numeric ID (e.g. 12)"
                  value={mergePrimaryId}
                  onChange={(e) => setMergePrimaryId(e.target.value)}
                  className="cgs-input"
                />
                <input
                  type="text"
                  placeholder="Duplicate IDs (comma-sep: 13,14)"
                  value={mergeDupIds}
                  onChange={(e) => setMergeDupIds(e.target.value)}
                  className="cgs-input"
                />
                <input
                  type="text"
                  placeholder="Merge reason (min 5 chars)"
                  value={mergeReason}
                  onChange={(e) => setMergeReason(e.target.value)}
                  className="cgs-input"
                />
                <button
                  type="button"
                  onClick={async () => {
                    setMergeMsg("");
                    try {
                      const dups = mergeDupIds
                        .split(",")
                        .map((s) => Number(s.trim()))
                        .filter((n) => Number.isFinite(n) && n > 0);
                      await apiFetch("/api/complaints/merge", {
                        method: "POST",
                        body: JSON.stringify({
                          primary_id: Number(mergePrimaryId),
                          duplicate_ids: dups,
                          reason: mergeReason,
                        }),
                      });
                      setMergeMsg("Complaints merged.");
                      setMergePrimaryId("");
                      setMergeDupIds("");
                      setMergeReason("");
                      void loadComplaints();
                    } catch (e) {
                      setMergeMsg(
                        e instanceof Error ? e.message : "Merge failed.",
                      );
                    }
                  }}
                  className="rounded-lg bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white"
                >
                  Merge Group
                </button>
              </div>
              {mergeMsg && <p className="text-xs text-blue-500">{mergeMsg}</p>}
            </div>
          )}
        </div>
      )}

      {tab === "review" && (
        <div className="cgs-card p-4 space-y-3">
          <h3 className="text-base font-semibold">
            ML &amp; Moderation Review Queue ({reviewItems.length})
          </h3>
          {reviewItems.length === 0 ? (
            <p className="text-xs cgs-muted">No pending review items.</p>
          ) : (
            <div className="space-y-3">
              {reviewItems.map((r) => {
                const mlDept = r.ml_suggested_department ?? r.suggested_department_name;
                const mlConf = r.ml_confidence ?? r.confidence ?? 0;
                return (
                <div
                  key={r.id}
                  className="rounded-lg border border-[var(--cgs-border)] p-3 text-xs space-y-2"
                >
                  <div className="flex flex-wrap justify-between gap-2">
                    <span>
                      <strong>{r.incident_id}</strong> — Reason:{" "}
                      <Badge label={r.reason} variant="amber" />
                    </span>
                    <span className="cgs-muted">
                      Current: {r.current_department_name}
                      {mlDept
                        ? ` | ML: ${mlDept} (${Math.round(Number(mlConf) * 100)}%)`
                        : ""}
                    </span>
                  </div>
                  <p>{r.complaint_text}</p>
                  {isAdminOrSA && (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/admin/review-queue/${r.id}/resolve`, {
                            method: "POST",
                            body: JSON.stringify({
                              action: "Keep Citizen",
                              note: "Verified by staff",
                            }),
                          });
                          void loadTabData();
                        }}
                        className="rounded bg-slate-700 px-2.5 py-1 text-white"
                      >
                        Keep Citizen Dept
                      </button>
                      {mlDept && (
                        <button
                          type="button"
                          onClick={async () => {
                            await apiFetch(
                              `/api/admin/review-queue/${r.id}/resolve`,
                              {
                                method: "POST",
                                body: JSON.stringify({
                                  action: "Accept ML",
                                  note: "Accepted ML category",
                                }),
                              },
                            );
                            void loadTabData();
                          }}
                          className="rounded bg-blue-600 px-2.5 py-1 text-white"
                        >
                          Accept ML ({mlDept})
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/admin/review-queue/${r.id}/resolve`, {
                            method: "POST",
                            body: JSON.stringify({
                              action: "Confirmed Spam",
                              note: "Confirmed spam in review queue",
                            }),
                          });
                          void loadTabData();
                        }}
                        className="rounded bg-rose-600 px-2.5 py-1 text-white"
                      >
                        Confirm Spam
                      </button>
                    </div>
                  )}
                </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {tab === "appeals" && (
        <div className="cgs-card p-4 space-y-3">
          <h3 className="text-base font-semibold">
            Citizen Appeals ({appeals.length})
          </h3>
          {appeals.length === 0 ? (
            <p className="text-xs cgs-muted">No pending appeals.</p>
          ) : (
            <div className="space-y-3">
              {appeals.map((a) => (
                <div
                  key={a.id}
                  className="rounded-lg border border-[var(--cgs-border)] p-3 text-xs space-y-2"
                >
                  <div className="flex justify-between">
                    <strong>
                      {a.incident_id} ({a.department_name} — {a.district_name})
                    </strong>
                    <Badge label={a.status} variant={statusVariant(a.status)} />
                  </div>
                  <p>{a.reason}</p>
                  {user.role === "super_admin" && a.status === "Pending" && (
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/complaints/appeals/${a.id}/decide`, {
                            method: "POST",
                            body: JSON.stringify({
                              decision: "Upheld_Reopened",
                              decision_note: "Appeal upheld by District Super Admin",
                            }),
                          });
                          void loadTabData();
                        }}
                        className="rounded bg-emerald-600 px-3 py-1 text-white"
                      >
                        Uphold &amp; Reopen
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/complaints/appeals/${a.id}/decide`, {
                            method: "POST",
                            body: JSON.stringify({
                              decision: "Rejected",
                              decision_note: "Original closure upheld after review",
                            }),
                          });
                          void loadTabData();
                        }}
                        className="rounded bg-rose-600 px-3 py-1 text-white"
                      >
                        Reject Appeal
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === "oversight" && (
        <div className="space-y-4">
          {isStateHead && rankings.districts.length > 0 && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">
                Statewide District Performance &amp; Vacancy Rankings
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                    <tr>
                      <th className="py-2 pr-3">District</th>
                      <th className="py-2 pr-3">Total</th>
                      <th className="py-2 pr-3">Open</th>
                      <th className="py-2 pr-3">Overdue</th>
                      <th className="py-2 pr-3">SLA %</th>
                      <th className="py-2 pr-3">Super Admins</th>
                      <th className="py-2">Vacant Mandals</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rankings.districts.map((r, i) => (
                      <tr
                        key={i}
                        className="border-b border-[var(--cgs-border)]/50"
                      >
                        <td className="py-2 pr-3 font-medium">
                          {String(r.district)}
                        </td>
                        <td className="py-2 pr-3">{String(r.total)}</td>
                        <td className="py-2 pr-3">{String(r.open)}</td>
                        <td className="py-2 pr-3 text-rose-500">
                          {String(r.overdue)}
                        </td>
                        <td className="py-2 pr-3">
                          {String(r.sla_compliance_pct)}%
                        </td>
                        <td className="py-2 pr-3">
                          {String(r.active_super_admins)}
                        </td>
                        <td className="py-2">{String(r.vacant_mandals)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {rankings.mandals.length > 0 && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">
                Mandal Performance &amp; Staffing Rankings
              </h3>
              <div className="overflow-x-auto max-h-80">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                    <tr>
                      <th className="py-2 pr-3">District</th>
                      <th className="py-2 pr-3">Mandal</th>
                      <th className="py-2 pr-3">Total</th>
                      <th className="py-2 pr-3">Overdue</th>
                      <th className="py-2 pr-3">SLA %</th>
                      <th className="py-2 pr-3">Admins</th>
                      <th className="py-2">Employees</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rankings.mandals.slice(0, 50).map((m, i) => (
                      <tr
                        key={i}
                        className="border-b border-[var(--cgs-border)]/50"
                      >
                        <td className="py-2 pr-3">{String(m.district || "")}</td>
                        <td className="py-2 pr-3 font-medium">
                          {String(m.mandal || "")}
                        </td>
                        <td className="py-2 pr-3">{String(m.total ?? 0)}</td>
                        <td className="py-2 pr-3 text-rose-500">
                          {String(m.overdue ?? 0)}
                        </td>
                        <td className="py-2 pr-3">
                          {String(m.sla_compliance_pct ?? 100)}%
                        </td>
                        <td className="py-2 pr-3">
                          {String(m.active_admins ?? 0)}
                        </td>
                        <td className="py-2">
                          {String(m.active_employees ?? 0)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {oversight && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">
                Subordinate Jurisdiction Metrics ({oversight.admin_metrics.length})
              </h3>
              <pre className="max-h-60 overflow-auto rounded bg-[var(--cgs-surface-muted)]/60 p-3 text-[11px]">
                {JSON.stringify(oversight.admin_metrics.slice(0, 20), null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {tab === "staff" && canManageUsers && (
        <div className="space-y-4">
          {/* Invite 1 tier below */}
          <div className="cgs-card p-4 space-y-3">
            <h3 className="text-sm font-semibold">
              Invite {childRole.replace("_", " ").toUpperCase()} (1 Tier Down)
            </h3>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <input
                type="email"
                placeholder="Official Email"
                value={invEmail}
                onChange={(e) => setInvEmail(e.target.value)}
                className="cgs-input"
              />
              <input
                type="text"
                placeholder="Full Name"
                value={invName}
                onChange={(e) => setInvName(e.target.value)}
                className="cgs-input"
              />
              <input
                type="text"
                placeholder="Mobile (10-digit)"
                value={invPhone}
                onChange={(e) => setInvPhone(e.target.value)}
                className="cgs-input"
              />
              <input
                type="text"
                placeholder="Employee / Officer ID"
                value={invEmpCode}
                onChange={(e) => setInvEmpCode(e.target.value)}
                className="cgs-input"
              />
              <select
                className="cgs-input"
                value={invDistId}
                onChange={(e) =>
                  setInvDistId(e.target.value ? Number(e.target.value) : "")
                }
                disabled={user.district_id !== null && user.district_id !== undefined}
              >
                <option value="">-- District --</option>
                {districts.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>

              {childRole !== "super_admin" && (
                <select
                  className="cgs-input"
                  value={invMandalId}
                  onChange={(e) =>
                    setInvMandalId(
                      e.target.value ? Number(e.target.value) : "",
                    )
                  }
                  disabled={user.mandal_id !== null && user.mandal_id !== undefined}
                >
                  <option value="">-- Mandal --</option>
                  {invMandals.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name}
                    </option>
                  ))}
                </select>
              )}

              {childRole === "employee" && (
                <select
                  className="cgs-input"
                  value={invDeptId}
                  onChange={(e) =>
                    setInvDeptId(e.target.value ? Number(e.target.value) : "")
                  }
                >
                  <option value="">-- Department --</option>
                  {departments.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name}
                    </option>
                  ))}
                </select>
              )}
            </div>
            <button
              type="button"
              onClick={async () => {
                setInvResult("");
                try {
                  const res = await apiFetch<{
                    setup_url: string;
                    username: string;
                  }>("/api/admin/invite", {
                    method: "POST",
                    body: JSON.stringify({
                      email: invEmail,
                      full_name: invName,
                      phone: invPhone,
                      employee_id: invEmpCode,
                      role: childRole,
                      department_id: invDeptId === "" ? null : invDeptId,
                      district_id: invDistId === "" ? null : invDistId,
                      mandal_id: invMandalId === "" ? null : invMandalId,
                    }),
                  });
                  setInvResult(
                    `Invited @${res.username}. Setup link: ${res.setup_url}`,
                  );
                  setInvEmail("");
                  setInvName("");
                  void loadTabData();
                } catch (e) {
                  setInvResult(
                    e instanceof Error ? e.message : "Invite failed.",
                  );
                }
              }}
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white"
            >
              Send Setup Invite
            </button>
            {invResult && (
              <div className="rounded bg-blue-500/10 p-2 text-xs break-all">
                {invResult}
              </div>
            )}
          </div>

          {user.role === "admin" && coverageRows.length > 0 && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">
                Village Coverage Targets
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                    <tr>
                      <th className="py-2 pr-3">Village / Town</th>
                      <th className="py-2 pr-3">Size</th>
                      <th className="py-2 pr-3">Target</th>
                      <th className="py-2 pr-3">Active</th>
                      <th className="py-2">Gap</th>
                    </tr>
                  </thead>
                  <tbody>
                    {coverageRows.map((r) => (
                      <tr
                        key={r.town_village_id}
                        className="border-b border-[var(--cgs-border)]/50"
                      >
                        <td className="py-2 pr-3 font-medium">
                          {r.village_name}
                        </td>
                        <td className="py-2 pr-3">{r.size_category}</td>
                        <td className="py-2 pr-3">{r.target_employees}</td>
                        <td className="py-2 pr-3">{r.assigned_count}</td>
                        <td className="py-2">{r.vacancy_gap}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="cgs-card p-4 space-y-2">
            <h3 className="text-sm font-semibold">
              Scoped Users ({users.length})
            </h3>
            <div className="overflow-x-auto max-h-96">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                  <tr>
                    <th className="py-2 pr-3">Username</th>
                    <th className="py-2 pr-3">Name</th>
                    <th className="py-2 pr-3">Role</th>
                    <th className="py-2 pr-3">Scope</th>
                    <th className="py-2 pr-3">Active</th>
                    <th className="py-2">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => (
                    <tr
                      key={u.id}
                      className="border-b border-[var(--cgs-border)]/50"
                    >
                      <td className="py-2 pr-3 font-mono">{u.username}</td>
                      <td className="py-2 pr-3">{u.full_name}</td>
                      <td className="py-2 pr-3">{u.role}</td>
                      <td className="py-2 pr-3 cgs-muted">
                        {u.mandal_name || u.district_name || u.department || "-"}
                      </td>
                      <td className="py-2 pr-3">
                        <Badge
                          label={u.is_active ? "Active" : "Inactive"}
                          variant={u.is_active ? "green" : "red"}
                        />
                      </td>
                      <td className="py-2 flex gap-2">
                        {u.role === childRole && u.id !== user.id && (
                          <button
                            type="button"
                            onClick={async () => {
                              await apiFetch(`/api/admin/users/${u.id}/active`, {
                                method: "PATCH",
                                body: JSON.stringify({
                                  is_active: !Boolean(u.is_active),
                                }),
                              });
                              void loadTabData();
                            }}
                            className="rounded border border-[var(--cgs-border)] px-2 py-0.5 text-[11px]"
                          >
                            {u.is_active ? "Deactivate" : "Reactivate"}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {tab === "governance" && (
        <div className="space-y-4">
          {govMsg && (
            <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
              {govMsg}
            </div>
          )}

          {user.role === "super_admin" && (
            <div className="cgs-card p-4 space-y-3">
              <h3 className="text-sm font-semibold">
                Register Urban Body &amp; District Self-Claim Policy
              </h3>
              <div className="flex flex-wrap gap-2">
                <input
                  type="text"
                  placeholder="Urban Body name (e.g. Guntur Municipal Corp)"
                  value={newUrbanName}
                  onChange={(e) => setNewUrbanName(e.target.value)}
                  className="cgs-input max-w-sm"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const did = user.district_id ?? districts[0]?.id;
                    if (!did) return;
                    try {
                      await apiFetch("/api/locations/urban-bodies", {
                        method: "POST",
                        body: JSON.stringify({
                          district_id: did,
                          name: newUrbanName,
                        }),
                      });
                      setGovMsg("Urban body added.");
                      setNewUrbanName("");
                    } catch (e) {
                      setGovMsg(e instanceof Error ? e.message : "Failed");
                    }
                  }}
                  className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                >
                  Add Urban Body
                </button>
              </div>
            </div>
          )}

          {isStateHead && (
            <>
              <div className="cgs-card p-4 space-y-3">
                <h3 className="text-sm font-semibold">Departments Management</h3>
                <div className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    placeholder="New Department Name"
                    value={newDeptName}
                    onChange={(e) => setNewDeptName(e.target.value)}
                    className="cgs-input max-w-xs"
                  />
                  <input
                    type="text"
                    placeholder="Description"
                    value={newDeptDesc}
                    onChange={(e) => setNewDeptDesc(e.target.value)}
                    className="cgs-input max-w-sm"
                  />
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        await apiFetch("/api/admin/departments", {
                          method: "POST",
                          body: JSON.stringify({
                            name: newDeptName,
                            description: newDeptDesc,
                          }),
                        });
                        setNewDeptName("");
                        setNewDeptDesc("");
                        setGovMsg("Department created.");
                        void loadTabData();
                      } catch (e) {
                        setGovMsg(e instanceof Error ? e.message : "Failed");
                      }
                    }}
                    className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                  >
                    Create Department
                  </button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {departments.map((d) => (
                    <span
                      key={d.id}
                      className="rounded-full border border-[var(--cgs-border)] px-3 py-1 text-xs"
                    >
                      {d.name} ({d.is_active ? "Active" : "Inactive"})
                    </span>
                  ))}
                </div>
              </div>

              <div className="cgs-card p-4 space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-semibold">
                    Locations Directory (AP / India Post / LGD)
                  </h3>
                  <button
                    type="button"
                    onClick={async () => {
                      await apiFetch("/api/locations/reload", {
                        method: "POST",
                      });
                      setGovMsg("Location directory reloaded.");
                      void loadTabData();
                    }}
                    className="rounded bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white"
                  >
                    Reload AP Directory
                  </button>
                </div>
                {locStats && (
                  <pre className="text-xs cgs-muted">
                    {JSON.stringify(locStats)}
                  </pre>
                )}
              </div>

              <div className="cgs-card p-4 space-y-3">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-1.5 text-sm font-semibold">
                    <BrainCircuit className="h-4 w-4 text-blue-500" />
                    <span>ML Models Registry ({mlModels.length})</span>
                  </div>
                  <button
                    type="button"
                    onClick={async () => {
                      setGovMsg("Retraining ML classifier & resolution model...");
                      await apiFetch("/api/admin/ml-models/retrain", {
                        method: "POST",
                      });
                      setGovMsg("Retraining completed.");
                      void loadTabData();
                    }}
                    className="rounded bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                  >
                    Retrain Models
                  </button>
                </div>
                <pre className="max-h-56 overflow-auto rounded bg-[var(--cgs-surface-muted)]/60 p-3 text-[11px]">
                  {JSON.stringify(mlModels, null, 2)}
                </pre>
              </div>
            </>
          )}

          <div className="cgs-card p-4 space-y-2">
            <h3 className="text-sm font-semibold">SLA Policies</h3>
            <div className="overflow-x-auto max-h-64">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                  <tr>
                    <th className="py-1.5 pr-3">Department ID</th>
                    <th className="py-1.5 pr-3">Priority</th>
                    <th className="py-1.5">Target Hours</th>
                  </tr>
                </thead>
                <tbody>
                  {slaPolicies.map((s, i) => (
                    <tr
                      key={i}
                      className="border-b border-[var(--cgs-border)]/50"
                    >
                      <td className="py-1.5 pr-3">
                        {s.department_name || s.department_id}
                      </td>
                      <td className="py-1.5 pr-3">{s.priority}</td>
                      <td className="py-1.5">{s.target_hours}h</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {tab === "analytics" && (
        <div className="space-y-4">
          {forecastData && (
            <div className="cgs-card p-4 space-y-3">
              <h3 className="text-sm font-semibold">
                Weekly Volume History &amp; 4-Week Forecast
              </h3>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 text-xs">
                <div>
                  <div className="mb-2 font-semibold cgs-muted">
                    Recent Weekly History
                  </div>
                  <div className="space-y-1 max-h-48 overflow-y-auto">
                    {forecastData.history.slice(-8).map((h) => (
                      <div
                        key={h.week_start}
                        className="flex items-center justify-between border-b border-[var(--cgs-border)]/40 py-1"
                      >
                        <span>{h.week_start}</span>
                        <strong>{h.volume}</strong>
                      </div>
                    ))}
                  </div>
                </div>
                <div>
                  <div className="mb-2 font-semibold cgs-muted">
                    Predicted Volume
                  </div>
                  <div className="space-y-1">
                    {forecastData.forecast.map((f) => (
                      <div
                        key={f.week_start}
                        className="flex items-center justify-between border-b border-[var(--cgs-border)]/40 py-1 text-blue-600 dark:text-blue-400"
                      >
                        <span>{f.week_start}</span>
                        <strong>{f.predicted_volume ?? f.predicted}</strong>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}

          {perfData && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">Performance Metrics</h3>
              <pre className="max-h-72 overflow-auto rounded bg-[var(--cgs-surface-muted)]/60 p-3 text-[11px]">
                {JSON.stringify(perfData, null, 2)}
              </pre>
            </div>
          )}

          {anomalies.length > 0 && (
            <div className="cgs-card p-4 space-y-2">
              <h3 className="text-sm font-semibold">
                Recent Anomaly Alerts ({anomalies.length})
              </h3>
              <pre className="max-h-56 overflow-auto rounded bg-[var(--cgs-surface-muted)]/60 p-3 text-[11px]">
                {JSON.stringify(anomalies, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {activeId !== null && (
        <ComplaintDetailModal
          complaintId={activeId}
          user={user}
          departments={departments}
          onClose={() => setActiveId(null)}
          onMutated={() => {
            void loadComplaints();
            void loadTabData();
          }}
        />
      )}
    </div>
  );
}
