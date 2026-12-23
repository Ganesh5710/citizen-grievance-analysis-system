"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Bot,
  Download,
  FilePlus2,
  ListChecks,
  Shield,
  Sparkles,
  ThumbsUp,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import type {
  Complaint,
  Department,
  StructuredAddressValue,
  User,
} from "@/lib/types";
import { Badge, priorityVariant, statusVariant } from "./Badge";
import { ComplaintDetailModal } from "./ComplaintDetailModal";
import { StructuredAddressPicker } from "./StructuredAddressPicker";

interface Props {
  user: User;
  captchaEnabled: boolean;
  onUserUpdated: (u: User | null) => void;
}

type CitizenTab = "submit" | "my" | "chat" | "privacy";

const EMPTY_ADDR: StructuredAddressValue = {
  country_id: null,
  state_id: null,
  district_id: null,
  mandal_id: null,
  town_village_id: null,
  area_id: null,
  pincode: "",
  house_no: "",
  street: "",
  landmark: "",
  digipin: "",
};

export function CitizenPortal({ user, onUserUpdated }: Props) {
  const [tab, setTab] = useState<CitizenTab>("submit");
  const [departments, setDepartments] = useState<Department[]>([]);
  const [selectedDept, setSelectedDept] = useState<Department | null>(null);

  // Submit form state
  const [addr, setAddr] = useState<StructuredAddressValue>(EMPTY_ADDR);
  const [addrMeta, setAddrMeta] = useState({
    areaRequired: false,
    villageMissingMandal: false,
  });
  const [text, setText] = useState("");
  const [files, setFiles] = useState<FileList | null>(null);
  const [aiHint, setAiHint] = useState("");
  const [submitErr, setSubmitErr] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Duplicate check modal/panel
  const [dupMatches, setDupMatches] = useState<
    Array<{
      complaint_id: number;
      id?: number;
      incident_id: string;
      text: string;
      status: string;
      similarity?: number;
      match_level?: string;
    }>
  >([]);
  const [dupMethod, setDupMethod] = useState("");
  const [lastTicket, setLastTicket] = useState<{
    incident_id: string;
    department: string;
    priority: string;
    est_label?: string;
    ml_hint?: string;
  } | null>(null);

  // My complaints state
  const [complaints, setComplaints] = useState<Complaint[]>([]);
  const [kpis, setKpis] = useState({
    total: 0,
    open: 0,
    resolved: 0,
    overdue: 0,
  });
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("All");
  const [page, setPage] = useState(1);
  const [totalCount, setTotalCount] = useState(0);
  const [activeComplaintId, setActiveComplaintId] = useState<number | null>(
    null,
  );

  // Chatbot state
  const [chatInput, setChatInput] = useState("");
  const [chatHistory, setChatHistory] = useState<
    Array<{ role: "user" | "assistant"; text: string }>
  >([]);

  // Privacy state
  const [privacyMd, setPrivacyMd] = useState("");
  const [anonReason, setAnonReason] = useState("");
  const [privacyMsg, setPrivacyMsg] = useState("");

  useEffect(() => {
    apiFetch<Department[]>("/api/public/departments")
      .then(setDepartments)
      .catch(() => {});
  }, []);

  const loadMyComplaints = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        page: String(page),
        page_size: "15",
      });
      if (statusFilter !== "All") qs.set("status", statusFilter);
      if (search.trim()) qs.set("search", search.trim());
      const res = await apiFetch<{
        items: Complaint[];
        total: number;
        kpis: { total: number; open: number; resolved: number; overdue: number };
      }>(`/api/complaints?${qs.toString()}`);
      setComplaints(res.items);
      setTotalCount(res.total);
      setKpis(res.kpis);
    } catch {
      // ignore transient error
    }
  }, [page, statusFilter, search]);

  useEffect(() => {
    void loadMyComplaints();
    const id = setInterval(() => void loadMyComplaints(), 30000);
    return () => clearInterval(id);
  }, [loadMyComplaints]);

  useEffect(() => {
    if (tab === "privacy" && !privacyMd) {
      apiFetch<{ markdown: string }>("/api/public/privacy")
        .then((r) => setPrivacyMd(r.markdown))
        .catch(() => {});
    }
  }, [tab, privacyMd]);

  const previewAi = async () => {
    setSubmitErr("");
    if (text.trim().length < 10) {
      setSubmitErr("Enter at least 10 characters to preview the AI hint.");
      return;
    }
    try {
      const res = await apiFetch<{
        prediction: { department: string; priority: string; confidence: number };
        estimate?: { label?: string };
      }>("/api/complaints/predict", {
        method: "POST",
        body: JSON.stringify({
          text: text.trim(),
          department_hint: selectedDept?.name,
          district_name: addr.district_name || "",
        }),
      });
      const pct = Math.round(res.prediction.confidence * 100);
      setAiHint(
        `AI Hint: ${res.prediction.department} (${pct}% confidence), Priority: ${res.prediction.priority}${
          res.estimate?.label ? `, Est. Resolution: ${res.estimate.label}` : ""
        }`,
      );
    } catch (e) {
      setSubmitErr(e instanceof Error ? e.message : "Prediction failed.");
    }
  };

  const actuallySubmit = async () => {
    if (!selectedDept) return;
    setSubmitting(true);
    setSubmitErr("");
    try {
      const fd = new FormData();
      fd.append("department_id", String(selectedDept.id));
      fd.append("text", text.trim());
      fd.append("pincode", addr.pincode.trim());
      if (addr.country_id !== null) fd.append("country_id", String(addr.country_id));
      if (addr.state_id !== null) fd.append("state_id", String(addr.state_id));
      if (addr.district_id !== null) fd.append("district_id", String(addr.district_id));
      if (addr.mandal_id !== null) fd.append("mandal_id", String(addr.mandal_id));
      if (addr.town_village_id !== null)
        fd.append("town_village_id", String(addr.town_village_id));
      if (addr.area_id !== null) fd.append("area_id", String(addr.area_id));
      fd.append("house_no", addr.house_no.trim());
      fd.append("street", addr.street.trim());
      fd.append("landmark", addr.landmark.trim());
      fd.append("digipin", addr.digipin.trim());
      if (files) {
        Array.from(files)
          .slice(0, 3)
          .forEach((f) => fd.append("files", f));
      }

      const res = await apiFetch<{
        incident_id: string;
        complaint: Complaint | null;
        estimate?: { label?: string };
      }>("/api/complaints", { method: "POST", body: fd });

      setLastTicket({
        incident_id: res.incident_id,
        department: selectedDept.name,
        priority: res.complaint?.priority || "Assigned",
        est_label: res.estimate?.label,
        ml_hint:
          res.complaint?.ml_suggested_department &&
          res.complaint.ml_suggested_department.toLowerCase() !==
            selectedDept.name.toLowerCase()
            ? ` AI suggested '${res.complaint.ml_suggested_department}'.`
            : undefined,
      });
      setSelectedDept(null);
      setAddr(EMPTY_ADDR);
      setText("");
      setFiles(null);
      setAiHint("");
      setDupMatches([]);
      void loadMyComplaints();
    } catch (e) {
      setSubmitErr(e instanceof Error ? e.message : "Submission failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmitCheckDuplicates = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDept) return;
    setSubmitErr("");
    if (text.trim().length < 10) {
      setSubmitErr("Please describe your complaint in at least 10 characters.");
      return;
    }
    if (addr.district_id === null) {
      setSubmitErr("Please select a District.");
      return;
    }
    if (addr.town_village_id === null) {
      setSubmitErr("Please select a Town / Village.");
      return;
    }
    if (addrMeta.villageMissingMandal || addr.mandal_id === null) {
      setSubmitErr(
        "The selected Town / Village has no mapped mandal and cannot be saved.",
      );
      return;
    }
    if (addrMeta.areaRequired && addr.area_id === null) {
      setSubmitErr("Please select an Area / Locality.");
      return;
    }
    if (files && files.length > 3) {
      setSubmitErr("Maximum 3 photos allowed per complaint.");
      return;
    }

    try {
      const sim = await apiFetch<{
        matches: Array<{
          complaint_id: number;
          id?: number;
          incident_id: string;
          text: string;
          status: string;
          similarity?: number;
          match_level?: string;
        }>;
        method: string;
      }>("/api/complaints/similar", {
        method: "POST",
        body: JSON.stringify({
          department_id: selectedDept.id,
          text: text.trim(),
          digipin: addr.digipin.trim() || null,
          pincode: addr.pincode.trim() || null,
          state_id: addr.state_id,
          district_id: addr.district_id,
          mandal_id: addr.mandal_id,
          town_village_id: addr.town_village_id,
          area_id: addr.area_id,
        }),
      });
      if (sim.matches && sim.matches.length > 0) {
        setDupMatches(sim.matches);
        setDupMethod(sim.method || "tfidf");
        return;
      }
      await actuallySubmit();
    } catch {
      await actuallySubmit();
    }
  };

  const askAssistant = async (prompt: string) => {
    const clean = prompt.trim();
    if (!clean) return;
    setChatInput("");
    try {
      const res = await apiFetch<{ reply: string }>("/api/chatbot/ask", {
        method: "POST",
        body: JSON.stringify({ question: clean }),
      });
      setChatHistory((prev) => [
        ...prev,
        { role: "user", text: clean },
        { role: "assistant", text: res.reply },
      ]);
    } catch (e) {
      setChatHistory((prev) => [
        ...prev,
        { role: "user", text: clean },
        {
          role: "assistant",
          text: e instanceof Error ? e.message : "Assistant error.",
        },
      ]);
    }
  };

  return (
    <div className="space-y-5">
      <div className="cgs-card p-5">
        <h2 className="text-xl font-bold">
          Welcome,{" "}
          <span className="text-blue-600 dark:text-blue-400">
            {user.full_name}
          </span>
        </h2>
        <p className="text-xs cgs-muted">
          Citizen Portal — Submit and track your civic grievances
        </p>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-[var(--cgs-border)] pb-3">
        {[
          { id: "submit", label: "Submit Complaint", icon: FilePlus2 },
          { id: "my", label: `My Complaints (${kpis.total})`, icon: ListChecks },
          { id: "chat", label: "Citizen Assistant", icon: Bot },
          { id: "privacy", label: "Privacy & Data Export", icon: Shield },
        ].map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id as CitizenTab)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-sm font-medium ${
              tab === id
                ? "bg-blue-600 text-white"
                : "cgs-muted hover:bg-[var(--cgs-surface-muted)]"
            }`}
          >
            <Icon className="h-4 w-4" />
            {label}
          </button>
        ))}
      </div>

      {tab === "submit" && (
        <div className="space-y-4">
          {lastTicket && (
            <div className="cgs-card border-emerald-500/40 bg-emerald-500/10 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-sm font-bold text-emerald-700 dark:text-emerald-300">
                    Complaint Submitted — Ticket {lastTicket.incident_id}
                  </div>
                  <div className="text-xs cgs-muted">
                    Department: {lastTicket.department} | Detected Priority:{" "}
                    {lastTicket.priority}
                    {lastTicket.est_label
                      ? ` | Estimated Resolution: ${lastTicket.est_label}`
                      : ""}
                    {lastTicket.ml_hint || ""}
                  </div>
                </div>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={`/api/public/qr/${encodeURIComponent(lastTicket.incident_id)}`}
                  alt="Ticket QR"
                  className="h-24 w-24 rounded border border-[var(--cgs-border)] bg-white p-1"
                />
              </div>
            </div>
          )}

          {!selectedDept ? (
            <div className="space-y-3">
              <h3 className="text-base font-semibold">
                Step 1: Select a Department
              </h3>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {departments.map((d) => (
                  <div
                    key={d.id}
                    className="cgs-card flex flex-col justify-between p-4"
                  >
                    <div>
                      <h4 className="font-semibold">{d.name}</h4>
                      <p className="mt-1 text-xs cgs-muted">{d.description}</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedDept(d);
                        setLastTicket(null);
                      }}
                      className="mt-4 w-full rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white hover:bg-blue-700"
                    >
                      Raise Complaint
                    </button>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="cgs-card p-6 space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--cgs-border)] pb-3">
                <div>
                  <h3 className="text-lg font-bold">
                    Step 2: File Complaint — {selectedDept.name}
                  </h3>
                  <p className="text-xs cgs-muted">{selectedDept.description}</p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setSelectedDept(null);
                    setDupMatches([]);
                  }}
                  className="rounded-lg border border-[var(--cgs-border)] px-3 py-1.5 text-xs font-medium"
                >
                  Change Department
                </button>
              </div>

              <StructuredAddressPicker
                value={addr}
                onChange={setAddr}
                onMetaChange={setAddrMeta}
              />

              <form onSubmit={handleSubmitCheckDuplicates} className="space-y-4">
                <div>
                  <label className="mb-1 block text-xs font-medium cgs-muted">
                    Complaint Description (required, min 10 characters)
                  </label>
                  <textarea
                    rows={4}
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    placeholder="Describe the issue clearly..."
                    className="cgs-input"
                    required
                  />
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium cgs-muted">
                    Attach photos (optional, max 3 images, JPG/PNG/WebP, max 5 MB
                    each — EXIF/GPS stripped automatically)
                  </label>
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    multiple
                    onChange={(e) => setFiles(e.target.files)}
                    className="text-xs"
                  />
                </div>

                {aiHint && (
                  <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
                    {aiHint}
                  </div>
                )}

                {submitErr && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">
                    {submitErr}
                  </div>
                )}

                <div className="flex flex-wrap gap-3">
                  <button
                    type="submit"
                    disabled={submitting}
                    className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    {submitting ? "Submitting..." : "Submit Complaint"}
                  </button>
                  <button
                    type="button"
                    onClick={() => void previewAi()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--cgs-border)] px-4 py-2.5 text-sm font-medium"
                  >
                    <Sparkles className="h-4 w-4 text-blue-500" />
                    Preview AI Hint
                  </button>
                </div>
              </form>

              {dupMatches.length > 0 && (
                <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-4 space-y-3">
                  <div className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                    {dupMatches.length} similar open complaint(s) found nearby
                    (detector: {dupMethod}). Support an existing issue (+1) or
                    submit anyway:
                  </div>
                  {dupMatches.slice(0, 5).map((m) => {
                    const targetCid = m.complaint_id ?? m.id;
                    return (
                    <div
                      key={targetCid}
                      className="flex flex-wrap items-center justify-between gap-2 rounded bg-[var(--cgs-surface)] p-2.5 text-xs"
                    >
                      <div>
                        <strong>{m.incident_id}</strong> ({m.status}):{" "}
                        {m.text.slice(0, 140)}
                      </div>
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/complaints/${targetCid}/support`, {
                            method: "POST",
                          });
                          setDupMatches([]);
                          setSelectedDept(null);
                          setText("");
                          void loadMyComplaints();
                          setTab("my");
                        }}
                        className="inline-flex items-center gap-1 rounded bg-blue-600 px-2.5 py-1 text-xs font-semibold text-white"
                      >
                        <ThumbsUp className="h-3 w-3" />
                        Support (+1)
                      </button>
                    </div>
                    );
                  })}
                  <button
                    type="button"
                    onClick={() => void actuallySubmit()}
                    className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white"
                  >
                    Submit as New Complaint Anyway
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "my" && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="cgs-card p-3">
              <div className="text-xs cgs-muted">Total</div>
              <div className="text-xl font-bold">{kpis.total}</div>
            </div>
            <div className="cgs-card p-3">
              <div className="text-xs cgs-muted">Open</div>
              <div className="text-xl font-bold">{kpis.open}</div>
            </div>
            <div className="cgs-card p-3">
              <div className="text-xs cgs-muted">Resolved / Closed</div>
              <div className="text-xl font-bold">{kpis.resolved}</div>
            </div>
            <div className="cgs-card p-3">
              <div className="text-xs cgs-muted">SLA Overdue</div>
              <div className="text-xl font-bold text-rose-500">
                {kpis.overdue}
              </div>
            </div>
          </div>

          <div className="cgs-card p-4 space-y-3">
            <div className="flex flex-wrap gap-3">
              <input
                type="text"
                placeholder="Search Ticket ID, text, address..."
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setPage(1);
                }}
                className="cgs-input max-w-xs"
              />
              <select
                className="cgs-input max-w-xs"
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
                  "Withdrawn",
                ].map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>

            {complaints.length === 0 ? (
              <p className="py-6 text-center text-xs cgs-muted">
                No complaints matching your filters.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                    <tr>
                      <th className="py-2 pr-3">Ticket ID</th>
                      <th className="py-2 pr-3">Department</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Priority</th>
                      <th className="py-2 pr-3">Summary</th>
                      <th className="py-2">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {complaints.map((c) => (
                      <tr
                        key={c.id}
                        className="border-b border-[var(--cgs-border)]/50"
                      >
                        <td className="py-2.5 pr-3 font-mono font-semibold">
                          {c.incident_id}
                        </td>
                        <td className="py-2.5 pr-3">{c.department}</td>
                        <td className="py-2.5 pr-3">
                          <Badge
                            label={c.status}
                            variant={statusVariant(c.status)}
                          />
                        </td>
                        <td className="py-2.5 pr-3">
                          <Badge
                            label={c.priority}
                            variant={priorityVariant(c.priority)}
                          />
                        </td>
                        <td className="py-2.5 pr-3 max-w-xs truncate">
                          {c.text}
                        </td>
                        <td className="py-2.5">
                          <button
                            type="button"
                            onClick={() => setActiveComplaintId(c.id)}
                            className="rounded bg-blue-600 px-2.5 py-1 text-xs font-semibold text-white"
                          >
                            View
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {totalCount > 15 && (
              <div className="flex items-center justify-between text-xs cgs-muted">
                <span>
                  Page {page} of {Math.ceil(totalCount / 15)}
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
                    disabled={page * 15 >= totalCount}
                    onClick={() => setPage((p) => p + 1)}
                    className="rounded border border-[var(--cgs-border)] px-2.5 py-1 disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {tab === "chat" && (
        <div className="cgs-card p-6 space-y-4">
          <h3 className="text-base font-semibold">Citizen Assistant</h3>
          <div className="flex flex-wrap gap-2">
            {[
              "What is the status of my latest complaint?",
              "How do I appeal a closed complaint?",
              "How long does SLA take?",
            ].map((q) => (
              <button
                key={q}
                type="button"
                onClick={() => void askAssistant(q)}
                className="rounded-full border border-[var(--cgs-border)] px-3 py-1 text-xs hover:bg-[var(--cgs-surface-muted)]"
              >
                {q}
              </button>
            ))}
          </div>

          <div className="space-y-2 max-h-80 overflow-y-auto">
            {chatHistory.map((m, i) => (
              <div
                key={i}
                className={`rounded-lg p-3 text-xs ${
                  m.role === "user"
                    ? "ml-8 bg-blue-600/15"
                    : "mr-8 border border-[var(--cgs-border)]"
                }`}
              >
                <div className="mb-1 font-semibold uppercase text-[10px] cgs-muted">
                  {m.role}
                </div>
                <div className="whitespace-pre-wrap">{m.text}</div>
              </div>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void askAssistant(chatInput);
            }}
            className="flex gap-2"
          >
            <input
              type="text"
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              placeholder="Ask about your complaint status, appeals, or SLA..."
              className="cgs-input"
            />
            <button
              type="submit"
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white"
            >
              Ask
            </button>
          </form>
        </div>
      )}

      {tab === "privacy" && (
        <div className="cgs-card p-6 space-y-4">
          <h3 className="text-base font-semibold">
            My Privacy &amp; DPDP Act 2023 Tools
          </h3>
          <pre className="whitespace-pre-wrap font-sans text-xs cgs-muted">
            {privacyMd || "Loading..."}
          </pre>
          <div className="flex flex-wrap gap-3 border-t border-[var(--cgs-border)] pt-4">
            <a
              href="/api/privacy/export?fmt=json"
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white"
            >
              <Download className="h-3.5 w-3.5" />
              Export Data (JSON)
            </a>
            <a
              href="/api/privacy/export?fmt=csv"
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--cgs-border)] px-4 py-2 text-xs font-semibold"
            >
              <Download className="h-3.5 w-3.5" />
              Export Data (CSV)
            </a>
          </div>
          <div className="border-t border-[var(--cgs-border)] pt-4 space-y-2">
            <h4 className="text-xs font-semibold text-rose-500">
              Account Erasure / Anonymization
            </h4>
            <div className="flex flex-wrap gap-2">
              <input
                type="text"
                placeholder="Optional reason..."
                value={anonReason}
                onChange={(e) => setAnonReason(e.target.value)}
                className="cgs-input max-w-sm"
              />
              <button
                type="button"
                onClick={async () => {
                  try {
                    await apiFetch("/api/privacy/anonymize", {
                      method: "POST",
                      body: JSON.stringify({ reason: anonReason }),
                    });
                    await apiFetch("/api/auth/logout", { method: "POST" });
                    onUserUpdated(null);
                  } catch (e) {
                    setPrivacyMsg(
                      e instanceof Error ? e.message : "Failed to anonymize.",
                    );
                  }
                }}
                className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white"
              >
                Anonymize &amp; Close Account
              </button>
            </div>
            {privacyMsg && (
              <p className="text-xs text-rose-500">{privacyMsg}</p>
            )}
          </div>
        </div>
      )}

      {activeComplaintId !== null && (
        <ComplaintDetailModal
          complaintId={activeComplaintId}
          user={user}
          departments={departments}
          onClose={() => setActiveComplaintId(null)}
          onMutated={() => void loadMyComplaints()}
        />
      )}
    </div>
  );
}
