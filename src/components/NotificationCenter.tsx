"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Bell, Check, Settings } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { NotificationItem, User } from "@/lib/types";

interface Props {
  user: User;
  onUserUpdated: (user: User) => void;
}

export function NotificationCenter({ user, onUserUpdated }: Props) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"inbox" | "prefs">("inbox");
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [oversightAlerts, setOversightAlerts] = useState<NotificationItem[]>(
    [],
  );

  // Preferences
  const [lang, setLang] = useState(user.preferred_language || "en");
  const [phone, setPhone] = useState(user.phone || "");
  const [email, setEmail] = useState(user.email || "");
  const [emailNotif, setEmailNotif] = useState(user.email_notifications ?? true);
  const [inAppNotif, setInAppNotif] = useState(
    user.in_app_notifications ?? true,
  );
  const [prefMsg, setPrefMsg] = useState("");

  const loadNotifications = useCallback(async () => {
    try {
      const res = await apiFetch<{
        items: NotificationItem[];
        unread_count: number;
        oversight_alerts: NotificationItem[];
      }>("/api/notifications");
      setItems(res.items);
      setUnreadCount(res.unread_count);
      setOversightAlerts(res.oversight_alerts || []);
    } catch {
      // keep silent on poll failure
    }
  }, []);

  useEffect(() => {
    void loadNotifications();
    const id = setInterval(() => void loadNotifications(), 30000);
    return () => clearInterval(id);
  }, [loadNotifications]);

  const savePrefs = async (e: React.FormEvent) => {
    e.preventDefault();
    setPrefMsg("");
    try {
      const res = await apiFetch<{ user: User }>("/api/auth/preferences", {
        method: "PUT",
        body: JSON.stringify({
          preferred_language: lang,
          phone,
          email,
          email_notifications: emailNotif,
          in_app_notifications: inAppNotif,
        }),
      });
      onUserUpdated(res.user);
      setPrefMsg("Preferences saved.");
    } catch (err) {
      setPrefMsg(err instanceof Error ? err.message : "Failed to save.");
    }
  };

  return (
    <div className="mb-4 space-y-3">
      {oversightAlerts.length > 0 && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
              <AlertTriangle className="h-4 w-4" />
              <span>
                Escalation &amp; Vacancy Alerts ({oversightAlerts.length}{" "}
                unread)
              </span>
            </div>
            <button
              type="button"
              onClick={async () => {
                await apiFetch("/api/notifications/oversight/read-all", {
                  method: "POST",
                });
                void loadNotifications();
              }}
              className="rounded border border-amber-500/40 px-2 py-1 text-xs font-medium hover:bg-amber-500/20"
            >
              Mark All Read
            </button>
          </div>
          <div className="space-y-1.5">
            {oversightAlerts.slice(0, 5).map((a) => (
              <div
                key={a.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded bg-[var(--cgs-surface)]/70 p-2"
              >
                <div>
                  <strong>{a.title}:</strong> {a.message || a.body}{" "}
                  <span className="cgs-muted">({a.created_at} UTC)</span>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    await apiFetch(`/api/notifications/oversight/${a.id}/read`, {
                      method: "POST",
                    });
                    void loadNotifications();
                  }}
                  className="text-blue-600 hover:underline dark:text-blue-400"
                >
                  Dismiss
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="cgs-card p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setOpen(!open)}
            className="inline-flex items-center gap-2 text-sm font-semibold"
          >
            <Bell className="h-4 w-4 text-blue-500" />
            <span>Notification Center</span>
            {unreadCount > 0 && (
              <span className="rounded-full bg-rose-600 px-2 py-0.5 text-xs text-white">
                {unreadCount} unread
              </span>
            )}
          </button>

          <div className="flex items-center gap-2">
            {open && (
              <>
                <button
                  type="button"
                  onClick={() => setTab("inbox")}
                  className={`rounded px-2.5 py-1 text-xs font-medium ${
                    tab === "inbox"
                      ? "bg-blue-600 text-white"
                      : "cgs-muted hover:bg-[var(--cgs-surface-muted)]"
                  }`}
                >
                  Inbox
                </button>
                <button
                  type="button"
                  onClick={() => setTab("prefs")}
                  className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium ${
                    tab === "prefs"
                      ? "bg-blue-600 text-white"
                      : "cgs-muted hover:bg-[var(--cgs-surface-muted)]"
                  }`}
                >
                  <Settings className="h-3.5 w-3.5" />
                  Settings
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => setOpen(!open)}
              className="rounded border border-[var(--cgs-border)] px-2.5 py-1 text-xs font-medium"
            >
              {open ? "Collapse" : "Open"}
            </button>
          </div>
        </div>

        {open && tab === "inbox" && (
          <div className="mt-3 space-y-2 border-t border-[var(--cgs-border)] pt-3">
            <div className="flex justify-end">
              {unreadCount > 0 && (
                <button
                  type="button"
                  onClick={async () => {
                    await apiFetch("/api/notifications/read-all", {
                      method: "POST",
                    });
                    void loadNotifications();
                  }}
                  className="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline dark:text-blue-400"
                >
                  <Check className="h-3.5 w-3.5" />
                  Mark all read
                </button>
              )}
            </div>
            {items.length === 0 ? (
              <p className="text-xs cgs-muted">No notifications yet.</p>
            ) : (
              <div className="max-h-60 space-y-1.5 overflow-y-auto">
                {items.map((n) => (
                  <div
                    key={n.id}
                    className={`flex items-start justify-between gap-3 rounded-lg border p-2.5 text-xs ${
                      n.is_read
                        ? "border-[var(--cgs-border)] opacity-75"
                        : "border-blue-500/40 bg-blue-500/5"
                    }`}
                  >
                    <div>
                      <div className="font-semibold">{n.title}</div>
                      <div className="cgs-muted">{n.body || n.message}</div>
                      <div className="mt-0.5 text-[11px] cgs-muted">
                        {n.created_at} UTC
                      </div>
                    </div>
                    {!n.is_read && (
                      <button
                        type="button"
                        onClick={async () => {
                          await apiFetch(`/api/notifications/${n.id}/read`, {
                            method: "POST",
                          });
                          void loadNotifications();
                        }}
                        className="shrink-0 text-blue-600 hover:underline dark:text-blue-400"
                      >
                        Mark read
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {open && tab === "prefs" && (
          <form
            onSubmit={savePrefs}
            className="mt-3 grid grid-cols-1 gap-3 border-t border-[var(--cgs-border)] pt-3 sm:grid-cols-3"
          >
            <div>
              <label className="mb-1 block text-xs cgs-muted">Language</label>
              <select
                className="cgs-input"
                value={lang}
                onChange={(e) => setLang(e.target.value)}
              >
                <option value="en">English (en)</option>
                <option value="te">Telugu (te)</option>
                <option value="hi">Hindi (hi)</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs cgs-muted">
                Mobile (10-digit Indian)
              </label>
              <input
                type="text"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                className="cgs-input"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs cgs-muted">Email</label>
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="cgs-input"
              />
            </div>
            <label className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={inAppNotif}
                onChange={(e) => setInAppNotif(e.target.checked)}
              />
              In-app notifications
            </label>
            <label className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={emailNotif}
                onChange={(e) => setEmailNotif(e.target.checked)}
              />
              Email notifications
            </label>
            <div className="flex items-center justify-end gap-2">
              {prefMsg && <span className="text-xs text-blue-500">{prefMsg}</span>}
              <button
                type="submit"
                className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
              >
                Save Preferences
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
