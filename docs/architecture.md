# System Architecture

## 1. Overview & 5-Tier Governance Hierarchy

The Citizen Grievance Analysis System is a Python / Streamlit application backed by SQLite (local WAL mode) or PostgreSQL (production via SQLAlchemy Core pooling), Plotly visualization (`theme="streamlit"`), and scikit-learn NLP models.

```mermaid
flowchart TD
    C["Citizen (user)"] -->|"Submit w/ Structured AP Address + DIGIPIN"| Q["Awaiting Assignment Queue"]
    Q -->|"Mandal / Urban Admin assigns"| E["Field Employee (employee)"]
    E -->|"Accept, Inspect, Upload After-Photo, Resolve"| R["Resolved -> 7d Auto-Close or Reopen"]
    R -->|"Closed Appeal (1x)"| SA["District Super Admin (super_admin)"]
    Q -->|"4h Unassigned or L1 SLA Breach"| MA["Mandal Admin (admin)"]
    MA -->|"L2 SLA Breach / Vacancy Skip"| SA
    SA -->|"L3 SLA Breach / Vacancy Skip"| SH["State Head (state_head - Read-Only on Tickets)"]
```

## 2. Layered Package Structure

- **Entry & UI (`app.py`, `ui/`)**
  - `app.py`: Auth gate, 48h setup invite onboarding (`?setup_token=`), Email OTP verification, persistent session restoration, `?health=1` diagnostic JSON, Public Ticket Status Lookup (first-3 email / last-4 mobile), Public District & Area Transparency (`<5` suppressed).
  - `ui/citizen.py`: 2-step Department -> Cascading Structured Address (`Country > State > District > Mandal > Town/Village > Area + Pincode` & DIGIPIN) form, Duplicate Cluster check, QR Code tracking, Appeals, DPDP export/anonymization, Citizen Assistant Chatbot, and `@st.fragment(run_every=30)` live status counts.
  - `ui/employee.py`, `ui/admin.py`, `ui/super_admin.py`, `ui/state_head.py`, `ui/shared.py`: Role-tailored dashboards with 30-second live KPI fragments isolated from user inputs, bulk actions, canned remarks, village coverage configuration (`small`/`medium`/`large`), district/mandal rankings, appeal review, and review queue.
- **Service & Security Layer (`core/`)**
  - `core/permissions.py`: `PERMISSIONS` matrix, `ROLE_RANK`, `ALLOWED_CHILD_ROLE`, `require()`.
  - `core/auth.py`: Email-or-username login, E.164 Indian mobile normalization (`+91XXXXXXXXXX`), hashed 6-digit Email OTP (`email_otps`), persistent hashed `sessions`, strict 1-tier downward staff invites (`invite_tokens`), upward deactivation cascades & vacancy tracking.
  - `core/database.py`: Dual SQLite + pooled PostgreSQL connection factory (`PostgresConnectionAdapter`, `_DualRow`, `INTEGRITY_ERRORS`, `DatabaseUnavailableError`, SQLite DDL/DML translation) & non-destructive schema migrations.
  - `core/complaints.py`, `core/sla.py`, `core/oversight.py`: Submission, assignment ranking (`suggest_employees_ranked`), `Paused` SLA pause/resume timer shifting, 4-tier vacancy-skipping escalations (`L0 -> L1 -> L2 -> L3`), bulk assign/close, appeals (`complaint_appeals`), audit trail (`audit_logs` with `actor='system'` for automation), district/mandal rankings.
  - `core/locations.py`, `geo/digipin.py`: India Post pincodes & AP LGD hierarchy queries + official DIGIPIN codec.
  - `core/images.py`: EXIF/GPS stripping + `STORAGE_BACKEND` (`local` / `db` / `gcs` with graceful DB fallback).
  - `core/chatbot.py`, `core/public_status.py`, `core/reports.py`, `core/privacy.py`, `core/health.py`: IDOR-safe grounded Citizen Chatbot, zero-PII public ticket lookup, CSV/Excel/PDF exports with CSV formula neutralization, DPDP export/anonymization.
- **NLP, ML & Notifications (`nlp/`, `ml/`, `analytics/`, `notifications/`)**
  - `nlp/duration.py` & `core/priority_rules.py`: Deterministic multilingual duration extraction + YAML priority rules.
  - `ml/` & `core/ml_service.py`: TF-IDF/LinearSVC department/priority classifier + versioned governance (`state_head` promotes/retrains; `super_admin` read-only).
  - `analytics/`: Volume forecasting (`SARIMA`) and resolution ETA prediction.
  - `notifications/service.py`: In-app inbox + Brevo SMTP queue with 250/day daily quota guard (`90%` pauses non-essential alerts while keeping OTP/reset active; `100%` fail-safe lock).
