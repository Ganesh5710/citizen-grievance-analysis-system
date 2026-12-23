"use client";

import React, { useCallback, useEffect, useState } from "react";
import { X, Upload, CheckCircle, PauseCircle, PlayCircle, ArrowRightLeft } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type {
  ComplaintDetailResponse,
  Department,
  User,
} from "@/lib/types";
import { Badge, priorityVariant, statusVariant } from "./Badge";

interface Props {
  complaintId: number;
  user: User;
  departments: Department[];
  onClose: () => void;
  onMutated: () => void;
}

export function ComplaintDetailModal({
  complaintId,
  user,
  departments,
  onClose,
  onMutated,
}: Props) {
  const [data, setData] = useState<ComplaintDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");

  // Employee/Admin action inputs
  const [newStatus, setNewStatus] = useState("");
  const [remark, setRemark] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [editDeptId, setEditDeptId] = useState<number | "">("");
  const [editPriority, setEditPriority] = useState("");

  // Assign
  const [employees, setEmployees] = useState<
    Array<{ id: number; full_name: string; username: string; open_count?: number }>
  >([]);
  const [assignEmpId, setAssignEmpId] = useState<number | "">("");
  const [assignInstructions, setAssignInstructions] = useState("");
  const [assignReason, setAssignReason] = useState("");

  // Internal Note
  const [noteText, setNoteText] = useState("");

  // Transfer / SLA Pause / Delete / Override
  const [transferDeptId, setTransferDeptId] = useState<number | "">("");
  const [transferReason, setTransferReason] = useState("");
  const [slaReason, setSlaReason] = useState("");
  const [deleteReason, setDeleteReason] = useState("");

  // Citizen Feedback / Withdraw / Appeal
  const [fbRating, setFbRating] = useState(5);
  const [fbComment, setFbComment] = useState("");
  const [fbReopen, setFbReopen] = useState(false);
  const [withdrawReason, setWithdrawReason] = useState("");
  const [appealReason, setAppealReason] = useState("");

  // Upload
  const [uploadFiles, setUploadFiles] = useState<FileList | null>(null);

  const loadDetail = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const res = await apiFetch<ComplaintDetailResponse>(
        `/api/complaints/${complaintId}?include_explain=true`,
      );
      setData(res);
      setNewStatus(res.complaint.status);
      setEditDeptId(res.complaint.department_id);
      setEditPriority(res.complaint.priority);

      if (user.role === "admin" || user.role === "super_admin") {
        apiFetch<{
          ranked: Array<{ id: number; full_name: string; username: string; open_count?: number }>;
          employees: Array<{ id: number; full_name: string; username: string; open_count?: number }>;
        }>(`/api/complaints/${complaintId}/suggested-employees`)
          .then((empRes) => {
            const list =
              empRes.ranked.length > 0 ? empRes.ranked : empRes.employees;
            setEmployees(list);
          })
          .catch(() => {});
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load complaint.");
    } finally {
      setLoading(false);
    }
  }, [complaintId, user.role]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  const runAction = async (fn: () => Promise<unknown>, successText: string) => {
    setErr("");
    setMsg("");
    try {
      await fn();
      setMsg(successText);
      await loadDetail();
      onMutated();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Action failed.");
    }
  };

  const c = data?.complaint;
  const isStaff = user.role !== "user";
  const isAdminOrSA = user.role === "admin" || user.role === "super_admin";
  const isReadOnlyStateHead = user.role === "state_head";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div className="cgs-card relative max-h-[92vh] w-full max-w-4xl overflow-y-auto p-6 shadow-2xl">
        <button
          type="button"
          onClick={onClose}
          className="absolute right-4 top-4 rounded-lg p-1.5 hover:bg-[var(--cgs-surface-muted)]"
          aria-label="Close"
        >
          <X className="h-5 w-5" />
        </button>

        {loading && !data ? (
          <div className="py-12 text-center text-sm cgs-muted">
            Loading complaint details...
          </div>
        ) : c ? (
          <div className="space-y-5">
            <div>
              <div className="flex flex-wrap items-center gap-2 pr-8">
                <h2 className="text-xl font-bold">{c.incident_id}</h2>
                <Badge label={c.status} variant={statusVariant(c.status)} />
                <Badge
                  label={`${c.priority} Priority`}
                  variant={priorityVariant(c.priority)}
                />
                {c.is_overdue && <Badge label="SLA Overdue" variant="red" />}
                {Boolean(c.sla_paused_at) && (
                  <Badge label="SLA Paused" variant="amber" />
                )}
                {Boolean(c.digipin_flagged) && (
                  <Badge label="DIGIPIN Unverified" variant="amber" />
                )}
              </div>
              <p className="mt-1 text-xs cgs-muted">
                Department: <strong>{c.department}</strong> | Created:{" "}
                {c.created_at} UTC
                {c.due_at ? ` | SLA Due: ${c.due_at} UTC` : ""}
                {c.assigned_employee_name
                  ? ` | Assigned to: ${c.assigned_employee_name}`
                  : ""}
              </p>
            </div>

            {err && (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">
                {err}
              </div>
            )}
            {msg && (
              <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs text-emerald-600 dark:text-emerald-300">
                {msg}
              </div>
            )}

            <div className="rounded-lg border border-[var(--cgs-border)] bg-[var(--cgs-surface-muted)]/40 p-4 space-y-2 text-sm">
              <p className="whitespace-pre-wrap">{c.text}</p>
              {c.formatted_address &&
                c.formatted_address.trim() !== "" &&
                c.formatted_address.trim().toLowerCase() !== "none" && (
                  <p className="text-xs cgs-muted">
                    <strong>Location:</strong> {c.formatted_address}
                  </p>
                )}
              {c.priority_reason && (
                <p className="text-xs cgs-muted">
                  <strong>Priority Reason:</strong> {c.priority_reason}
                </p>
              )}
              {c.assignment_instructions && (
                <p className="text-xs text-blue-600 dark:text-blue-400">
                  <strong>Assignment Instructions:</strong>{" "}
                  {c.assignment_instructions}
                </p>
              )}
            </div>

            {/* ML Explainability */}
            {(c.ml_suggested_department ||
              (data.lime_terms && data.lime_terms.length > 0)) && (
              <div className="rounded-lg border border-[var(--cgs-border)] p-3 text-xs space-y-2">
                <div className="font-semibold">ML Routing &amp; Explainability</div>
                {c.ml_suggested_department && (
                  <div>
                    AI Suggested Department:{" "}
                    <strong>{c.ml_suggested_department}</strong> (
                    {Math.round(Number(c.ml_confidence || 0) * 100)}% confidence)
                  </div>
                )}
                {data.lime_terms && data.lime_terms.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {data.lime_terms.map((t, i) => (
                      <span
                        key={i}
                        className={`rounded px-2 py-0.5 font-mono text-[11px] ${
                          t.weight >= 0
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                            : "bg-rose-500/15 text-rose-700 dark:text-rose-300"
                        }`}
                      >
                        {t.term} ({t.weight >= 0 ? "+" : ""}
                        {t.weight.toFixed(3)})
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Attachments */}
            <div className="space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wide cgs-muted">
                Photos ({data.images.length})
              </div>
              {data.images.length > 0 && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  {data.images.map((img) => (
                    <div
                      key={img.id}
                      className="rounded-lg border border-[var(--cgs-border)] p-2 space-y-1.5"
                    >
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={`/api/complaints/${c.id}/images/${img.id}`}
                        alt={img.original_filename}
                        className="h-36 w-full rounded object-cover"
                      />
                      <div className="flex items-center justify-between text-[11px] cgs-muted">
                        <span>
                          {img.photo_stage.toUpperCase()} —{" "}
                          {img.original_filename}
                        </span>
                        {isAdminOrSA && (
                          <button
                            type="button"
                            onClick={() =>
                              void runAction(
                                () =>
                                  apiFetch(
                                    `/api/complaints/${c.id}/images/${img.id}?reason=Removed+by+staff`,
                                    { method: "DELETE" },
                                  ),
                                "Attachment removed.",
                              )
                            }
                            className="text-rose-500 hover:underline"
                          >
                            Remove
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* Upload more photos (citizen while open, or staff after-photo) */}
              {((user.role === "user" &&
                !["Resolved", "Closed", "Withdrawn"].includes(c.status)) ||
                (isStaff && !isReadOnlyStateHead)) && (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    multiple
                    onChange={(e) => setUploadFiles(e.target.files)}
                    className="text-xs"
                  />
                  <button
                    type="button"
                    disabled={!uploadFiles || uploadFiles.length === 0}
                    onClick={() => {
                      if (!uploadFiles) return;
                      const fd = new FormData();
                      fd.append(
                        "stage",
                        user.role === "user" ? "initial" : "after",
                      );
                      Array.from(uploadFiles).forEach((f) =>
                        fd.append("files", f),
                      );
                      void runAction(
                        () =>
                          apiFetch(`/api/complaints/${c.id}/images`, {
                            method: "POST",
                            body: fd,
                          }),
                        user.role === "user"
                          ? "Photos uploaded (EXIF stripped)."
                          : "After-verification photos uploaded.",
                      );
                    }}
                    className="inline-flex items-center gap-1 rounded-md bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-40"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    {user.role === "user" ? "Add Photos" : "Upload After Photos"}
                  </button>
                </div>
              )}
            </div>

            {/* Citizen Actions */}
            {user.role === "user" && (
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 border-t border-[var(--cgs-border)] pt-4">
                {c.status === "Resolved" && (
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">
                      Resolution Feedback / Reopen
                    </h4>
                    <div className="flex items-center gap-2 text-xs">
                      <label>Rating:</label>
                      <select
                        value={fbRating}
                        onChange={(e) => setFbRating(Number(e.target.value))}
                        className="cgs-input w-24"
                      >
                        {[5, 4, 3, 2, 1].map((n) => (
                          <option key={n} value={n}>
                            {n} Stars
                          </option>
                        ))}
                      </select>
                    </div>
                    <input
                      type="text"
                      placeholder="Feedback comment..."
                      value={fbComment}
                      onChange={(e) => setFbComment(e.target.value)}
                      className="cgs-input"
                    />
                    <label className="flex items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={fbReopen}
                        onChange={(e) => setFbReopen(e.target.checked)}
                      />
                      Issue not fixed — Reopen complaint
                    </label>
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/feedback`, {
                              method: "POST",
                              body: JSON.stringify({
                                rating: fbRating,
                                comment: fbComment,
                                reopen: fbReopen,
                              }),
                            }),
                          fbReopen ? "Complaint reopened." : "Feedback submitted.",
                        )
                      }
                      className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Submit Feedback
                    </button>
                  </div>
                )}

                {!["Resolved", "Closed", "Withdrawn"].includes(c.status) && (
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">
                      Withdraw Complaint
                    </h4>
                    <input
                      type="text"
                      placeholder="Reason (min 5 characters)..."
                      value={withdrawReason}
                      onChange={(e) => setWithdrawReason(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/withdraw`, {
                              method: "POST",
                              body: JSON.stringify({ reason: withdrawReason }),
                            }),
                          "Withdrawal submitted.",
                        )
                      }
                      className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Request / Confirm Withdrawal
                    </button>
                  </div>
                )}

                {c.status === "Closed" && !data.appeal && (
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">
                      Appeal Closed Decision (One-Time)
                    </h4>
                    <textarea
                      rows={2}
                      placeholder="Explain why this closed complaint should be reopened (min 10 chars)..."
                      value={appealReason}
                      onChange={(e) => setAppealReason(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/appeal`, {
                              method: "POST",
                              body: JSON.stringify({ reason: appealReason }),
                            }),
                          "Appeal submitted to District Super Admin.",
                        )
                      }
                      className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Submit Appeal
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Employee Execution Actions */}
            {user.role === "employee" && (
              <div className="space-y-3 border-t border-[var(--cgs-border)] pt-4">
                <div className="flex flex-wrap gap-2">
                  {c.assigned_to === null &&
                    c.status === "Awaiting Assignment" && (
                      <button
                        type="button"
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch(`/api/complaints/${c.id}/claim`, {
                                method: "POST",
                              }),
                            "Complaint claimed.",
                          )
                        }
                        className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-semibold text-white"
                      >
                        Claim Unassigned (if enabled)
                      </button>
                    )}
                  {c.assigned_to === user.id && c.status === "Assigned" && (
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/accept`, {
                              method: "POST",
                            }),
                          "Task accepted -> In Progress.",
                        )
                      }
                      className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      <CheckCircle className="h-3.5 w-3.5" />
                      Accept Task
                    </button>
                  )}
                </div>

                {c.assigned_to === user.id &&
                  !["Resolved", "Closed", "Withdrawn"].includes(c.status) && (
                    <div className="grid grid-cols-1 gap-2 rounded-lg border border-[var(--cgs-border)] p-3 sm:grid-cols-3">
                      <select
                        className="cgs-input"
                        value={newStatus}
                        onChange={(e) => setNewStatus(e.target.value)}
                      >
                        <option value="In Progress">In Progress</option>
                        <option value="Resolved">Resolved</option>
                      </select>
                      <input
                        type="text"
                        placeholder="Work remark (min 10 chars if Resolving)..."
                        value={remark}
                        onChange={(e) => setRemark(e.target.value)}
                        className="cgs-input sm:col-span-2"
                      />
                      <button
                        type="button"
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch(`/api/complaints/${c.id}/status`, {
                                method: "PATCH",
                                body: JSON.stringify({
                                  new_status: newStatus,
                                  remark,
                                }),
                              }),
                            "Status updated.",
                          )
                        }
                        className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                      >
                        Update Status
                      </button>
                    </div>
                  )}
              </div>
            )}

            {/* Admin & Super Admin Operational Controls */}
            {isAdminOrSA && (
              <div className="space-y-4 border-t border-[var(--cgs-border)] pt-4">
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  {/* Assignment */}
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">
                      Assign / Reassign Employee
                    </h4>
                    <select
                      className="cgs-input"
                      value={assignEmpId}
                      onChange={(e) =>
                        setAssignEmpId(
                          e.target.value ? Number(e.target.value) : "",
                        )
                      }
                    >
                      <option value="">-- Unassign / Return to Queue --</option>
                      {employees.map((emp) => (
                        <option key={emp.id} value={emp.id}>
                          {emp.full_name} (@{emp.username})
                          {emp.open_count !== undefined
                            ? ` — ${emp.open_count} open`
                            : ""}
                        </option>
                      ))}
                    </select>
                    <input
                      type="text"
                      placeholder="Assignment instructions..."
                      value={assignInstructions}
                      onChange={(e) => setAssignInstructions(e.target.value)}
                      className="cgs-input"
                    />
                    <input
                      type="text"
                      placeholder="Reason / remark..."
                      value={assignReason}
                      onChange={(e) => setAssignReason(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/assign`, {
                              method: "POST",
                              body: JSON.stringify({
                                employee_id:
                                  assignEmpId === "" ? null : assignEmpId,
                                instructions: assignInstructions,
                                reason: assignReason,
                              }),
                            }),
                          "Assignment saved.",
                        )
                      }
                      className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Save Assignment
                    </button>
                  </div>

                  {/* Status / Priority / Department Override */}
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">
                      Edit Fields / Update Status
                    </h4>
                    <div className="grid grid-cols-2 gap-2">
                      <select
                        className="cgs-input"
                        value={newStatus}
                        onChange={(e) => setNewStatus(e.target.value)}
                      >
                        {[
                          "Awaiting Assignment",
                          "Assigned",
                          "In Progress",
                          "Resolved",
                          "Closed",
                          "Reopened",
                          "Escalated",
                        ].map((st) => (
                          <option key={st} value={st}>
                            {st}
                          </option>
                        ))}
                      </select>
                      <select
                        className="cgs-input"
                        value={editPriority}
                        onChange={(e) => setEditPriority(e.target.value)}
                      >
                        {["High", "Medium", "Low"].map((p) => (
                          <option key={p} value={p}>
                            {p}
                          </option>
                        ))}
                      </select>
                    </div>
                    <select
                      className="cgs-input"
                      value={editDeptId}
                      onChange={(e) => setEditDeptId(Number(e.target.value))}
                    >
                      {departments.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.name}
                        </option>
                      ))}
                    </select>
                    <input
                      type="text"
                      placeholder="Remark (min 10 chars to resolve)..."
                      value={remark}
                      onChange={(e) => setRemark(e.target.value)}
                      className="cgs-input"
                    />
                    <input
                      type="text"
                      placeholder="Override reason (min 5 chars if changing status)..."
                      value={overrideReason}
                      onChange={(e) => setOverrideReason(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/status`, {
                              method: "PATCH",
                              body: JSON.stringify({
                                new_status: newStatus,
                                remark,
                                department_id:
                                  editDeptId === "" ? null : editDeptId,
                                priority: editPriority,
                                override_reason: overrideReason,
                              }),
                            }),
                          "Complaint updated.",
                        )
                      }
                      className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Apply Changes
                    </button>
                  </div>

                  {/* Transfer Department */}
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="flex items-center gap-1.5 text-xs font-semibold">
                      <ArrowRightLeft className="h-3.5 w-3.5" />
                      Transfer Department
                    </h4>
                    <select
                      className="cgs-input"
                      value={transferDeptId}
                      onChange={(e) =>
                        setTransferDeptId(
                          e.target.value ? Number(e.target.value) : "",
                        )
                      }
                    >
                      <option value="">-- Select Target Department --</option>
                      {departments
                        .filter((d) => d.id !== c.department_id)
                        .map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.name}
                          </option>
                        ))}
                    </select>
                    <input
                      type="text"
                      placeholder="Mandatory transfer reason (min 5 chars)..."
                      value={transferReason}
                      onChange={(e) => setTransferReason(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      disabled={transferDeptId === ""}
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/transfer`, {
                              method: "POST",
                              body: JSON.stringify({
                                target_department_id: transferDeptId,
                                reason: transferReason,
                              }),
                            }),
                          "Complaint transferred & SLA recalculated.",
                        )
                      }
                      className="rounded-md bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-40"
                    >
                      Transfer
                    </button>
                  </div>

                  {/* SLA Pause / Resume & Escalation Ack */}
                  <div className="rounded-lg border border-[var(--cgs-border)] p-3 space-y-2">
                    <h4 className="text-xs font-semibold">SLA Controls</h4>
                    <input
                      type="text"
                      placeholder="Reason / Note (min 5 chars)..."
                      value={slaReason}
                      onChange={(e) => setSlaReason(e.target.value)}
                      className="cgs-input"
                    />
                    <div className="flex flex-wrap gap-2">
                      {!c.sla_paused_at ? (
                        <button
                          type="button"
                          onClick={() =>
                            void runAction(
                              () =>
                                apiFetch(`/api/complaints/${c.id}/sla-pause`, {
                                  method: "POST",
                                  body: JSON.stringify({ reason: slaReason }),
                                }),
                              "SLA clock paused.",
                            )
                          }
                          className="inline-flex items-center gap-1 rounded-md bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white"
                        >
                          <PauseCircle className="h-3.5 w-3.5" />
                          Pause SLA
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() =>
                            void runAction(
                              () =>
                                apiFetch(`/api/complaints/${c.id}/sla-resume`, {
                                  method: "POST",
                                  body: JSON.stringify({
                                    reason: slaReason || "Resumed work",
                                  }),
                                }),
                              "SLA clock resumed.",
                            )
                          }
                          className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white"
                        >
                          <PlayCircle className="h-3.5 w-3.5" />
                          Resume SLA
                        </button>
                      )}

                      {c.is_overdue && (
                        <button
                          type="button"
                          onClick={() =>
                            void runAction(
                              () =>
                                apiFetch(
                                  `/api/complaints/${c.id}/acknowledge-escalation`,
                                  {
                                    method: "POST",
                                    body: JSON.stringify({
                                      note: slaReason || "Escalation reviewed",
                                    }),
                                  },
                                ),
                              "Escalation acknowledged.",
                            )
                          }
                          className="rounded-md bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white"
                        >
                          Acknowledge Overdue
                        </button>
                      )}
                    </div>

                    {Boolean(c.withdrawal_requested) && (
                      <div className="mt-2 flex items-center gap-2 border-t border-[var(--cgs-border)] pt-2">
                        <span className="text-xs">Withdrawal pending:</span>
                        <button
                          type="button"
                          onClick={() =>
                            void runAction(
                              () =>
                                apiFetch(
                                  `/api/complaints/${c.id}/withdraw-review`,
                                  {
                                    method: "POST",
                                    body: JSON.stringify({
                                      approve: true,
                                      reason: "Approved by staff",
                                    }),
                                  },
                                ),
                              "Withdrawal approved.",
                            )
                          }
                          className="rounded bg-emerald-600 px-2 py-1 text-xs text-white"
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void runAction(
                              () =>
                                apiFetch(
                                  `/api/complaints/${c.id}/withdraw-review`,
                                  {
                                    method: "POST",
                                    body: JSON.stringify({
                                      approve: false,
                                      reason: "Rejected by staff",
                                    }),
                                  },
                                ),
                              "Withdrawal rejected.",
                            )
                          }
                          className="rounded bg-rose-600 px-2 py-1 text-xs text-white"
                        >
                          Reject
                        </button>
                      </div>
                    )}
                  </div>
                </div>

                {/* Super Admin soft delete */}
                {user.role === "super_admin" && (
                  <div className="flex flex-wrap items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/5 p-3">
                    <input
                      type="text"
                      placeholder="Soft-delete reason..."
                      value={deleteReason}
                      onChange={(e) => setDeleteReason(e.target.value)}
                      className="cgs-input max-w-sm"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(
                              `/api/complaints/${c.id}?reason=${encodeURIComponent(
                                deleteReason || "Deleted by Super Admin",
                              )}`,
                              { method: "DELETE" },
                            ).then(() => onClose()),
                          "Complaint soft-deleted.",
                        )
                      }
                      className="rounded-md bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Soft Delete Complaint
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Internal Staff Notes */}
            {isStaff && (
              <div className="space-y-2 border-t border-[var(--cgs-border)] pt-4">
                <h4 className="text-xs font-semibold uppercase tracking-wide cgs-muted">
                  Internal Staff Notes
                </h4>
                {!isReadOnlyStateHead && (
                  <div className="flex gap-2">
                    <input
                      type="text"
                      placeholder="Add internal staff-only note..."
                      value={noteText}
                      onChange={(e) => setNoteText(e.target.value)}
                      className="cgs-input"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/complaints/${c.id}/notes`, {
                              method: "POST",
                              body: JSON.stringify({ note: noteText }),
                            }).then(() => setNoteText("")),
                          "Internal note added.",
                        )
                      }
                      className="shrink-0 rounded-md bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Add Note
                    </button>
                  </div>
                )}
                {data.notes.length > 0 ? (
                  <div className="space-y-1.5 text-xs">
                    {data.notes.map((n) => (
                      <div
                        key={n.id}
                        className="rounded border border-[var(--cgs-border)] p-2"
                      >
                        <strong>{n.author_username || "Staff"}</strong>{" "}
                        <span className="cgs-muted">({n.created_at} UTC):</span>{" "}
                        {n.note}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs cgs-muted">No internal notes.</p>
                )}
              </div>
            )}

            {/* Audit History */}
            <div className="space-y-2 border-t border-[var(--cgs-border)] pt-4">
              <h4 className="text-xs font-semibold uppercase tracking-wide cgs-muted">
                Audit Timeline ({data.history.length})
              </h4>
              <div className="max-h-52 space-y-1.5 overflow-y-auto text-xs">
                {data.history.map((h) => (
                  <div
                    key={h.id}
                    className="rounded border border-[var(--cgs-border)] p-2"
                  >
                    <div className="flex flex-wrap justify-between gap-2">
                      <span>
                        <strong>{h.field_name}</strong>:{" "}
                        {h.old_value ? `${h.old_value} -> ` : ""}
                        {h.new_value || h.new_status || ""}
                      </span>
                      <span className="cgs-muted">
                        {h.actor_label || "system"} | {h.created_at} UTC
                      </span>
                    </div>
                    {h.remark && <div className="cgs-muted mt-0.5">{h.remark}</div>}
                  </div>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="py-8 text-sm text-rose-500">{err}</div>
        )}
      </div>
    </div>
  );
}
