"use client";

import React from "react";

type Variant = "blue" | "green" | "amber" | "red" | "purple" | "neutral";

const STYLES: Record<Variant, string> = {
  blue: "bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-500/30",
  green: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30",
  amber: "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30",
  red: "bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30",
  purple: "bg-violet-500/15 text-violet-700 dark:text-violet-300 border-violet-500/30",
  neutral: "bg-slate-500/15 text-slate-700 dark:text-slate-300 border-slate-500/30",
};

export function Badge({
  label,
  variant = "neutral",
}: {
  label: string;
  variant?: Variant;
}) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${STYLES[variant]}`}
    >
      {label}
    </span>
  );
}

export function statusVariant(status: string): Variant {
  switch (status) {
    case "Resolved":
    case "Closed":
      return "green";
    case "In Progress":
    case "Assigned":
      return "blue";
    case "Awaiting Assignment":
    case "Pending":
    case "Paused":
      return "amber";
    case "Reopened":
    case "Escalated":
      return "red";
    case "Withdrawn":
      return "neutral";
    default:
      return "neutral";
  }
}

export function priorityVariant(priority: string): Variant {
  switch (priority) {
    case "High":
      return "red";
    case "Medium":
      return "amber";
    case "Low":
      return "green";
    default:
      return "neutral";
  }
}

export function roleVariant(role: string): Variant {
  switch (role) {
    case "state_head":
    case "super_admin":
      return "red";
    case "admin":
      return "amber";
    case "employee":
      return "purple";
    default:
      return "blue";
  }
}
