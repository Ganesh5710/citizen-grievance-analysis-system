# Changelog

All notable security, logic, UI, privacy, and code-structure changes completed during the codebase audit and cleanup.

## Unreleased — Simplified Citizen Address Form & Mandal Auto-Derivation
- **Simplified Address Picker (`ui/citizen/submission_form.py`, `src/components/StructuredAddressPicker.tsx`, `src/components/CitizenPortal.tsx`):**
  - Reduced visible address fields to the 5-step order: `Pincode` (optional, 6-digit auto-fill without overwriting edited fields unless disagreeing) -> `State` (default Andhra Pradesh) -> `District` (required) -> `Town / Village` (required) -> `Area / Locality` (required when areas exist for the chosen pincode/village, otherwise optional).
  - Removed Country, Mandal, House/Door number, Street/Colony, Landmark, and DIGIPIN inputs plus DIGIPIN mismatch banners from the citizen submission UI and replaced the privacy caption with the concise single-line notice.
- **Core Resolution, Routing & Empty-Field Display (`core/locations/queries.py`, `core/complaints/submission.py`, `backend/routers/complaints.py`, `ui/shared/complaint_views.py`, `src/components/ComplaintDetailModal.tsx`):**
  - Auto-set `DEFAULT_COUNTRY` (`India`), derived `mandal_id` from the selected `Town / Village` across all resolution paths (rejecting villages without a mapped mandal instead of saving `NULL`), removed `"requires street or landmark"` validation and submission-path DIGIPIN flagging while leaving `geo/digipin.py` and the staff DIGIPIN converter intact, formatted address summaries as `"Area, Village, District, State, Pincode"`, resolved coordinates via `area centroid -> district centroid`, and hid empty address fields instead of displaying `"None"` or blank rows.

## Unreleased — Remove Email & Mobile OTP Login Gate
- **Direct Password Login (`core/auth/sessions.py`, `app.py`, `backend/routers/auth.py`, `src/components/AuthLanding.tsx`):**
  - Updated `requires_login_otp()` to return `False` for all roles (`state_head`, `super_admin`, `admin`, `employee`, `user`) and removed the login OTP prompt/challenge gate (`staff_login_otp_form`, `pending_staff_otp`, `/api/auth/login/verify-otp`, and empty-email login block) so all accounts sign in directly with email/username + password (no email OTP or mobile OTP required on login).

## Phase 0–6 Stability, Security, API Contracts & PostgreSQL Parity
- **Phase 0 & 1 (Database Reset, Config, UTC Timestamps, Lockout & Bootstrap):**
  - Dynamically resolved `DATABASE_URL` and `CGS_DB_PATH` inside `core/database/connection.py` via `get_secret_or_env()` (`st.secrets` -> `os.environ`) with writable temp fallback on read-only mounts; aligned `app.py` schema revision check with `_CGS_SCHEMA_REV`.
  - Standardized UTC ISO 8601 (`%Y-%m-%dT%H:%M:%SZ`) formatting/parsing (`format_utc` / `parse_utc`) across auth, anomaly detection, moderation, and `time.gmtime` UTC logging (`core/logging_setup.py`).
  - Included `locked_until` & `failed_login_attempts` in `_USER_SELECT`, stopped extending active locks on retry, synced admin/officer district+mandal+department bindings in `bootstrap_app()`, kept console OTP UI flows working, and added `"remove before launch"` label on `DEBUG_LOGIN`.
- **Phase 2 (Startup Crashers & Portable ML Paths):**
  - Pinned missing runtime packages (`matplotlib`, `numpy`, `pydantic`, `scipy`) in `requirements.txt` and moved `matplotlib` imports to lazy helpers in `core/reports.py` and `ml/trainer.py`.
  - Stored project-relative POSIX paths in `ml/models/active_model.json` and `ml/trainer.py` metadata with cross-platform Windows backslash normalization in `ml/classifier.py` and `core/ml_service.py`.
  - Updated `core/health.py` to check `active_model.json`, report `degraded` when `uploads_dir` is unwritable, and return HTTP `503` from `/api/health` when status is not `"ok"`.
- **Phase 3 (Security, Jurisdiction/RBAC, Lifecycle, SLA, Privacy & Quota):**
  - Blocked email self-verification bypass in `verify_user_email()` and UI, enforced case-insensitive `lower(username)` uniqueness, preserved caller's session on `change_own_password()`, hydrated `jurisdiction_units` consistently, and blocked empty-email staff logins from skipping staff OTP.
  - Enforced mandal/district checks across `get_suggested_employee`, `review_withdrawal_request`, `transfer_complaint`, `update_complaint_location`, `remove_image`, `add_after_images`, `acknowledge_escalation`, `resolve_review_item`, `merge_complaints`, and `unmerge_complaint`.
  - Scoped `super_admin` metrics, moderation logs, anomaly alerts, performance metrics, and notification inbox to own district; fixed `dist=1` vs `dist=10` substring bug in `get_audit_logs()`.
  - Guarded terminal complaint statuses on assign/transfer/location/claim/accept, excluded `Withdrawn` across load counts & deactivation cascades, preserved `total_paused_seconds` on `due_at` recomputation, restored pre-pause status on `resume_complaint_sla`, reset `escalation_level=0` / `resolved_at=NULL` on `Upheld_Reopened`, notified citizens on SLA auto-close, and scrubbed all PII/media/OTP/log artifacts in `_anonymize_user_in_conn()` while refunding failed email quota slots.
- **Phase 4 (FastAPI, Next.js & CI Contracts):**
  - Fixed `/suggested-employees` missing actor, `/feedback` arguments, `GET /{id}` `ml_top_terms` list handling, `/merge` `duplicate_ids` list iteration, and `/weekly-summary` response typing.
  - Replaced in-memory `_CAPTCHA_SALT` / `_PENDING_STAFF_LOGINS` with cross-worker HMAC-signed tokens (`CGS_AUTH_SECRET` or persisted DB key).
  - Aligned `src/components/CitizenPortal.tsx` and `src/components/StaffPortal.tsx` (`complaint_id`, `"Confirmed Spam"`, `ml_suggested_department`, `predicted_volume`) and added `tsc --noEmit` + `next build` to `.github/workflows/ci.yml`.
- **Phase 5 & 6 (E2E Proof & PostgreSQL Parity):**
  - Added AppTest 4-role console-OTP login proof and end-to-end complaint lifecycle/export/privacy/lockout suite (`tests/test_phase5_e2e_proof.py`).
  - Added remote `sslmode=require` + Supabase transaction pooler `prepare_threshold=None` support in `connection.py`, exposed `rowcount` on `_PgResultProxy`, removed nonexistent tables from `_SERIAL_ID_TABLES`, fixed `sqlite_master` introspection and Postgres-safe migrations (`docs/postgres_migration.md`), and expanded `.github/workflows/ci.yml` to run full tests on Postgres.

## Unreleased — Streamlit Cloud Login Diagnostics, Strict Secrets Bootstrap & OTP/Reset Clearing
- **Safe `st.secrets` Lookup & Strict `SEED_PASSWORD` (`core/config.py`, `core/database/bootstrap.py`, `app.py`, `scripts/seed_users.py`):**
  - Updated `_read_st_secret()` to read via `st.secrets.get(key)` inside `try/except` so missing keys or `secrets.toml` files never crash.
  - Updated `bootstrap_app()` to reconcile `email` (lowercase), `username`, `role`, `is_active=1`, and `email_verified=1` for all 4 seeded accounts (`superadmin@example.com`, `admin@example.com`, `officer@example.com`, `citizen@example.com`) on every start, create missing accounts only when `SEED_PASSWORD` is configured (no silent random password generation), and display `"SEED_PASSWORD is not set in Secrets"` in red in the UI when unset.
  - Restricted password overwrites of existing seeded accounts strictly to `RESET_LOGIN_LOCKS == "true"` (or explicit CLI `--reset-passwords`), clearing `login_attempts`, `email_otps`, `password_reset_codes`, `password_reset_rate_limits`, and `users` lock fields while logging a single non-secret line.
  - Updated `app.py` startup bootstrap to include secret/flag hashes in `@st.cache_resource` and execute `bootstrap_app()` directly when `RESET_LOGIN_LOCKS == "true"` so cache never hides recovery resets.
- **Distinct Auth Error Messages & Temporary Diagnostics (`core/auth/sessions.py`, `app.py`):**
  - Added distinct `"Verification code required"` error handling for pending email verification and empty OTP submissions alongside `"Wrong email or password"`, `"Account deactivated"`, and `"Too many attempts, try again in N minutes"`.
  - Added a temporary diagnostics panel below the login form gated behind `DEBUG_LOGIN == "true"` (`# TEMPORARY DEBUG PANEL: remove before public launch.`).
- **Tests (`tests/test_bootstrap_and_lockout.py`, `tests/test_audit_fixes.py`):**
  - Expanded proof tests for email + short username logins across all 4 roles, missing-secret UI warning, `RESET_LOGIN_LOCKS` password overwrite & table wipe, lockout expiry/reset, unknown-username isolation, console staff OTP display/acceptance, and `DEBUG_LOGIN` panel rendering.

## Previous Release Notes — Streamlit Cloud Bootstrap & Per-Account Lockout Fix
- **Startup Self-Bootstrap (`app.py`, `core/database/bootstrap.py`, `core/config.py`, `scripts/seed_users.py`):**
  - Added `@st.cache_resource` cached startup bootstrap (`_run_startup_bootstrap()` -> `bootstrap_app()`) in `app.py` so Streamlit Cloud automatically creates schema tables, loads default location data, and creates/updates the 4 active, email-verified accounts (`superadmin@example.com`, `admin@example.com`, `officer@example.com`, `citizen@example.com`) using the same Argon2id `hash_password()` used at login.
  - Added `get_secret_or_env()` and `get_secret_or_env_bool()` in `core/config.py` so `SEED_PASSWORD` and `RESET_LOGIN_LOCKS` read `st.secrets` first and fall back to environment variables; when `SEED_PASSWORD` is unset on an empty DB, generates one random password and prints it once to app logs (never in UI).
  - Added one-time recovery flag `RESET_LOGIN_LOCKS="true"` at startup to clear `login_attempts`, `users.failed_login_attempts`, and `users.locked_until` when troubleshooting locked deployments (no-op when unset).
  - Refactored `scripts/seed_users.py` to delegate to `core.database.bootstrap_app()` and support `--reset-passwords`.
- **Per-Account Lockout & Split Auth Messages (`core/auth/helpers.py`, `core/auth/sessions.py`):**
  - Fixed lockout key to normalize per existing account (`username` / `email` pair in `users` + `login_attempts`) rather than locking nonexistent identifiers.
  - Routed attempts against nonexistent identifiers into a separate global limiter (`__global_unknown_attempts__`, `CGS_UNKNOWN_LOGIN_MAX_ATTEMPTS=25`) that never creates account locks or blocks real users.
  - Enforced 15-minute expiry (`CGS_LOCKOUT_MINUTES=15`) checked on every attempt, resetting failed counters to `0` on successful login and keeping distinct errors: `"Wrong email or password"`, `"Account deactivated"`, and `"Too many attempts, try again in N minutes"`.
- **Tests (`tests/test_bootstrap_and_lockout.py`, `tests/test_audit_fixes.py`, `tests/test_permissions.py`, `.env.example`):**
  - Added `tests/test_bootstrap_and_lockout.py` covering double-run idempotent bootstrap on fresh SQLite DBs, all 4 role logins via `st.secrets`, 5-failure lockout + simulated timeout expiry + counter reset, unknown-username isolation, and `RESET_LOGIN_LOCKS`.

## Security & Authentication
- Switched password hashing in `core/security.py` to Argon2id (`argon2-cffi`) with transparent PBKDF2 legacy verification and automatic re-hash on successful login (`core/auth/sessions.py`).
- Enforced password strength policy in `core/utils.py` (`validate_password_strength`: 8-128 chars, uppercase, lowercase, digit or symbol, rejects common weak passwords).
- Added server-side input normalization and validation in `core/utils.py` and `core/auth/`:
  - `username`: unique, `^[A-Za-z][A-Za-z0-9_]{2,19}$`.
  - `full_name`: whitespace-trimmed and normalized to title case.
  - `phone`: validated as 10-digit Indian mobile (`^[6-9]\d{9}$`).
  - `email`: format-checked before persistence.
- Enforced email OTP activation on public sign-up (`register(..., require_email=True)` sets `is_active=0, email_verified=0` until `verify_email_otp(..., "signup", ...)` succeeds).
- Hardened password reset OTPs in `core/auth/passwords.py`: default 10-minute expiry (`CGS_RESET_CODE_TTL_MINUTES=10`), hourly request rate limiting, single-use redemption, and brute-force verification tracking/invalidation via `password_reset_rate_limits`.
- Added Streamlit `st.secrets` fallback alongside environment variables in `core/config.py`.
- Hardened public ticket lookup in `core/public_status.py` and `backend/routers/public.py`: non-sequential `CIV-XXXXXXXX` ticket IDs, separate transaction for rate-limit counters so failed attempts cannot roll back, per-`(client_key, ticket)` 15-minute lockout after 5 failures, and one generic error message so ticket existence is never leaked.
- Escaped notification titles/bodies in `ui/shared/complaint_views.py` without unsafe HTML injection.

## Privacy & Data Governance
- Updated `get_privacy_notice_markdown()` in `core/privacy.py` to match implemented controls, add consent statement, right to correction, Grievance Officer contact (`CGS_GRIEVANCE_OFFICER_CONTACT`), and minors' data handling, and state "designed with the DPDP Act, 2023 in mind".
- Implemented `purge_expired_personal_data()` (`730`-day default retention via `CGS_DATA_RETENTION_DAYS`) in `core/privacy.py` and scheduled it inside `scripts/run_escalations.py`.
- Added optional `full_name` correction support in `update_own_preferences()` (`core/auth/sessions.py`) and the Notification/Profile Preferences UI.

## UI Cleanup
- Configured `.streamlit/config.toml` (`toolbarMode = "minimal"`, `gatherUsageStats = false`) and updated `ui/shared/styles.py` to hide Streamlit's default menu/footer/toolbar, suppress `"Press Enter to submit form"` overlap, remove tab focus outlines and `.cgs-top-line` gradient bars, unify font sizing, and add mobile breakpoints.
- Removed the `"Public sign-up creates a Citizen account only."` banner and stale `CIV-2026-0001` placeholder IDs.
- Simplified `app.py` landing tabs to `Login`, `Sign Up`, and `Track Ticket`, moving `Public Transparency` and `Privacy Notice` to secondary `?view=` routes linked from footer buttons.
- Merged duplicate district and area transparency panels into a single view via `get_public_transparency_summary()` (`core/analytics_geo.py`) with a clear empty state and `< 5` complaint suppression.

## Code Organization & Cleanup
- Split oversized modules into cohesive packages under 1,000 lines per file:
  - `core/auth.py` -> `core/auth/` (`helpers.py`, `sessions.py`, `passwords.py`, `staff.py`)
  - `core/database.py` -> `core/database/` (`connection.py`, `schema.py`, `migrations.py`, `bootstrap.py`)
  - `core/locations.py` -> `core/locations/` (`normalize.py`, `loaders.py`, `queries.py`, `jurisdictions.py`)
  - `core/complaints.py` -> `core/complaints/` (`helpers.py`, `queries.py`, `submission.py`, `assignment.py`, `workflow.py`, `appeals_transfers.py`)
  - `ui/shared.py` -> `ui/shared/` (`styles.py`, `complaint_views.py`, `complaint_controls.py`, `staff_dashboard.py`, `analytics_views.py`)
  - `ui/super_admin.py` -> `ui/super_admin/` (`users_depts.py`, `models_oversight.py`)
  - `ui/citizen.py` -> `ui/citizen/` (`submission_form.py`)
- Centralized shared UTC timestamp and input helpers in `core/utils.py`.
- Moved `clean_text` to `ml/features.py`, removed unreferenced legacy artifacts (`model/`, `outputs/`, `output.png`), removed unused dependencies (`langdetect`, `deep-translator`, `scikit-image`), and pinned all dependencies in `requirements.txt`.
- Simplified `README.md` and added `tests/test_audit_fixes.py`.
