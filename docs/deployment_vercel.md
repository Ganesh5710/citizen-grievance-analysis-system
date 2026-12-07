# Deploying to Vercel (Next.js + FastAPI + Neon Postgres)

This project runs natively on **Vercel** using:
- **Frontend:** Next.js App Router (`src/`, `package.json`)
- **Backend API:** FastAPI (`api/index.py` -> `backend/main.py`) wrapping `core/`, `ml/`, `nlp/`, `analytics/`, and `notifications/`
- **Database:** Neon Postgres via Vercel Marketplace (`DATABASE_URL` auto-injected; `core/database.py` normalizes `postgres://` / `postgresql://` to `postgresql+psycopg://`)
- **Attachments:** PostgreSQL `image_bytes` (`STORAGE_BACKEND=db`, auto-enabled when `VERCEL=1`)
- **Scheduled SLA Escalations:** Vercel Schedules (`vercel.json` -> `/api/cron/escalations` every 15 minutes)

## 1. Local Development

Run FastAPI and Next.js in two terminals:

```powershell
# Terminal 1 — FastAPI API (http://127.0.0.1:8000)
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — Next.js Frontend (http://localhost:3000, proxies /api/* to :8000)
npm run dev
```

## 2. Provision Database & Deploy on Vercel

1. Sign in and link the project:
   ```bash
   vercel login
   vercel link
   ```
2. Provision **Neon Postgres** via the Vercel Marketplace and pull env vars:
   ```bash
   vercel integration add neon --no-claim
   vercel env pull .env.local --yes
   ```
3. Configure required environment variables in Vercel Project Settings (`Production` & `Preview`):
   - `VERCEL_SUPPORT_LARGE_FUNCTIONS=1` (recommended for scikit-learn / pandas / statsmodels Python bundle)
   - `STORAGE_BACKEND=db` (defaulted automatically when `VERCEL` is set)
   - `CRON_SECRET=<random-32-char-secret>` (protects `/api/cron/escalations`)
   - `SMTP_MODE=smtp`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM_ADDRESS`, `MAIL_FROM_NAME`
   - `PUBLIC_BASE_URL=https://<your-vercel-domain>.vercel.app`
   - `DEFAULT_STATE=Andhra Pradesh`
4. Initialize Neon schema & bootstrap the first State Head account (zero default passwords):
   ```bash
   python -c "import core.database as d; d.init_db()"
   SEED_ADMIN_EMAIL="statehead@ap.gov.in" python scripts/seed_production.py --name "State Head"
   ```
5. Deploy:
   ```bash
   vercel --prod
   ```
