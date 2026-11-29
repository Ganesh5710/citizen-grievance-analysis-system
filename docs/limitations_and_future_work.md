# System Limitations & Future Work

An honest technical appraisal of current scope boundaries and next engineering steps:

## 1. Database Testing Environments
- **Current Scope:** All 98 automated `unittest` cases execute locally against isolated temporary SQLite WAL databases. PostgreSQL SQL/DML/DDL translation (`INSERT OR IGNORE -> ON CONFLICT DO NOTHING`, `_DualRow`, pooled SQLAlchemy engine, `PRAGMA` interception) is covered by unit tests and a live PostgreSQL 16 smoke job in `.github/workflows/ci.yml` (`init_db()`, `get_health_status()`, `scripts/run_escalations.py`).
- **Future Work:** Add Alembic versioned migrations for zero-downtime PostgreSQL schema upgrades and run the entire unittest suite directly against PostgreSQL in CI.

## 2. Citizen Assistant Chatbot & Multilingual Translations
- **Current Scope:** `core/chatbot.py` uses a deterministic, rule-based engine grounded strictly in the logged-in citizen's own complaints and SLA/appeal policies (`ENABLE_LLM_CHATBOT` flag off by default). Similarly, when offline without cached sentence-transformers or cloud translation keys, duplicate detection falls back to TF-IDF cosine similarity and original text is preserved.
- **Future Work:** Enable optional sandboxed Vertex/Gemini summarization behind `ENABLE_LLM_CHATBOT=1` with strict citation checking and cached bilingual UI translations.

## 3. Cloud Storage (`STORAGE_BACKEND=gcs`) Offline Fallback
- **Current Scope:** Image uploads support `local`, `db` (`BYTEA`/`BLOB`), and `gcs`. When Google Cloud Storage credentials/bucket are absent locally, uploads fall back safely to database byte storage without crashing (`tests/test_phase4_workflow_gaps.py`). Live GCS object ACLs and lifecycle rules must be verified in staging before enabling `STORAGE_BACKEND=gcs`.

## 4. Synthetic Classifier Corpus vs Live Municipal Grievances
- **Current Scope:** `ml/` models are trained on `data/synthetic_complaints.csv` + `tests/gold_priority_cases.csv`. Human override feedback logged through the Review Queue enables controlled retraining by the **State Head** once production ticket volume accumulates.

## 5. Location Data Completeness
- **Current Scope:** `scripts/load_locations.py` ingests official India Post (`data.gov.in`) and LGD AP village datasets idempotently; where an optional sub-level row lacks an LGD village mapping, Area remains selectable under its parent district/mandal cleanly.
