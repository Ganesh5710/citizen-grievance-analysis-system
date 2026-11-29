# Live Demonstration Script

**Objective:** Walk through the 5-tier AP governance workflow, Email OTP identity, structured address & DIGIPIN intake, SLA pause/escalations, Citizen Assistant, and analytics dashboards.

## 1. Initial Bootstrap & Public Views
1. Inspect `http://localhost:8501/?health=1` to confirm live DB backend status (`sqlite` or `postgres`), ML fallback/active status, and uploads directory health.
2. On the landing page:
   - **Public District & Area Transparency**: Aggregated statistics automatically suppress any district or area with `< 5` complaints (zero PII).
   - **Public Ticket Lookup**: Verify any Ticket ID (`CIV-...`) using the **first 3 characters of the registered email** OR **last 4 digits of the registered mobile**.
   - **Sign Up**: Email + E.164 Indian mobile normalization (`+91XXXXXXXXXX`) + 6-digit Email OTP verification.

## 2. State Head -> Super Admin -> Mandal Admin -> Employee Hierarchy
1. Log in as **State Head** (`?setup_token=...` bootstrapped via `scripts/seed_production.py`):
   - Inspect **State District Ranking**, District backlog Plotly bar charts, open vacancies, Priority Rules YAML editor, and ML model governance.
   - Invite a District **Super Admin** via a 48-hour single-use invite token.
2. Log in as District **Super Admin** (email OTP step):
   - Note global Priority Rules / ML models are view-only and complaints are isolated to their district.
   - Inspect **Mandal / Urban Body Ranking**, email quota meter, and invite a **Mandal Admin**.
3. Log in as **Mandal Admin**:
   - Configure **Village Coverage** workload tiers (`small`/`medium`/`large`) and invite field **Employees** covering specific towns/villages.

## 3. Citizen Complaint Flow & Chatbot Assistant
1. Log in as Citizen -> **Submit Complaint**:
   - Choose Department, enter AP pincode (e.g., `522503`), select District/Mandal/Town-Village/Area + optional DIGIPIN, enter duration text (e.g., *"Water pipe leaking for 3 days"*).
   - Submit -> receive Ticket ID + scannable QR code + Track URL.
2. Open **My Complaints** (`30s` live auto-refreshing status counts) and **Citizen Assistant** tab:
   - Ask *"What is the status of CIV-...?"*, *"When is my SLA due?"*, or *"How do I appeal?"*

## 4. Field Resolution, SLA Pause, Escalation & Appeal
1. Mandal Admin inspects suggested employees (same-village first, then cross-village inside mandal), assigns or pauses/resumes SLA (`Paused` timer excludes paused duration), and can bulk-assign/close with canned remarks.
2. Employee accepts task, uploads after-repair photo (EXIF/GPS stripped), and resolves (`>= 10` char remark).
3. Citizen reviews **Resolved** ticket -> confirms closure (`Closed`) and optionally files a **one-time Appeal** to the District Super Admin.
