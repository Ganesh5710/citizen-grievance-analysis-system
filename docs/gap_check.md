# Master Specification Gap Audit

Audited against the current codebase (`citizen_grievance_project`) prior to Phases 1-9 implementation.
Every requirement is classified strictly as `PRESENT`, `PARTIAL`, or `MISSING` with file references.

## Phase 0: Baseline Audit, Repo Cleanup & Secret Removal

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Local SQLite backup before destructive schema edits | `PRESENT` | `backups/cgs_backup_20261129_034534_771384.db` created via `scripts/backup.py`. |
| Git history purged of `complaints.db`, `.env`, `uploads/` | `PRESENT` | Purged `complaints.db` across all commits with `git filter-branch`; `.gitignore` updated (`backups/`, `*.db`, `.env`, `uploads/`). |
| No default passwords anywhere in code or import | `PRESENT` | Removed import-time `seed_demo_accounts()` from `core/database.py`; `_DEMO_ACCOUNT_SPECS` already avoids hardcoded default literals. |
| Production seed (`scripts/seed_production.py` + 48h hashed `invite_tokens`) | `PRESENT` | Implemented in `scripts/seed_production.py`, `core/auth.py` (`create_setup_invite`, `redeem_invite_token`), and `app.py` (`?setup_token=`). |
| Service-layer RBAC (`require()`) & parameterized SQL | `PRESENT` | Enforced across `core/*.py`; `tests/test_security.py` covers injection, XSS escaping, lockout, upload checks. |
| Legacy submit bypass & unrestricted self-claim locked | `PRESENT` | `core/complaints.py` `submit_complaint()` rejects missing `district_id`; `claim_complaint()` blocks self-claim unless district `allow_self_claim=1`. |

## Phase 1: 5-Tier Hierarchy, `jurisdiction_units`, `village_coverage` & Staff Invites

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| 5-tier role schema (`state_head`, `super_admin`, `admin`, `employee`, `user`) | `PARTIAL` | `state_head` added to `users` CHECK constraint in `core/database.py`; `core/permissions.py`, `ui/state_head.py`, and role-scope logic still reflect 4-tier `super_admin > admin > employee > user`. |
| `jurisdiction_units` (`state`, `district`, `mandal`, `urban_body`, `town_village`) & `user_jurisdictions` tables | `MISSING` | Current `users` has `district_id` and `mandal_id` columns and `admin_jurisdictions` table only. |
| `village_coverage` (`small`/`medium`/`large`, default `1`/`2`/`3` targets per village) | `MISSING` | Not yet implemented. |
| Strict downward account creation (1 tier below, within jurisdiction) | `PARTIAL` | `core/auth.py` validates creator rules for old 4-tier hierarchy; needs update to enforce 5-tier rules and prevent self-demote or deactivating last `state_head`. |
| Staff invite flow (employee ID, official email, domain allowlist, 48h link) | `PARTIAL` | `invite_tokens` & `create_setup_invite` exist; staff invite fields (`employee_id`, `CGS_STAFF_EMAIL_DOMAINS`, mandal/district/village binding) needed in Phase 1. |
| Deactivation cascades open work up chain (`employee -> admin -> super_admin -> state_head`) + vacancy flag | `MISSING` | Current deactivation in `core/auth.py` unassigns to `Awaiting Assignment` without upward fallback notification or vacancy flag. |

## Phase 2: Identity, Email + Password Login, Email OTP & Persistent Sessions

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Required unique email per user & username-or-email login | `PARTIAL` | `users.email` is currently optional (`""`) and not globally unique for citizens; `login()` checks `username` only while `request_password_reset()` supports both. |
| Validated E.164 Indian mobile (`mobile_verified=0`, duplicate citizen warning, unique staff mobile) | `PARTIAL` | `_validate_contact_fields()` checks 7-15 digits only; E.164 normalization, `mobile_verified` badge, and uniqueness rules missing. |
| Persistent server-side `sessions` table (survives browser refresh, revoked on logout/pw change/deactivation) | `MISSING` | Currently relies solely on Streamlit in-memory `st.session_state` with 30-min idle helper. |
| 6-digit hashed Email OTP (10m expiry, max 5 attempts, 60s cooldown) for signup/pw reset/email change/staff login | `PARTIAL` | `password_reset_codes` implements hashed 6-digit codes for password reset only; signup OTP, email-change OTP, attempt lockouts, cooldowns, and mandatory staff login OTP (`state_head`/`super_admin`/`admin` always; `employee` new device / >14d) missing. |
| Brevo 250/day quota guard (`email_send_logs`, 90% warning/deferral, 100% graceful lock, per-email/IP rate limits) | `MISSING` | `EMAIL_DAILY_LIMIT` & `.env.example` added in Phase 0; runtime counters & quota enforcement in Phase 2. |

## Phase 3: Structured Address, AP Official Data, DIGIPIN & DPDP Privacy

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Full `countries > states > districts > mandals > towns_villages > areas > pincodes` hierarchy | `PRESENT` | Implemented in `core/database.py` & `core/locations.py`. |
| Official AP India Post (`10,681` rows) & LGD AP (`17,954` rows, `688` mandals) datasets + loader | `PRESENT` | Loaded idempotently via `scripts/load_locations.py` with `location_load_logs`. |
| Official India Post DIGIPIN encode/decode (`geo/digipin.py`) + citizen address form (no map picker) | `PRESENT` | `geo/digipin.py` verified; `ui/citizen.py` uses cascading dropdowns outside `st.form` + pincode lookup. |
| Staff view shows complete structured address & DPDP anonymization/retention (`core/privacy.py`) | `PRESENT` | Implemented in `ui/shared.py` and `core/privacy.py` + `tests/test_privacy_and_audit.py`. |

## Phase 4: End-to-End Complaint Workflow, Storage Backends, SLA Pause & Appeals

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Storage backend abstraction (`local` / `db` / `gcs` via `STORAGE_BACKEND`) | `MISSING` | `core/images.py` currently saves image files to local disk `uploads/` only. |
| Cross-village / smart employee suggestion aware of `village_coverage` | `PARTIAL` | `_pick_least_loaded_employee` exists; needs `village_coverage` + village-unit ranking and explicit cross-village suggestion panel. |
| SLA policy defaults, breach warnings (`<4h` / `<25%`), and **SLA Pause / Resume** | `PARTIAL` | SLA calculation & escalations exist in `core/sla.py`; `Paused` timer pause/resume tracking excluding paused duration missing. |
| 4-tier vacancy-skipping escalation chain (`employee > mandal admin > district super_admin > state_head`, `4h` unassigned -> `super_admin`, overdue -> `+24h` -> `+48h`) | `PARTIAL` | Current `core/sla.py` uses 3-tier escalation; needs update for 5-tier hierarchy & vacancy skipping. |
| Canned remarks & bulk assign / close for admins | `MISSING` | Not yet implemented. |
| Citizen **Appeals** (`complaint_appeals`, once per `Closed` ticket to district `super_admin`) | `MISSING` | Reopen/feedback exists (`core/complaints.py`), separate once-per-ticket appeal workflow missing. |

## Phase 5: Priority Rules, Hybrid ML Classifier & Abuse Controls

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Deterministic duration extractor (`nlp/duration.py`), `config/priority_rules.yaml`, hybrid priority | `PRESENT` | Implemented and tested (`tests/test_duration.py`, `tests/test_priority_rules.py`). |
| `priority_rules.yaml` editor & ML promote/retrain restricted to `state_head` (`super_admin` view-only) | `MISSING` | Currently scoped to `super_admin` as global top role; needs update to `state_head` vs read-only `super_admin`. |
| Hybrid TF-IDF + LogisticRegression classifier (`ml/`), review queue (`ml/review_queue`), metrics disclosure | `PRESENT` | Implemented (`ml/predict.py`, `core/ml_service.py`, `docs/ml_evaluation.md`). |
| Moderation / spam blocking (`config/moderation_rules.yaml`, `core/moderation.py`) | `PRESENT` | Implemented and tested; appeal/unblock role alignment needed for `state_head`/`super_admin`. |

## Phase 6: Duplicate Clusters, Forecasting, 5-Tier Dashboards & Auto-Refresh

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Duplicate cascade (`digipin_cell -> area -> pincode`) & `Me Too` supports | `PRESENT` | `core/clusters.py` + `complaint_supports`. |
| SARIMA vs naive baseline (`ml/forecast.py`) & `HistGradientBoostingRegressor` ETA (`ml/resolution_eta.py`) | `PRESENT` | Implemented and benchmarked against baseline. |
| `st.fragment(run_every=30)` auto-refresh on live tables/KPIs without form loss | `MISSING` | Not yet wrapped on `ui/citizen.py`, `ui/employee.py`, `ui/admin.py`, `ui/super_admin.py`, `ui/state_head.py`. |
| 5-tier distinct dashboards (`state_head` district comparison, coverage, vacancies, escalations; `super_admin` mandal ranking, admin activity) | `PARTIAL` | Current `ui/super_admin.py` holds global controls mixed with district views; needs split into `ui/state_head.py` and district-scoped `ui/super_admin.py`. |
| Per-ward/area `<5` suppression & zero PII in public transparency | `PRESENT` | `core/public_status.py` suppresses groups `<5`; extend cleanly with area/ward breakdown without PII. |

## Phase 7: Notifications, Public Status Lookup, Reports & Citizen Chatbot

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| Notification center (`in_app` + queued SMTP, 3 retries, privacy-minimal emails) | `PRESENT` | Implemented in `notifications/service.py`; add `appeal` & `invite` event handling + quota guard in Phase 2/7. |
| Public ticket lookup verification rule | `PARTIAL` | `core/public_status.py` currently matches *last 4 chars of email*; Master Spec specifies *first 3 characters of registered email OR last 4 digits of mobile*. |
| CSV, multi-sheet Excel `.xlsx`, multi-page PDF reports + audit CSV | `PRESENT` | Implemented in `core/reports.py` (`test_phase6_reports.py`). |
| Citizen Chatbot Assistant (rule-based grounded in own tickets/status/timeline/contacts, optional LLM flag) | `MISSING` | Not yet implemented. |

## Phase 8 & 9: PostgreSQL Parity, Cloud Run / Render / GCS, Security & Documentation

| Requirement | Status | Evidence & Notes |
| --- | --- | --- |
| SQLite + PostgreSQL query & migration parity + friendly DB unavailable error + pooling | `PARTIAL` | PostgreSQL adapter exists in `core/database.py`; new schema migrations, `lastrowid` / placeholder parity, and Postgres CI job need verification. |
| `Dockerfile` honoring `PORT` env var + Cloud Run (`docs/deployment_gcp.md`) & Render (`docs/deployment_render.md`) docs | `PARTIAL` | `Dockerfile`, `docker-compose.yml`, and `render.yaml` exist; update `Dockerfile` for dynamic `${PORT}` and write `docs/deployment_gcp.md` & `docs/deployment_render.md`. |
| Scheduled escalation script (`scripts/run_escalations.py`) & CI PostgreSQL + Docker build test | `PARTIAL` | `scripts/run_sla_check.py` / `.github/workflows/ci.yml` exist; add/align `scripts/run_escalations.py` + Postgres service container & Docker build check in CI. |
| End-to-end test suite, security abuse cases, architecture diagrams & final demo/test docs | `PARTIAL` | `73` passing tests exist; update role tests for 5-tier hierarchy and add Phase 0-8 master tests + final docs. |
