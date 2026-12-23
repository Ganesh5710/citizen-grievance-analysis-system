# Switching from SQLite to PostgreSQL (Neon or Supabase)

Streamlit Cloud uses an ephemeral filesystem — local SQLite data in `complaints.db` resets whenever the app container restarts or redeploys. For persistent production storage, set `DATABASE_URL` in Streamlit Secrets (or environment variables) to a managed PostgreSQL database such as **Neon** or **Supabase**.

## 1. Connection Strings & Pooling

The database layer (`core/database/connection.py`) normalizes `postgres://` and `postgresql://` URLs to `postgresql+psycopg://` (psycopg v3), automatically adds `sslmode=require` for non-local hosts, recycles idle connections (`pool_recycle=300`), and disables prepared statements automatically when using Supabase's transaction pooler (port `6543` / `pooler.supabase`).

- **Neon (pooled host example):**
  `DATABASE_URL = "postgresql://USER:PASSWORD@ep-cool-host-pooler.region.aws.neon.tech/neondb?sslmode=require"`
- **Supabase (transaction pooler port 6543 example):**
  `DATABASE_URL = "postgresql://postgres.PROJECTREF:PASSWORD@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require"`

> Avoid committing database credentials to git. Place `DATABASE_URL` inside **Streamlit App Settings -> Secrets** (or Secret Manager / Render env vars).

## 2. Clean Start on PostgreSQL

1. Create an empty Postgres database on Neon or Supabase.
2. Add `DATABASE_URL` and `SEED_PASSWORD` to Streamlit Secrets and **Reboot app**.
3. On first startup, `init_db()` creates all tables idempotently and `bootstrap_app()` reconciles the 4 starter accounts (`superadmin@example.com`, `admin@example.com`, `officer@example.com`, `citizen@example.com`) and loads India Post / AP location data if needed.

## 3. Migrating Existing SQLite Data

1. Export/backup your SQLite DB first (`python scripts/backup.py`).
2. Run `init_db()` once with `DATABASE_URL` pointing at your empty Postgres database so all tables and foreign keys exist.
3. Transfer table rows in dependency order (`countries`, `states`, `districts`, `mandals`, `towns_villages`, `areas`, `pincodes`, `departments`, `sla_policies`, `users`, `jurisdiction_units`, `user_jurisdictions`, `admin_jurisdictions`, `complaints`, `complaint_updates`, `complaint_images`, `complaint_feedback`, `complaint_appeals`, `notifications`, `audit_logs`) using `pgloader` or a Python copy script, then reset PostgreSQL sequences (`SELECT setval(pg_get_serial_sequence('<table>', 'id'), COALESCE(MAX(id), 1)) FROM <table>`).
4. Verify `GET /api/health` (or `DEBUG_LOGIN`) shows `"backend": "postgres"` and `"status": "ok"`.
