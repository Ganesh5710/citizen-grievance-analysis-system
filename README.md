# Citizen Grievance Portal

Role-based civic complaint management system built with Python, Streamlit, SQLite (`WAL` mode) / PostgreSQL, scikit-learn, and Plotly.

## Setup

### Local Development

```bash
cd citizen_grievance_project
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
streamlit run app.py
```

### Bootstrap First Administrator

No default passwords are hardcoded. To create the initial `state_head` account and send a one-time 48-hour setup link:

```bash
python scripts/seed_production.py --email admin@example.org --name "State Grievance Head"
```

### Scheduled Maintenance

```bash
python scripts/run_escalations.py
```

This runs SLA escalation checks, unassigned alerts, priority aging, 7-day auto-close, and the 730-day personal-data retention purge (`CGS_DATA_RETENTION_DAYS`).

## Environment Variables

See `.env.example` for the full list. Key variables:

- `DATABASE_URL`: PostgreSQL URL (`postgresql+psycopg://...`). Leave empty for local SQLite (`CGS_DB_PATH`).
- `CGS_UPLOADS_DIR`: Directory for uploaded complaint images (default: `uploads`).
- `SMTP_MODE`: `console` (log OTP/setup emails in dev) or `live` (send via `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`).
- `CGS_RESET_CODE_TTL_MINUTES`: Expiry window in minutes for password reset codes (default: `10`).
- `CGS_RESET_RATE_LIMIT_PER_HOUR`: Maximum reset requests per identifier per hour (default: `5`).
- `CGS_PUBLIC_LOOKUP_RATE_LIMIT_PER_HOUR`: Maximum public ticket tracking requests per hour (default: `30`).
- `CGS_DATA_RETENTION_DAYS`: Days after resolution/closure before inactive accounts and citizen links are anonymized (default: `730`).
- `CGS_GRIEVANCE_OFFICER_CONTACT`: Grievance Officer contact displayed in the Privacy Notice.
- `APP_BASE_URL` / `PUBLIC_BASE_URL`: Base URL used in tracking links and setup invitations.

## Roles

- `user` (Citizen): Self-registers (email OTP verification required), submits complaints, attaches photos (up to 3 images, 5 MB each, EXIF/GPS stripped), supports nearby similar complaints, tracks tickets, submits ratings/appeals, exports data (`JSON`/`CSV`), and anonymizes own account.
- `employee`: Assigned to a village/town unit and department. Accepts assigned tasks, updates status, posts public remarks/internal notes, uploads after-photos, and resolves with a closing note (min 10 characters).
- `admin`: Jurisdiction-scoped to a mandal or urban body. Assigns/reassigns tasks, edits department/priority, overrides status with reason, handles transfers/merges/review queue items, manages village coverage, and creates/deactivates employees in its jurisdiction.
- `super_admin`: District-scoped. Oversees mandals, reassigns across mandals, soft-deletes complaints with reason, manages mandal admins, and views SLA/rules/ML models.
- `state_head`: State-wide read-only complaint oversight. Manages districts, `super_admin` accounts, departments, SLA policies, priority rules, ML model promotion, location datasets, and full audit logs.

Public `Track Ticket` lookups use non-sequential ticket IDs (`CIV-XXXXXXXX`), require verification against the reporter's email prefix or mobile suffix, enforce per-client rate limiting and temporary lockout, and suppress public transparency groups with fewer than 5 complaints.

## Running Tests and Lint

```bash
ruff check .
pytest tests/ -q
```
