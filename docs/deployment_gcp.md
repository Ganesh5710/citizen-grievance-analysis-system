# Deploying to Google Cloud Run (with Cloud SQL & Firebase Integration)

This guide deploys the Citizen Grievance Analysis System to **Google Cloud Run** backed by **Cloud SQL for PostgreSQL**, **Google Cloud Storage**, **Secret Manager**, and **Cloud Scheduler**.

## 1. Prerequisites
- Google Cloud SDK (`gcloud`) authenticated to your GCP/Firebase project (`PROJECT_ID`).
- Enabled APIs:
  ```bash
  gcloud services enable run.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com storage.googleapis.com cloudscheduler.googleapis.com artifactregistry.googleapis.com
  ```

## 2. Database (Cloud SQL PostgreSQL) & Bucket (GCS)
```bash
gcloud sql instances create cgs-postgres \
  --database-version=POSTGRES_16 \
  --tier=db-f1-micro \
  --region=asia-south1

gcloud sql databases create cgs --instance=cgs-postgres
gcloud sql users create cgs_app --instance=cgs-postgres --password="<STRONG_DB_PASSWORD>"

gsutil mb -l asia-south1 gs://${PROJECT_ID}-cgs-uploads
```

## 3. Secrets in Secret Manager
Never bake passwords, API keys, or SMTP credentials into the Docker image or Git.
```bash
printf "postgresql+psycopg://cgs_app:<STRONG_DB_PASSWORD>@/cgs?host=/cloudsql/${PROJECT_ID}:asia-south1:cgs-postgres" | gcloud secrets create DATABASE_URL --data-file=-
printf "<BREVO_SMTP_KEY>" | gcloud secrets create SMTP_PASS --data-file=-
```

## 4. Deploy Container to Cloud Run
The `Dockerfile` listens on `${PORT:-8501}` (`--server.address=0.0.0.0 --server.headless=true`) with a non-root user (`cgs`).
```bash
gcloud run deploy citizen-grievance-system \
  --source . \
  --region=asia-south1 \
  --allow-unauthenticated \
  --add-cloudsql-instances="${PROJECT_ID}:asia-south1:cgs-postgres" \
  --set-env-vars="STORAGE_BACKEND=gcs,GCS_BUCKET_NAME=${PROJECT_ID}-cgs-uploads,SMTP_MODE=smtp,SMTP_HOST=smtp-relay.brevo.com,SMTP_PORT=587,EMAIL_DAILY_LIMIT=250" \
  --set-secrets="DATABASE_URL=DATABASE_URL:latest,SMTP_PASS=SMTP_PASS:latest"
```

## 5. First-Time Production Bootstrap (No Default Passwords)
Run the one-time setup invite CLI against your Cloud SQL database using Cloud SQL Auth Proxy:
```bash
SEED_ADMIN_EMAIL="statehead@ap.gov.in" \
PUBLIC_BASE_URL="https://<your-cloud-run-url>" \
python scripts/seed_production.py --name "AP State Head"
```
Open the generated 48-hour `?setup_token=...` link to set the initial State Head password.

## 6. Scheduled SLA & Escalation Job
Run `scripts/run_escalations.py` every 15 minutes as a Cloud Run Job triggered by Cloud Scheduler to process:
- 4-hour unassigned escalations (with automatic vacancy skip)
- 4-tier SLA breach escalations & 7-day auto-close
- Duration-aware priority aging

## 7. Optional Firebase Hosting Custom Domain Rewrite
If hosting under a Firebase project domain, map `firebase.json` rewrites to the Cloud Run service ID `citizen-grievance-system` in region `asia-south1`.
