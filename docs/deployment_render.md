# Deploying to Render (Web Service + Render PostgreSQL + Cron Job)

## 1. Provision Render PostgreSQL
1. In the Render Dashboard, create a **PostgreSQL** instance (PostgreSQL 16).
2. Copy the **Internal Database URL** and prefix scheme for psycopg v3:
   `postgresql+psycopg://<user>:<password>@<host>/<db>`

## 2. Create the Render Web Service (Docker)
- **Runtime:** Docker (`Dockerfile` honors `$PORT` automatically)
- **Health Check Path:** `/?health=1`
- **Environment Variables:**
  - `DATABASE_URL`: `postgresql+psycopg://...`
  - `STORAGE_BACKEND`: `db` (recommended on Render unless using external S3/GCS bucket, because container filesystem is ephemeral)
  - `SMTP_MODE`: `smtp` (or `console` for staging)
  - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM_ADDRESS`, `MAIL_FROM_NAME`
  - `EMAIL_DAILY_LIMIT`: `250`
  - `PUBLIC_BASE_URL`: `https://<your-render-service>.onrender.com`
  - `CGS_STAFF_EMAIL_DOMAINS`: `ap.gov.in` (optional domain restriction for staff invites)

## 3. Initial Production Bootstrap (Zero Default Passwords)
From Render Shell (one-time after first deploy):
```bash
SEED_ADMIN_EMAIL="statehead@ap.gov.in" python scripts/seed_production.py --name "State Head"
```
Redeem the printed 48-hour single-use `?setup_token=...` URL in the browser.

## 4. Render Cron Job for SLA & Escalations
Create a **Cron Job** sharing the same image & environment variables:
- **Schedule:** `*/15 * * * *`
- **Command:** `python scripts/run_escalations.py`
