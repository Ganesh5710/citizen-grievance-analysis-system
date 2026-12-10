"""SQLite/PostgreSQL schema DDL and default seed constants."""

_CGS_SCHEMA_REV = "2026-11-29-p8"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS departments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT UNIQUE NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS wards (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT UNIQUE NOT NULL,
    lat     REAL NOT NULL,
    lon     REAL NOT NULL,
    polygon TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS countries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT UNIQUE NOT NULL,
    code      TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS states (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    country_id INTEGER REFERENCES countries(id),
    name       TEXT UNIQUE NOT NULL,
    code       TEXT DEFAULT '',
    is_active  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS districts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    state_id         INTEGER NOT NULL REFERENCES states(id),
    name             TEXT NOT NULL,
    latitude         REAL,
    longitude        REAL,
    is_active        INTEGER NOT NULL DEFAULT 1,
    allow_self_claim INTEGER NOT NULL DEFAULT 0,
    UNIQUE(state_id, name)
);

CREATE TABLE IF NOT EXISTS mandals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    district_id INTEGER NOT NULL REFERENCES districts(id),
    name        TEXT NOT NULL,
    is_active   INTEGER NOT NULL DEFAULT 1,
    UNIQUE(district_id, name)
);

CREATE TABLE IF NOT EXISTS towns_villages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    district_id INTEGER NOT NULL REFERENCES districts(id),
    mandal_id   INTEGER REFERENCES mandals(id),
    name        TEXT NOT NULL,
    lgd_code    TEXT DEFAULT '',
    pincode     TEXT DEFAULT '',
    category    TEXT DEFAULT '',
    is_active   INTEGER NOT NULL DEFAULT 1,
    UNIQUE(district_id, mandal_id, name)
);

CREATE TABLE IF NOT EXISTS areas (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    district_id     INTEGER NOT NULL REFERENCES districts(id),
    mandal_id       INTEGER REFERENCES mandals(id),
    town_village_id INTEGER REFERENCES towns_villages(id),
    name            TEXT NOT NULL,
    latitude        REAL,
    longitude       REAL,
    is_active       INTEGER NOT NULL DEFAULT 1,
    UNIQUE(district_id, name)
);

CREATE TABLE IF NOT EXISTS pincodes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pincode     TEXT NOT NULL CHECK(length(pincode) = 6),
    area_id     INTEGER NOT NULL REFERENCES areas(id),
    district_id INTEGER NOT NULL REFERENCES districts(id),
    state_id    INTEGER NOT NULL REFERENCES states(id),
    UNIQUE(pincode, area_id)
);

CREATE INDEX IF NOT EXISTS idx_pincodes_code ON pincodes(pincode);

CREATE TABLE IF NOT EXISTS users (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    username              TEXT UNIQUE NOT NULL,
    full_name             TEXT NOT NULL,
    password_hash         TEXT NOT NULL,
    salt                  TEXT NOT NULL,
    role                  TEXT NOT NULL CHECK(role IN ('user','employee','admin','super_admin','state_head')),
    department_id         INTEGER REFERENCES departments(id),
    district_id           INTEGER REFERENCES districts(id),
    mandal_id             INTEGER REFERENCES mandals(id),
    is_active             INTEGER NOT NULL DEFAULT 1,
    must_change_password  INTEGER NOT NULL DEFAULT 0,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until          TEXT,
    preferred_language    TEXT NOT NULL DEFAULT 'en',
    phone                 TEXT DEFAULT '',
    email                 TEXT DEFAULT '',
    email_verified        INTEGER NOT NULL DEFAULT 0,
    email_notifications   INTEGER NOT NULL DEFAULT 1,
    in_app_notifications  INTEGER NOT NULL DEFAULT 1,
    confirmed_spam_count  INTEGER NOT NULL DEFAULT 0,
    spam_blocked_until    TEXT,
    anonymized_at         TEXT,
    employee_id           TEXT DEFAULT '',
    needs_jurisdiction    INTEGER NOT NULL DEFAULT 0,
    mobile_verified       INTEGER NOT NULL DEFAULT 0,
    last_otp_at           TEXT,
    created_at            TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS admin_jurisdictions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    district_id   INTEGER NOT NULL REFERENCES districts(id),
    department_id INTEGER REFERENCES departments(id),
    created_at    TEXT DEFAULT (datetime('now')),
    UNIQUE(user_id, district_id, department_id)
);

CREATE TABLE IF NOT EXISTS login_attempts (
    username        TEXT PRIMARY KEY,
    failed_count    INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,
    last_attempt_at TEXT
);

CREATE TABLE IF NOT EXISTS sla_policies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    department_id INTEGER NOT NULL REFERENCES departments(id),
    priority      TEXT NOT NULL CHECK(priority IN ('High','Medium','Low')),
    target_hours  INTEGER NOT NULL CHECK(target_hours > 0),
    updated_at    TEXT DEFAULT (datetime('now')),
    UNIQUE(department_id, priority)
);

CREATE TABLE IF NOT EXISTS incident_groups (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    title                TEXT NOT NULL DEFAULT '',
    department_id        INTEGER NOT NULL REFERENCES departments(id),
    district_id          INTEGER REFERENCES districts(id),
    primary_complaint_id INTEGER,
    member_count         INTEGER NOT NULL DEFAULT 1,
    support_count        INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'Open',
    created_at           TEXT DEFAULT (datetime('now')),
    updated_at           TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS complaints (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id      TEXT UNIQUE NOT NULL,
    user_id          INTEGER NOT NULL REFERENCES users(id),
    text             TEXT NOT NULL,
    location         TEXT NOT NULL DEFAULT '',
    department_id    INTEGER NOT NULL REFERENCES departments(id),
    ward_id          INTEGER REFERENCES wards(id),
    country_id       INTEGER REFERENCES countries(id),
    state_id         INTEGER REFERENCES states(id),
    district_id      INTEGER REFERENCES districts(id),
    mandal_id        INTEGER REFERENCES mandals(id),
    town_village_id  INTEGER REFERENCES towns_villages(id),
    area_id          INTEGER REFERENCES areas(id),
    pincode          TEXT DEFAULT '',
    house_no         TEXT DEFAULT '',
    street           TEXT DEFAULT '',
    landmark         TEXT DEFAULT '',
    digipin          TEXT DEFAULT '',
    digipin_lat      REAL,
    digipin_lon      REAL,
    digipin_flagged  INTEGER NOT NULL DEFAULT 0,
    formatted_address TEXT DEFAULT '',
    latitude         REAL,
    longitude        REAL,
    priority         TEXT NOT NULL CHECK(priority IN ('High','Medium','Low')),
    status           TEXT NOT NULL DEFAULT 'Pending'
                         CHECK(status IN ('Submitted','Awaiting Assignment','Pending','Assigned','In Progress','Paused','Resolved','Reopened','Closed','Withdrawn')),
    assigned_to      INTEGER REFERENCES users(id),
    assigned_by      INTEGER REFERENCES users(id),
    assigned_at      TEXT,
    accepted_at      TEXT,
    assignment_instructions TEXT DEFAULT '',
    due_at           TEXT,
    escalation_level INTEGER NOT NULL DEFAULT 0 CHECK(escalation_level IN (0, 1, 2, 3)),
    unassigned_escalated INTEGER NOT NULL DEFAULT 0,
    unassigned_escalated_at TEXT,
    resolved_at             TEXT,
    reopen_count            INTEGER NOT NULL DEFAULT 0,
    is_deleted              INTEGER NOT NULL DEFAULT 0,
    is_spam                 INTEGER NOT NULL DEFAULT 0,
    is_demo_spike           INTEGER NOT NULL DEFAULT 0,
    ml_suggested_department TEXT,
    ml_confidence           REAL,
    ml_top_terms            TEXT DEFAULT '[]',
    duration_hours          REAL,
    duration_matched_text   TEXT DEFAULT '',
    duration_confidence     REAL,
    is_recurring            INTEGER NOT NULL DEFAULT 0,
    priority_reason         TEXT DEFAULT '',
    incident_group_id       INTEGER REFERENCES incident_groups(id),
    withdrawal_requested    INTEGER NOT NULL DEFAULT 0,
    withdrawal_request_reason TEXT DEFAULT '',
    withdrawal_requested_at TEXT,
    sla_paused_at           TEXT,
    total_paused_seconds    INTEGER NOT NULL DEFAULT 0,
    created_at              TEXT DEFAULT (datetime('now')),
    updated_at              TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS complaint_supports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL REFERENCES complaints(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    created_at   TEXT DEFAULT (datetime('now')),
    UNIQUE(complaint_id, user_id)
);

CREATE TABLE IF NOT EXISTS complaint_updates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL REFERENCES complaints(id),
    employee_id  INTEGER REFERENCES users(id),
    actor_label  TEXT NOT NULL DEFAULT '',
    field_name   TEXT NOT NULL DEFAULT 'status',
    old_status   TEXT DEFAULT '',
    new_status   TEXT DEFAULT '',
    old_value    TEXT DEFAULT '',
    new_value    TEXT DEFAULT '',
    source       TEXT NOT NULL DEFAULT 'staff_update',
    remark       TEXT DEFAULT '',
    created_at   TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS complaint_images (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id      INTEGER NOT NULL REFERENCES complaints(id) ON DELETE CASCADE,
    uploaded_by       INTEGER NOT NULL REFERENCES users(id),
    stored_filename   TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    mime_type         TEXT NOT NULL,
    file_size         INTEGER NOT NULL,
    photo_stage       TEXT NOT NULL DEFAULT 'initial',
    storage_backend   TEXT NOT NULL DEFAULT 'local',
    storage_key       TEXT DEFAULT '',
    image_bytes       BLOB,
    created_at        TEXT DEFAULT (datetime('now')),
    is_removed        INTEGER NOT NULL DEFAULT 0,
    removed_by        INTEGER REFERENCES users(id),
    removed_at        TEXT
);

CREATE TABLE IF NOT EXISTS complaint_feedback (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id     INTEGER NOT NULL REFERENCES complaints(id),
    user_id          INTEGER NOT NULL REFERENCES users(id),
    resolution_cycle INTEGER NOT NULL DEFAULT 0,
    rating           INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
    comment          TEXT NOT NULL DEFAULT '',
    accepted         INTEGER NOT NULL CHECK(accepted IN (0, 1)),
    created_at       TEXT DEFAULT (datetime('now')),
    UNIQUE(complaint_id, resolution_cycle)
);

CREATE TABLE IF NOT EXISTS review_queue (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id            INTEGER NOT NULL REFERENCES complaints(id),
    reason                  TEXT NOT NULL,
    ml_suggested_department TEXT,
    ml_confidence           REAL,
    citizen_department      TEXT DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Resolved')),
    resolution_action       TEXT DEFAULT '',
    resolved_department     TEXT DEFAULT '',
    resolved_by             INTEGER REFERENCES users(id),
    resolution_note         TEXT DEFAULT '',
    created_at              TEXT DEFAULT (datetime('now')),
    resolved_at             TEXT
);

CREATE TABLE IF NOT EXISTS ml_models (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    version            TEXT UNIQUE NOT NULL,
    artifact_path      TEXT NOT NULL,
    metadata_path      TEXT NOT NULL,
    dept_model_name    TEXT DEFAULT '',
    dept_test_f1       REAL,
    priority_model_name TEXT DEFAULT '',
    priority_test_f1   REAL,
    training_rows      INTEGER DEFAULT 0,
    is_active          INTEGER NOT NULL DEFAULT 0,
    created_by         INTEGER REFERENCES users(id),
    created_at         TEXT DEFAULT (datetime('now')),
    activated_at       TEXT
);

CREATE TABLE IF NOT EXISTS priority_rule_audit (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id        INTEGER REFERENCES users(id),
    actor_username  TEXT NOT NULL DEFAULT '',
    old_config_json TEXT NOT NULL DEFAULT '{}',
    new_config_json TEXT NOT NULL DEFAULT '{}',
    note            TEXT DEFAULT '',
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS priority_feedback_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id       INTEGER NOT NULL REFERENCES complaints(id),
    incident_id        TEXT NOT NULL DEFAULT '',
    text               TEXT NOT NULL,
    duration_hours     REAL,
    matched_text       TEXT DEFAULT '',
    corrected_priority TEXT NOT NULL CHECK(corrected_priority IN ('High','Medium','Low')),
    corrected_by       INTEGER REFERENCES users(id),
    created_at         TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS duration_extraction_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER REFERENCES complaints(id),
    incident_id  TEXT DEFAULT '',
    text         TEXT NOT NULL,
    found_hours  REAL,
    matched_text TEXT DEFAULT '',
    confidence   REAL,
    status       TEXT NOT NULL DEFAULT 'Failed',
    reason       TEXT DEFAULT '',
    created_at   TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS notifications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER REFERENCES users(id),
    target_role  TEXT DEFAULT '',
    complaint_id INTEGER REFERENCES complaints(id),
    incident_id  TEXT DEFAULT '',
    type         TEXT NOT NULL DEFAULT 'general',
    title        TEXT NOT NULL,
    body         TEXT NOT NULL DEFAULT '',
    message      TEXT NOT NULL DEFAULT '',
    is_read      INTEGER NOT NULL DEFAULT 0,
    channel      TEXT NOT NULL DEFAULT 'in_app',
    status       TEXT NOT NULL DEFAULT 'sent',
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT DEFAULT '',
    created_at   TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS location_load_logs (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path          TEXT NOT NULL,
    source_dataset       TEXT DEFAULT '',
    source_download_date TEXT DEFAULT '',
    default_state        TEXT NOT NULL,
    total_rows           INTEGER NOT NULL DEFAULT 0,
    loaded_mandals       INTEGER NOT NULL DEFAULT 0,
    loaded_towns_villages INTEGER NOT NULL DEFAULT 0,
    loaded_areas         INTEGER NOT NULL DEFAULT 0,
    loaded_pincodes      INTEGER NOT NULL DEFAULT 0,
    skipped_rows         INTEGER NOT NULL DEFAULT 0,
    skipped_reasons_json TEXT DEFAULT '{}',
    mandal_level_present INTEGER NOT NULL DEFAULT 0,
    notes                TEXT DEFAULT '',
    loaded_at            TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS moderation_audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id        INTEGER REFERENCES users(id),
    actor_username  TEXT NOT NULL DEFAULT '',
    target_user_id  INTEGER REFERENCES users(id),
    target_username TEXT NOT NULL DEFAULT '',
    complaint_id    INTEGER REFERENCES complaints(id),
    action          TEXT NOT NULL,
    reason          TEXT DEFAULT '',
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS complaint_notes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id    INTEGER NOT NULL REFERENCES complaints(id) ON DELETE CASCADE,
    author_id       INTEGER NOT NULL REFERENCES users(id),
    author_username TEXT NOT NULL DEFAULT '',
    author_role     TEXT NOT NULL DEFAULT '',
    note            TEXT NOT NULL,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS password_reset_codes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email      TEXT NOT NULL,
    code_hash  TEXT NOT NULL,
    code_salt  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at    TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS password_reset_rate_limits (
    identifier    TEXT PRIMARY KEY,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    window_start  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public_status_rate_limits (
    client_key    TEXT PRIMARY KEY,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    window_start  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invite_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email      TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    token_salt TEXT NOT NULL,
    purpose    TEXT NOT NULL DEFAULT 'staff_invite',
    expires_at TEXT NOT NULL,
    used_at    TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS jurisdiction_units (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_type       TEXT NOT NULL CHECK(unit_type IN ('state','district','mandal','urban_body','town_village')),
    name            TEXT NOT NULL,
    parent_id       INTEGER REFERENCES jurisdiction_units(id),
    state_id        INTEGER REFERENCES states(id),
    district_id     INTEGER REFERENCES districts(id),
    mandal_id       INTEGER REFERENCES mandals(id),
    town_village_id INTEGER REFERENCES towns_villages(id),
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_jurisdictions (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL REFERENCES users(id),
    jurisdiction_unit_id INTEGER NOT NULL REFERENCES jurisdiction_units(id),
    is_primary           INTEGER NOT NULL DEFAULT 1,
    assigned_by          INTEGER REFERENCES users(id),
    created_at           TEXT DEFAULT (datetime('now')),
    UNIQUE(user_id, jurisdiction_unit_id)
);

CREATE TABLE IF NOT EXISTS village_coverage (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    town_village_id  INTEGER NOT NULL UNIQUE REFERENCES towns_villages(id),
    mandal_id        INTEGER NOT NULL REFERENCES mandals(id),
    district_id      INTEGER NOT NULL REFERENCES districts(id),
    size_category    TEXT NOT NULL DEFAULT 'small' CHECK(size_category IN ('small','medium','large')),
    target_employees INTEGER NOT NULL DEFAULT 1 CHECK(target_employees >= 1 AND target_employees <= 50),
    updated_by       INTEGER REFERENCES users(id),
    updated_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id    INTEGER,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id   TEXT DEFAULT '',
    old_value   TEXT DEFAULT '',
    new_value   TEXT DEFAULT '',
    reason      TEXT DEFAULT '',
    created_at  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS email_otps (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER REFERENCES users(id),
    email        TEXT NOT NULL,
    purpose      TEXT NOT NULL CHECK(purpose IN ('signup','login_staff','password_reset','email_change')),
    otp_hash     TEXT NOT NULL,
    otp_salt     TEXT NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    expires_at   TEXT NOT NULL,
    used_at      TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    token_hash   TEXT NOT NULL,
    token_salt   TEXT NOT NULL,
    device_id    TEXT DEFAULT '',
    ip_address   TEXT DEFAULT '',
    expires_at   TEXT NOT NULL,
    revoked_at   TEXT,
    last_seen_at TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS email_send_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient    TEXT NOT NULL,
    purpose      TEXT NOT NULL DEFAULT 'general',
    is_essential INTEGER NOT NULL DEFAULT 0,
    ip_address   TEXT DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'sent',
    sent_date    TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS complaint_appeals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id  INTEGER NOT NULL UNIQUE REFERENCES complaints(id),
    user_id       INTEGER NOT NULL REFERENCES users(id),
    reason        TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Upheld_Reopened','Rejected')),
    decision_note TEXT DEFAULT '',
    reviewed_by   INTEGER REFERENCES users(id),
    reviewed_at   TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_DEFAULT_DEPARTMENTS = [
    ("Water",           "Water supply, pipelines, leakage, and tap connections"),
    ("Roads",           "Road damage, potholes, pavements, and resurfacing"),
    ("Electricity",     "Power outages, transformers, streetlights, and exposed wires"),
    ("Sanitation",      "Garbage collection, drainage overflow, sewage, and waste"),
    ("Traffic",         "Traffic signals, road junctions, signage, and congestion"),
    ("General / Other", "Civic grievances not covered by specialized departments"),
]

_HYDERABAD_WARDS = [
    ("Banjara Hills", 17.4156, 78.4347),
    ("Jubilee Hills", 17.4326, 78.4071),
    ("Madhapur",      17.4486, 78.3908),
    ("Gachibowli",    17.4401, 78.3489),
    ("Kondapur",      17.4622, 78.3568),
    ("Kukatpally",    17.4948, 78.3996),
    ("Miyapur",       17.4968, 78.3614),
    ("Secunderabad",  17.4399, 78.4983),
    ("Begumpet",      17.4447, 78.4664),
    ("Ameerpet",      17.4375, 78.4483),
    ("Abids",         17.3914, 78.4765),
    ("Charminar",     17.3616, 78.4747),
    ("Dilsukhnagar",  17.3688, 78.5247),
    ("LB Nagar",      17.3457, 78.5522),
    ("Uppal",         17.4058, 78.5591),
]

DEFAULT_SLA_HOURS: dict[str, int] = {
    "High":   8,
    "Medium": 48,
    "Low":    120,
}

_DEMO_ACCOUNT_SPECS = [
    ("statehead",  "State Head",   "state_head",  None,    "CGS_SEED_STATEHEAD_PASSWORD"),
    ("superadmin", "Super Admin",  "super_admin", None,    "CGS_SEED_SUPERADMIN_PASSWORD"),
    ("admin",      "Admin User",   "admin",       None,    "CGS_SEED_ADMIN_PASSWORD"),
    ("employee",   "Employee One", "employee",    "Water", "CGS_SEED_EMPLOYEE_PASSWORD"),
]

