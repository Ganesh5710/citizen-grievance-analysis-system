"use client";

import React, { useEffect, useState } from "react";
import { ShieldCheck, Search, BarChart3, Lock, UserPlus, LogIn } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { User } from "@/lib/types";
import { Badge, priorityVariant, statusVariant } from "./Badge";

interface Props {
  defaultPwActive: boolean;
  captchaEnabled: boolean;
  initialTicket?: string;
  onAuthenticated: (user: User) => void;
}

type PublicTab = "login" | "signup" | "track" | "transparency" | "privacy";

interface PublicTicketStatus {
  incident_id: string;
  status: string;
  department: string;
  priority: string;
  district?: string;
  created_at: string;
  updated_at: string;
  due_at?: string | null;
  timeline?: Array<{ timestamp: string; event: string }>;
}

interface TransparencyPayload {
  districts: {
    total_complaints: number;
    suppressed_groups_count: number;
    visible_districts: Array<{
      district: string;
      total: number;
      awaiting_assignment: number;
      in_progress: number;
      resolved: number;
      resolution_rate_pct: number;
      avg_resolution_hours: number | null;
    }>;
  };
  areas: {
    suppressed_groups_count: number;
    visible_areas: Array<{
      district: string;
      area: string;
      total: number;
      in_progress: number;
      resolved: number;
      resolution_rate_pct: number;
    }>;
  };
}

export function AuthLanding({
  defaultPwActive,
  captchaEnabled,
  initialTicket = "",
  onAuthenticated,
}: Props) {
  const [tab, setTab] = useState<PublicTab>(initialTicket ? "track" : "login");

  // Login state
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  // Staff OTP state
  const [pendingOtp, setPendingOtp] = useState<{
    challenge_token: string;
    email: string;
    role: string;
    dev_otp?: string | null;
  } | null>(null);
  const [otpCode, setOtpCode] = useState("");

  // Password reset state
  const [showReset, setShowReset] = useState(false);
  const [resetIdentifier, setResetIdentifier] = useState("");
  const [resetMsg, setResetMsg] = useState("");
  const [confirmCode, setConfirmCode] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [confirmPw2, setConfirmPw2] = useState("");

  // Signup state
  const [sUser, setSUser] = useState("");
  const [sName, setSName] = useState("");
  const [sEmail, setSEmail] = useState("");
  const [sPhone, setSPhone] = useState("");
  const [sPw, setSPw] = useState("");
  const [sPw2, setSPw2] = useState("");
  const [captcha, setCaptcha] = useState<{
    question: string | null;
    token: string | null;
  }>({ question: null, token: null });
  const [captchaAns, setCaptchaAns] = useState("");
  const [signupFlash, setSignupFlash] = useState("");
  const [signupErr, setSignupErr] = useState("");
  const [pendingSignupEmail, setPendingSignupEmail] = useState("");
  const [signupOtp, setSignupOtp] = useState("");

  // Public Track state
  const [trackId, setTrackId] = useState(initialTicket);
  const [trackCode, setTrackCode] = useState("");
  const [trackErr, setTrackErr] = useState("");
  const [trackResult, setTrackResult] = useState<PublicTicketStatus | null>(
    null,
  );

  // Transparency & Privacy state
  const [transparency, setTransparency] = useState<TransparencyPayload | null>(
    null,
  );
  const [privacyMd, setPrivacyMd] = useState("");

  useEffect(() => {
    if (tab === "signup" && captchaEnabled) {
      apiFetch<{
        enabled: boolean;
        question: string | null;
        token: string | null;
      }>("/api/auth/captcha")
        .then((res) =>
          setCaptcha({ question: res.question, token: res.token }),
        )
        .catch(() => {});
    }
    if (tab === "transparency" && !transparency) {
      apiFetch<TransparencyPayload>("/api/public/transparency")
        .then(setTransparency)
        .catch(() => {});
    }
    if (tab === "privacy" && !privacyMd) {
      apiFetch<{ markdown: string }>("/api/public/privacy")
        .then((res) => setPrivacyMd(res.markdown))
        .catch(() => {});
    }
  }, [tab, captchaEnabled, transparency, privacyMd]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginError("");
    if (!username.trim() || !password) {
      setLoginError("Please enter both email/username and password.");
      return;
    }
    setLoginBusy(true);
    try {
      const res = await apiFetch<{
        requires_otp: boolean;
        challenge_token?: string;
        email?: string;
        role?: string;
        dev_otp?: string | null;
        user: User | null;
      }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          username: username.trim(),
          password,
          device_id: "web-browser",
        }),
      });
      if (res.requires_otp && res.challenge_token) {
        setPendingOtp({
          challenge_token: res.challenge_token,
          email: res.email || "",
          role: res.role || "",
          dev_otp: res.dev_otp,
        });
      } else if (res.user) {
        onAuthenticated(res.user);
      }
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Login failed.");
    } finally {
      setLoginBusy(false);
    }
  };

  const handleVerifyStaffOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pendingOtp) return;
    setLoginError("");
    setLoginBusy(true);
    try {
      const res = await apiFetch<{ user: User }>("/api/auth/login/verify-otp", {
        method: "POST",
        body: JSON.stringify({
          challenge_token: pendingOtp.challenge_token,
          otp_code: otpCode.trim(),
        }),
      });
      onAuthenticated(res.user);
    } catch (err) {
      setLoginError(
        err instanceof Error ? err.message : "OTP verification failed.",
      );
    } finally {
      setLoginBusy(false);
    }
  };

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setSignupErr("");
    setSignupFlash("");
    if (sPw !== sPw2) {
      setSignupErr("Passwords do not match.");
      return;
    }
    try {
      const res = await apiFetch<{
        user: User;
        email: string;
        dev_otp?: string | null;
        warning_duplicate_mobile?: boolean;
      }>("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          username: sUser.trim(),
          full_name: sName.trim(),
          email: sEmail.trim(),
          phone: sPhone.trim(),
          password: sPw,
          captcha_token: captcha.token,
          captcha_answer: captchaAns.trim(),
        }),
      });
      setPendingSignupEmail(res.email);
      setSignupFlash(
        `Account created for ${res.user.full_name}. Enter the 6-digit OTP sent to ${res.email}.${
          res.dev_otp ? ` [Console OTP: ${res.dev_otp}]` : ""
        }${res.warning_duplicate_mobile ? " (Note: mobile matches another citizen account.)" : ""}`,
      );
      setSUser("");
      setSName("");
      setSEmail("");
      setSPhone("");
      setSPw("");
      setSPw2("");
      setCaptchaAns("");
    } catch (err) {
      setSignupErr(err instanceof Error ? err.message : "Registration failed.");
    }
  };

  const handleVerifySignupOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setSignupErr("");
    try {
      const res = await apiFetch<{ message: string }>(
        "/api/auth/register/verify-otp",
        {
          method: "POST",
          body: JSON.stringify({
            email: pendingSignupEmail,
            otp_code: signupOtp.trim(),
          }),
        },
      );
      setPendingSignupEmail("");
      setSignupOtp("");
      setSignupFlash(res.message);
    } catch (err) {
      setSignupErr(
        err instanceof Error ? err.message : "OTP verification failed.",
      );
    }
  };

  const handleTrackTicket = async (e: React.FormEvent) => {
    e.preventDefault();
    setTrackErr("");
    setTrackResult(null);
    try {
      const qs = new URLSearchParams({
        ticket: trackId.trim(),
        code: trackCode.trim(),
      });
      const res = await apiFetch<PublicTicketStatus>(
        `/api/public/track?${qs.toString()}`,
      );
      setTrackResult(res);
    } catch (err) {
      setTrackErr(err instanceof Error ? err.message : "Ticket lookup failed.");
    }
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-8">
      <div className="cgs-card mb-6 p-6">
        <div className="mb-2 h-1 w-20 rounded-full bg-blue-600" />
        <h1 className="text-2xl font-bold tracking-tight">
          Citizen Grievance Portal
        </h1>
        <p className="mt-1 text-sm cgs-muted">
          Five-Tier Role-Based Civic Complaint &amp; SLA Governance System —
          Andhra Pradesh
        </p>
      </div>

      {defaultPwActive && (
        <div className="mb-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-300">
          Seeded staff accounts require a password change on first login. Use the
          one-time passwords printed at startup or configured in <code>.env</code>.
        </div>
      )}

      <div className="mb-5 flex flex-wrap gap-2 border-b border-[var(--cgs-border)] pb-3">
        {[
          { id: "login", label: "Login", icon: LogIn },
          { id: "signup", label: "Sign Up", icon: UserPlus },
          { id: "track", label: "Track Ticket", icon: Search },
          { id: "transparency", label: "Public Transparency", icon: BarChart3 },
          { id: "privacy", label: "Privacy Notice", icon: Lock },
        ].map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id as PublicTab)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              tab === id
                ? "bg-blue-600 text-white"
                : "hover:bg-[var(--cgs-surface-muted)] cgs-muted"
            }`}
          >
            <Icon className="h-4 w-4" />
            {label}
          </button>
        ))}
      </div>

      {tab === "login" && (
        <div className="cgs-card p-6">
          {pendingOtp ? (
            <form onSubmit={handleVerifyStaffOtp} className="space-y-4">
              <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-sm">
                Two-step Email OTP required for{" "}
                <strong>{pendingOtp.role.replace("_", " ").toUpperCase()}</strong>{" "}
                ({pendingOtp.email}).
                {pendingOtp.dev_otp && (
                  <span className="ml-2 font-mono text-xs">
                    [Console OTP: {pendingOtp.dev_otp}]
                  </span>
                )}
              </div>
              {loginError && (
                <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-500">
                  {loginError}
                </div>
              )}
              <div>
                <label className="mb-1 block text-xs font-medium cgs-muted">
                  6-Digit Email OTP
                </label>
                <input
                  type="text"
                  maxLength={8}
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value)}
                  className="cgs-input"
                  required
                />
              </div>
              <div className="flex gap-2">
                <button
                  type="submit"
                  disabled={loginBusy}
                  className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  Verify &amp; Complete Login
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPendingOtp(null);
                    setOtpCode("");
                  }}
                  className="rounded-lg border border-[var(--cgs-border)] px-4 py-2 text-sm font-medium"
                >
                  Cancel
                </button>
              </div>
            </form>
          ) : (
            <>
              <form onSubmit={handleLogin} className="space-y-4">
                {loginError && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-500">
                    {loginError}
                  </div>
                )}
                <div>
                  <label className="mb-1 block text-xs font-medium cgs-muted">
                    Email or Username
                  </label>
                  <input
                    type="text"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className="cgs-input"
                    autoComplete="username"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium cgs-muted">
                    Password
                  </label>
                  <input
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="cgs-input"
                    autoComplete="current-password"
                  />
                </div>
                <button
                  type="submit"
                  disabled={loginBusy}
                  className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {loginBusy ? "Signing in..." : "Login"}
                </button>
              </form>

              <div className="mt-6 border-t border-[var(--cgs-border)] pt-4">
                <button
                  type="button"
                  onClick={() => setShowReset(!showReset)}
                  className="text-xs font-medium text-blue-600 hover:underline dark:text-blue-400"
                >
                  {showReset
                    ? "Hide Forgot Password"
                    : "Forgot Password? (One-Time Email Reset Code)"}
                </button>
                {showReset && (
                  <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
                    <div className="space-y-2 rounded-lg border border-[var(--cgs-border)] p-4">
                      <h3 className="text-sm font-semibold">
                        1. Request 15-Min Reset Code
                      </h3>
                      <input
                        type="text"
                        placeholder="Username or Registered Email"
                        value={resetIdentifier}
                        onChange={(e) => setResetIdentifier(e.target.value)}
                        className="cgs-input"
                      />
                      <button
                        type="button"
                        onClick={async () => {
                          try {
                            const r = await apiFetch<{ message: string }>(
                              "/api/auth/password-reset/request",
                              {
                                method: "POST",
                                body: JSON.stringify({
                                  identifier: resetIdentifier,
                                }),
                              },
                            );
                            setResetMsg(r.message);
                          } catch (err) {
                            setResetMsg(
                              err instanceof Error ? err.message : "Failed",
                            );
                          }
                        }}
                        className="rounded-md bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white"
                      >
                        Send Code
                      </button>
                    </div>
                    <div className="space-y-2 rounded-lg border border-[var(--cgs-border)] p-4">
                      <h3 className="text-sm font-semibold">
                        2. Confirm Reset Code
                      </h3>
                      <input
                        type="text"
                        placeholder="6-Digit Code"
                        value={confirmCode}
                        onChange={(e) => setConfirmCode(e.target.value)}
                        className="cgs-input"
                      />
                      <input
                        type="password"
                        placeholder="New Password (min 8 chars)"
                        value={confirmPw}
                        onChange={(e) => setConfirmPw(e.target.value)}
                        className="cgs-input"
                      />
                      <input
                        type="password"
                        placeholder="Confirm New Password"
                        value={confirmPw2}
                        onChange={(e) => setConfirmPw2(e.target.value)}
                        className="cgs-input"
                      />
                      <button
                        type="button"
                        onClick={async () => {
                          if (confirmPw !== confirmPw2) {
                            setResetMsg("Passwords do not match.");
                            return;
                          }
                          try {
                            const r = await apiFetch<{ message: string }>(
                              "/api/auth/password-reset/confirm",
                              {
                                method: "POST",
                                body: JSON.stringify({
                                  identifier: resetIdentifier,
                                  code: confirmCode,
                                  new_password: confirmPw,
                                }),
                              },
                            );
                            setResetMsg(r.message);
                          } catch (err) {
                            setResetMsg(
                              err instanceof Error ? err.message : "Failed",
                            );
                          }
                        }}
                        className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white"
                      >
                        Reset Password
                      </button>
                    </div>
                    {resetMsg && (
                      <p className="md:col-span-2 text-xs text-blue-600 dark:text-blue-400">
                        {resetMsg}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {tab === "signup" && (
        <div className="cgs-card p-6 space-y-4">
          <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs">
            Public sign-up creates a Citizen account only. Staff accounts are
            provisioned strictly via hierarchical invite links.
          </div>
          {signupFlash && (
            <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm text-emerald-700 dark:text-emerald-300">
              {signupFlash}
            </div>
          )}
          {signupErr && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-500">
              {signupErr}
            </div>
          )}

          <form onSubmit={handleRegister} className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Username (min 3 chars)
              </label>
              <input
                type="text"
                value={sUser}
                onChange={(e) => setSUser(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Full Name
              </label>
              <input
                type="text"
                value={sName}
                onChange={(e) => setSName(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Email Address (required)
              </label>
              <input
                type="email"
                value={sEmail}
                onChange={(e) => setSEmail(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Mobile Number (optional, 10-digit Indian mobile)
              </label>
              <input
                type="text"
                value={sPhone}
                onChange={(e) => setSPhone(e.target.value)}
                className="cgs-input"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Password (min 8 chars)
              </label>
              <input
                type="password"
                value={sPw}
                onChange={(e) => setSPw(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium cgs-muted">
                Confirm Password
              </label>
              <input
                type="password"
                value={sPw2}
                onChange={(e) => setSPw2(e.target.value)}
                className="cgs-input"
                required
              />
            </div>
            {captcha.question && (
              <div className="sm:col-span-2">
                <label className="mb-1 block text-xs font-medium cgs-muted">
                  {captcha.question}
                </label>
                <input
                  type="text"
                  value={captchaAns}
                  onChange={(e) => setCaptchaAns(e.target.value)}
                  className="cgs-input"
                  required
                />
              </div>
            )}
            <div className="sm:col-span-2">
              <button
                type="submit"
                className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700"
              >
                Create Account
              </button>
            </div>
          </form>

          {pendingSignupEmail && (
            <form
              onSubmit={handleVerifySignupOtp}
              className="mt-4 space-y-3 border-t border-[var(--cgs-border)] pt-4"
            >
              <label className="block text-xs font-semibold">
                Verify Email OTP for {pendingSignupEmail}
              </label>
              <div className="flex gap-2">
                <input
                  type="text"
                  maxLength={8}
                  value={signupOtp}
                  onChange={(e) => setSignupOtp(e.target.value)}
                  className="cgs-input max-w-xs"
                  placeholder="6-digit OTP"
                />
                <button
                  type="submit"
                  className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white"
                >
                  Verify Email
                </button>
              </div>
            </form>
          )}
        </div>
      )}

      {tab === "track" && (
        <div className="cgs-card p-6 space-y-4">
          <div>
            <h2 className="text-lg font-semibold">
              Public Ticket Status Lookup (No Login Required)
            </h2>
            <p className="text-xs cgs-muted">
              Enter your Ticket ID and either the first 3 characters of your
              registered email or the last 4 digits of your registered mobile.
            </p>
          </div>
          <form onSubmit={handleTrackTicket} className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <input
              type="text"
              placeholder="Ticket ID (e.g. CIV-2026-0001)"
              value={trackId}
              onChange={(e) => setTrackId(e.target.value)}
              className="cgs-input"
              required
            />
            <input
              type="text"
              maxLength={4}
              placeholder="First 3 email chars OR last 4 digits"
              value={trackCode}
              onChange={(e) => setTrackCode(e.target.value)}
              className="cgs-input"
              required
            />
            <button
              type="submit"
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
            >
              Check Ticket Status
            </button>
          </form>

          {trackErr && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-500">
              {trackErr}
            </div>
          )}

          {trackResult && (
            <div className="space-y-4 rounded-lg border border-[var(--cgs-border)] p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-semibold">
                  Ticket #{trackResult.incident_id}
                </div>
                <div className="flex items-center gap-2">
                  <Badge
                    label={trackResult.status}
                    variant={statusVariant(trackResult.status)}
                  />
                  <Badge
                    label={trackResult.priority}
                    variant={priorityVariant(trackResult.priority)}
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
                <div>
                  <span className="cgs-muted block">Department</span>
                  <strong>{trackResult.department}</strong>
                </div>
                <div>
                  <span className="cgs-muted block">District</span>
                  <strong>{trackResult.district || "-"}</strong>
                </div>
                <div>
                  <span className="cgs-muted block">Created</span>
                  <strong>{trackResult.created_at} UTC</strong>
                </div>
                <div>
                  <span className="cgs-muted block">SLA Due</span>
                  <strong>
                    {trackResult.due_at ? `${trackResult.due_at} UTC` : "-"}
                  </strong>
                </div>
              </div>
              {trackResult.timeline && trackResult.timeline.length > 0 && (
                <div>
                  <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide cgs-muted">
                    Public Status Timeline
                  </h4>
                  <ul className="space-y-1 text-xs">
                    {trackResult.timeline.map((ev, idx) => (
                      <li key={idx}>
                        <code className="cgs-muted">{ev.timestamp} UTC</code> —{" "}
                        {ev.event}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "transparency" && (
        <div className="cgs-card p-6 space-y-6">
          <div>
            <h2 className="text-lg font-semibold">
              Public District &amp; Ward Transparency Dashboard
            </h2>
            <p className="text-xs cgs-muted">
              Aggregated statistics only. Groups with fewer than 5 complaints are
              suppressed to prevent citizen re-identification.
            </p>
          </div>
          {transparency ? (
            <>
              <div className="grid grid-cols-3 gap-3">
                <div className="rounded-lg border border-[var(--cgs-border)] p-3">
                  <div className="text-xs cgs-muted">Total Reported</div>
                  <div className="text-xl font-bold">
                    {transparency.districts.total_complaints}
                  </div>
                </div>
                <div className="rounded-lg border border-[var(--cgs-border)] p-3">
                  <div className="text-xs cgs-muted">Visible Districts</div>
                  <div className="text-xl font-bold">
                    {transparency.districts.visible_districts.length}
                  </div>
                </div>
                <div className="rounded-lg border border-[var(--cgs-border)] p-3">
                  <div className="text-xs cgs-muted">Suppressed (&lt; 5)</div>
                  <div className="text-xl font-bold">
                    {transparency.districts.suppressed_groups_count}
                  </div>
                </div>
              </div>

              {transparency.districts.visible_districts.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                      <tr>
                        <th className="py-2 pr-3">District</th>
                        <th className="py-2 pr-3">Total</th>
                        <th className="py-2 pr-3">Awaiting</th>
                        <th className="py-2 pr-3">In Progress</th>
                        <th className="py-2 pr-3">Resolved</th>
                        <th className="py-2 pr-3">Resolution %</th>
                        <th className="py-2">Avg Hours</th>
                      </tr>
                    </thead>
                    <tbody>
                      {transparency.districts.visible_districts.map((d) => (
                        <tr
                          key={d.district}
                          className="border-b border-[var(--cgs-border)]/50"
                        >
                          <td className="py-2 pr-3 font-medium">{d.district}</td>
                          <td className="py-2 pr-3">{d.total}</td>
                          <td className="py-2 pr-3">{d.awaiting_assignment}</td>
                          <td className="py-2 pr-3">{d.in_progress}</td>
                          <td className="py-2 pr-3">{d.resolved}</td>
                          <td className="py-2 pr-3">{d.resolution_rate_pct}%</td>
                          <td className="py-2">
                            {d.avg_resolution_hours ?? "-"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="text-xs cgs-muted">
                  No district currently meets the minimum aggregation threshold of
                  5 complaints.
                </p>
              )}

              {transparency.areas.visible_areas.length > 0 && (
                <div>
                  <h3 className="mb-2 text-sm font-semibold">
                    Per-Ward / Area Transparency (&ge; 5 complaints)
                  </h3>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-[var(--cgs-border)] cgs-muted">
                        <tr>
                          <th className="py-2 pr-3">District</th>
                          <th className="py-2 pr-3">Area / Ward</th>
                          <th className="py-2 pr-3">Total</th>
                          <th className="py-2 pr-3">In Progress</th>
                          <th className="py-2 pr-3">Resolved</th>
                          <th className="py-2">Resolution %</th>
                        </tr>
                      </thead>
                      <tbody>
                        {transparency.areas.visible_areas.map((a, idx) => (
                          <tr
                            key={`${a.district}-${a.area}-${idx}`}
                            className="border-b border-[var(--cgs-border)]/50"
                          >
                            <td className="py-2 pr-3">{a.district}</td>
                            <td className="py-2 pr-3 font-medium">{a.area}</td>
                            <td className="py-2 pr-3">{a.total}</td>
                            <td className="py-2 pr-3">{a.in_progress}</td>
                            <td className="py-2 pr-3">{a.resolved}</td>
                            <td className="py-2">{a.resolution_rate_pct}%</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          ) : (
            <p className="text-xs cgs-muted">Loading public statistics...</p>
          )}
        </div>
      )}

      {tab === "privacy" && (
        <div className="cgs-card p-6 space-y-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-blue-500" />
            <h2 className="text-lg font-semibold">
              Privacy Notice (DPDP Act 2023 Compliance)
            </h2>
          </div>
          <pre className="whitespace-pre-wrap font-sans text-xs leading-relaxed cgs-muted">
            {privacyMd || "Loading privacy notice..."}
          </pre>
        </div>
      )}
    </div>
  );
}
