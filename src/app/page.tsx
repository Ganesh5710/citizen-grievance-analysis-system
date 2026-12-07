"use client";

import React, { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { LogOut } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { User } from "@/lib/types";
import { AuthLanding } from "@/components/AuthLanding";
import { Badge, roleVariant } from "@/components/Badge";
import { CitizenPortal } from "@/components/CitizenPortal";
import { NotificationCenter } from "@/components/NotificationCenter";
import { StaffPortal } from "@/components/StaffPortal";

function SetupTokenView({
  token,
  onDone,
}: {
  token: string;
  onDone: () => void;
}) {
  const [info, setInfo] = useState<{
    username: string;
    full_name: string;
    email: string;
    role: string;
    expires_at: string;
  } | null>(null);
  const [err, setErr] = useState("");
  const [username, setUsername] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [msg, setMsg] = useState("");

  useEffect(() => {
    apiFetch<{
      username: string;
      full_name: string;
      email: string;
      role: string;
      expires_at: string;
    }>(`/api/auth/invite/${encodeURIComponent(token)}`)
      .then((res) => {
        setInfo(res);
        setUsername(res.username);
      })
      .catch((e) =>
        setErr(
          e instanceof Error
            ? e.message
            : "This setup link is invalid, expired, or already used.",
        ),
      );
  }, [token]);

  return (
    <div className="mx-auto max-w-lg px-4 py-10">
      <div className="cgs-card p-6 space-y-4">
        <h1 className="text-xl font-bold">Account Setup</h1>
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
        {info && !msg && (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              setErr("");
              if (pw !== pw2) {
                setErr("Passwords do not match.");
                return;
              }
              try {
                const res = await apiFetch<{ message: string }>(
                  `/api/auth/invite/${encodeURIComponent(token)}/redeem`,
                  {
                    method: "POST",
                    body: JSON.stringify({ username, new_password: pw }),
                  },
                );
                setMsg(res.message);
              } catch (ex) {
                setErr(ex instanceof Error ? ex.message : "Activation failed.");
              }
            }}
            className="space-y-3"
          >
            <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
              Activating account for <strong>{info.full_name}</strong> (
              {info.email}) — Role:{" "}
              <strong>{info.role.replace("_", " ").toUpperCase()}</strong>
              <br />
              Expires: {info.expires_at} UTC
            </div>
            <div>
              <label className="mb-1 block text-xs cgs-muted">Username</label>
              <input
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs cgs-muted">
                New Password (min 8 chars)
              </label>
              <input
                type="password"
                value={pw}
                onChange={(e) => setPw(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs cgs-muted">
                Confirm New Password
              </label>
              <input
                type="password"
                value={pw2}
                onChange={(e) => setPw2(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <button
              type="submit"
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white"
            >
              Activate Account
            </button>
          </form>
        )}
        <button
          type="button"
          onClick={onDone}
          className="text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
        >
          Back to Login
        </button>
      </div>
    </div>
  );
}

function ForcedPasswordChange({
  onUpdated,
}: {
  onUpdated: (user: User, defaultPwActive: boolean) => void;
}) {
  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [newPw2, setNewPw2] = useState("");
  const [err, setErr] = useState("");

  return (
    <div className="mx-auto max-w-lg px-4 py-10">
      <div className="cgs-card p-6 space-y-4">
        <h2 className="text-lg font-bold">Password Change Required</h2>
        <p className="text-xs cgs-muted">
          Your password was set or reset by an administrator. Choose a new
          password to continue.
        </p>
        {err && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">
            {err}
          </div>
        )}
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            setErr("");
            if (newPw !== newPw2) {
              setErr("New passwords do not match.");
              return;
            }
            try {
              const res = await apiFetch<{
                user: User;
                default_pw_active: boolean;
              }>("/api/auth/change-password", {
                method: "POST",
                body: JSON.stringify({
                  current_password: curPw,
                  new_password: newPw,
                }),
              });
              onUpdated(res.user, res.default_pw_active);
            } catch (ex) {
              setErr(
                ex instanceof Error ? ex.message : "Password update failed.",
              );
            }
          }}
          className="space-y-3"
        >
          <input
            type="password"
            placeholder="Temporary / Current Password"
            value={curPw}
            onChange={(e) => setCurPw(e.target.value)}
            className="cgs-input"
            required
          />
          <input
            type="password"
            placeholder="New Password (min 8 chars)"
            value={newPw}
            onChange={(e) => setNewPw(e.target.value)}
            className="cgs-input"
            required
          />
          <input
            type="password"
            placeholder="Confirm New Password"
            value={newPw2}
            onChange={(e) => setNewPw2(e.target.value)}
            className="cgs-input"
            required
          />
          <button
            type="submit"
            className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white"
          >
            Update Password
          </button>
        </form>
      </div>
    </div>
  );
}

function AppContent() {
  const searchParams = useSearchParams();
  const setupToken = (
    searchParams.get("setup_token") ||
    searchParams.get("invite_token") ||
    ""
  ).trim();
  const initialTicket = (searchParams.get("ticket") || "").trim();

  const [loading, setLoading] = useState(true);
  const [user, setUser] = useState<User | null>(null);
  const [defaultPwActive, setDefaultPwActive] = useState(false);
  const [captchaEnabled, setCaptchaEnabled] = useState(false);
  const [dismissSetup, setDismissSetup] = useState(false);

  const loadSession = useCallback(async () => {
    try {
      const res = await apiFetch<{
        user: User | null;
        default_pw_active: boolean;
        captcha_enabled: boolean;
      }>("/api/auth/me");
      setUser(res.user);
      setDefaultPwActive(res.default_pw_active);
      setCaptchaEnabled(res.captcha_enabled);
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center text-sm cgs-muted">
        Loading Citizen Grievance Portal...
      </div>
    );
  }

  if (setupToken && !dismissSetup && !user) {
    return (
      <SetupTokenView
        token={setupToken}
        onDone={() => {
          setDismissSetup(true);
          if (typeof window !== "undefined") {
            window.history.replaceState({}, "", "/");
          }
        }}
      />
    );
  }

  if (!user) {
    return (
      <AuthLanding
        defaultPwActive={defaultPwActive}
        captchaEnabled={captchaEnabled}
        initialTicket={initialTicket}
        onAuthenticated={(u) => setUser(u)}
      />
    );
  }

  const scopeParts = [
    user.mandal || user.mandal_name,
    user.district || user.district_name,
  ].filter(Boolean);

  return (
    <div className="mx-auto max-w-7xl px-4 py-6">
      <header className="cgs-card mb-5 flex flex-wrap items-center justify-between gap-3 px-5 py-3.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="text-lg font-bold">Citizen Grievance Portal</span>
          <span className="cgs-muted">|</span>
          <span className="text-sm font-medium">{user.full_name}</span>
          <Badge
            label={user.role.replace("_", " ").toUpperCase()}
            variant={roleVariant(user.role)}
          />
          {scopeParts.length > 0 && (
            <span className="text-xs cgs-muted">
              ({scopeParts.join(" · ")})
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={async () => {
            await apiFetch("/api/auth/logout", { method: "POST" }).catch(
              () => {},
            );
            setUser(null);
          }}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--cgs-border)] px-3 py-1.5 text-xs font-semibold hover:bg-[var(--cgs-surface-muted)]"
        >
          <LogOut className="h-3.5 w-3.5" />
          Logout
        </button>
      </header>

      {user.must_change_password ? (
        <ForcedPasswordChange
          onUpdated={(updated, defActive) => {
            setUser(updated);
            setDefaultPwActive(defActive);
          }}
        />
      ) : (
        <>
          <NotificationCenter user={user} onUserUpdated={setUser} />
          {user.role === "user" ? (
            <CitizenPortal
              user={user}
              captchaEnabled={captchaEnabled}
              onUserUpdated={setUser}
            />
          ) : (
            <StaffPortal user={user} />
          )}
        </>
      )}
    </div>
  );
}

export default function HomePage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center text-sm cgs-muted">
          Loading...
        </div>
      }
    >
      <AppContent />
    </Suspense>
  );
}
