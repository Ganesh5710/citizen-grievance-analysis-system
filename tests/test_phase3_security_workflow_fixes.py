"""Phase 3 correctness, security, RBAC, lifecycle, SLA, privacy, and quota verification tests."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image

import analytics.anomaly as anom_mod
import core.auth as auth_mod
import core.chatbot as bot_mod
import core.clusters as cl_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.images as img_mod
import core.locations as loc_mod
import core.ml_service as ml_svc
import core.moderation as mod_mod
import core.oversight as ov_mod
import core.performance as perf_mod
import core.privacy as priv_mod
import core.sla as sla_mod
import core.analytics_geo as geo_mod
import notifications.service as notif_mod


def _png_tuple(name: str = "evidence.png") -> tuple[str, bytes]:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color=(30, 140, 80)).save(buf, format="PNG")
    return (name, buf.getvalue())


class Phase3SecurityWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "STORAGE_BACKEND",
                "EMAIL_DAILY_LIMIT",
                "SMTP_MODE",
                "CGS_SUBMISSION_COOLDOWN_SECONDS",
            )
        }
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp.name, "p3_sec.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp.name, "uploads")
        os.environ["STORAGE_BACKEND"] = "local"
        os.environ["EMAIL_DAILY_LIMIT"] = "100"
        os.environ["SMTP_MODE"] = "console"
        os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
        db_mod.init_db()

        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            conn.execute(
                "INSERT OR IGNORE INTO states (id, country_id, name, code, is_active) VALUES (1, 1, 'Andhra Pradesh', 'AP', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO districts (id, state_id, name, latitude, longitude, is_active) "
                "VALUES (1, 1, 'Guntur', 16.3067, 80.4365, 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO districts (id, state_id, name, latitude, longitude, is_active) "
                "VALUES (10, 1, 'Kurnool', 15.8281, 78.0373, 1)"
            )
            conn.execute("INSERT OR IGNORE INTO mandals (id, district_id, name, is_active) VALUES (1, 1, 'Guntur East', 1)")
            conn.execute("INSERT OR IGNORE INTO mandals (id, district_id, name, is_active) VALUES (2, 1, 'Tenali', 1)")
            conn.execute("INSERT OR IGNORE INTO mandals (id, district_id, name, is_active) VALUES (10, 10, 'Kurnool Urban', 1)")
            conn.execute(
                "INSERT OR IGNORE INTO towns_villages (id, district_id, mandal_id, name, pincode, is_active) "
                "VALUES (1, 1, 1, 'Guntur Town', '522002', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO towns_villages (id, district_id, mandal_id, name, pincode, is_active) "
                "VALUES (2, 1, 2, 'Tenali Town', '522201', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO towns_villages (id, district_id, mandal_id, name, pincode, is_active) "
                "VALUES (99, 1, NULL, 'Orphan Hamlet', '522002', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO areas (id, district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (1, 1, 1, 1, 'Arundelpet', 16.3067, 80.4365, 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO areas (id, district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (2, 1, 2, 2, 'Tenali Market', 16.2428, 80.6400, 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO areas (id, district_id, mandal_id, town_village_id, name, latitude, longitude, is_active) "
                "VALUES (10, 10, 10, NULL, 'Kondareddy Fort', 15.8330, 78.0480, 1)"
            )
            conn.execute("INSERT OR IGNORE INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522002', 1, 1, 1)")
            conn.execute("INSERT OR IGNORE INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('522201', 2, 1, 1)")
            conn.execute("INSERT OR IGNORE INTO pincodes (pincode, area_id, district_id, state_id) VALUES ('518001', 10, 10, 1)")

        self.depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        inv_sh = auth_mod.create_setup_invite("sh@ap.gov.in", "State Head", role="state_head")
        self.sh = auth_mod.redeem_invite_token(inv_sh["token"], "StateHead@2026", username="sh_p3")
        self.sa1 = auth_mod.create_user_account(
            self.sh, "sa_d1", "SA Guntur", "SaPass@2026", "super_admin", district_id=1, email="sa1@ap.gov.in"
        )
        self.sa10 = auth_mod.create_user_account(
            self.sh, "sa_d10", "SA Kurnool", "SaPass@2026", "super_admin", district_id=10, email="sa10@ap.gov.in"
        )
        self.adm_m1 = auth_mod.create_user_account(
            self.sa1, "adm_m1", "Admin M1", "AdmPass@2026", "admin", district_id=1, mandal_id=1, email="adm1@ap.gov.in"
        )
        self.adm_m2 = auth_mod.create_user_account(
            self.sa1, "adm_m2", "Admin M2", "AdmPass@2026", "admin", district_id=1, mandal_id=2, email="adm2@ap.gov.in"
        )
        self.adm_d10 = auth_mod.create_user_account(
            self.sa10, "adm_d10", "Admin D10", "AdmPass@2026", "admin", district_id=10, mandal_id=10, email="admd10@ap.gov.in"
        )
        self.emp_m1 = auth_mod.create_user_account(
            self.adm_m1, "emp_m1", "Emp M1", "EmpPass@2026", "employee",
            department_id=self.depts["Water"], district_id=1, mandal_id=1, town_village_ids=[1], email="emp1@ap.gov.in",
        )
        self.emp_m2 = auth_mod.create_user_account(
            self.adm_m2, "emp_m2", "Emp M2", "EmpPass@2026", "employee",
            department_id=self.depts["Water"], district_id=1, mandal_id=2, town_village_ids=[2], email="emp2@ap.gov.in",
        )
        self.cit = auth_mod.register(
            "cit_p3", "Citizen P3", "CitPass@2026", phone="9876543210", email="cit.p3@example.com"
        )

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _get_by_inc(self, actor, inc_id: str) -> dict:
        return next(c for c in comp_mod.get_complaints(actor) if c["incident_id"] == inc_id)

    def test_01_auth_self_verify_blocked_case_username_session_keep_and_empty_staff_email(self) -> None:
        u = auth_mod.update_own_preferences(self.cit, email="new.unverified@example.com")
        self.assertFalse(u["email_verified"])
        self.assertIsInstance(u.get("jurisdiction_units"), list)
        with self.assertRaises(PermissionError):
            auth_mod.verify_user_email(u, verified=True)

        # Case-insensitive username collision
        with self.assertRaises(ValueError):
            auth_mod.register("CIT_P3", "Dup User", "CitPass@2026", email="dup@example.com")
        with self.assertRaises(ValueError):
            auth_mod.create_user_account(
                self.adm_m1, "EMP_M1", "Dup Emp", "EmpPass@2026", "employee",
                department_id=self.depts["Water"], district_id=1, mandal_id=1,
            )

        # change_own_password preserves current session and revokes other sessions
        tok_keep = auth_mod.create_persistent_session(self.cit["id"], device_id="dev-keep")
        tok_other = auth_mod.create_persistent_session(self.cit["id"], device_id="dev-other")
        auth_mod.change_own_password(self.cit, "CitPass@2026", "CitNewPass@2026", current_session_token=tok_keep)
        self.assertIsNotNone(auth_mod.restore_session_from_token(tok_keep))
        self.assertIsNone(auth_mod.restore_session_from_token(tok_other))

        # Staff logs in directly with username + password without OTP verification
        emp_no_email = auth_mod.create_user_account(
            self.adm_m1, "emp_noemail", "Emp NoEmail", "EmpPass@2026", "employee",
            department_id=self.depts["Water"], district_id=1, mandal_id=1, email="",
        )
        self.assertEqual(emp_no_email["email"], "")
        from backend.main import app as fastapi_app

        client = TestClient(fastapi_app)
        resp = client.post("/api/auth/login", json={"username": "emp_noemail", "password": "EmpPass@2026"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertFalse(resp.json()["requires_otp"])
        self.assertEqual(resp.json()["user"]["username"], "emp_noemail")

    def test_02_cross_mandal_admin_blocked_across_all_actions_and_super_admin_district_isolated(self) -> None:
        # Complaint in Mandal 1 (Guntur East) + another in Mandal 1 + complaint in District 10
        inc1 = comp_mod.submit_complaint(
            self.cit, self.depts["Water"], "Broken water main line for 4 days near shop.",
            "Shop St", files=[_png_tuple()], pincode="522002", district_id=1, mandal_id=1, town_village_id=1, area_id=1,
        )
        inc1_b = comp_mod.submit_complaint(
            self.cit, self.depts["Water"], "Unrelated text triggers review",
            "Shop St", pincode="522002", district_id=1, mandal_id=1, town_village_id=1, area_id=1,
        )
        inc10 = comp_mod.submit_complaint(
            self.cit, self.depts["Water"], "Water leak in Kurnool for 3 days.",
            "Fort Rd", pincode="518001", district_id=10, mandal_id=10, area_id=10,
        )
        c1 = self._get_by_inc(self.sh, inc1)
        c1b = self._get_by_inc(self.sh, inc1_b)
        c10 = self._get_by_inc(self.sh, inc10)
        imgs = img_mod.get_images(self.adm_m1, c1["id"])
        self.assertEqual(len(imgs), 1)

        # Mandal 2 Admin must be denied on Mandal 1 complaint across ALL admin actions
        with self.assertRaises(PermissionError):
            comp_mod.get_suggested_employee(self.adm_m2, c1["id"])
        with self.assertRaises(PermissionError):
            comp_mod.transfer_complaint(self.adm_m2, c1["id"], self.depts["Roads"], "Cross mandal transfer attempt")
        with self.assertRaises(PermissionError):
            comp_mod.update_complaint_location(
                self.adm_m2, c1["id"], reason="Cross mandal edit", pincode="522201", district_id=1, mandal_id=2, area_id=2
            )
        with self.assertRaises(PermissionError):
            img_mod.remove_image(self.adm_m2, imgs[0]["id"], reason="Cross mandal removal")
        with self.assertRaises(PermissionError):
            img_mod.add_after_images(self.adm_m2, c1["id"], [_png_tuple("after.png")])
        with self.assertRaises(PermissionError):
            sla_mod.acknowledge_escalation(self.adm_m2, c1["id"], "Cross mandal ack")
        with self.assertRaises(PermissionError):
            cl_mod.merge_complaints(self.adm_m2, c1["id"], c1b["id"], reason="Cross mandal merge")

        # Post-assignment withdrawal request in M1 cannot be reviewed by M2 admin
        comp_mod.assign_task(self.adm_m1, c1["id"], self.emp_m1["id"])
        comp_mod.withdraw_complaint(self.cit, c1["id"], "Mistakenly submitted ticket")
        with self.assertRaises(PermissionError):
            comp_mod.review_withdrawal_request(self.adm_m2, c1["id"], approve=True, reason="Cross mandal review")

        # Review item for M1 cannot be resolved by M2 admin
        rqs = ml_svc.get_review_queue(self.adm_m1)
        m1_rq = next((r for r in rqs if r["complaint_id"] == c1["id"] or r["complaint_id"] == c1b["id"]), None)
        if m1_rq is not None:
            with self.assertRaises(PermissionError):
                ml_svc.resolve_review_item(self.adm_m2, m1_rq["id"], "Keep Citizen", note="Cross mandal")

        # District 1 Super Admin sees dist=1 NOT dist=10 in rankings, performance, moderation logs, alerts, audit_logs
        rank_sa1 = ov_mod.get_district_ranking_metrics(self.sa1)
        self.assertEqual([r["district_id"] for r in rank_sa1], [1])
        perf_sa1 = perf_mod.get_performance_metrics(self.sa1)
        emp_names_sa1 = {e["username"] for e in perf_sa1["by_employee"]}
        self.assertIn("emp_m1", emp_names_sa1)
        # Moderation audit scoping: confirm spam by sa10 on c10 -> hidden from sa1
        with closing(db_mod.get_connection()) as conn, conn:
            mod_mod.resolve_spam_in_conn(conn, self.adm_d10, c10["id"], confirm_spam=True, reason="D10 spam check")
        self.assertFalse(any(item.get("complaint_id") == c10["id"] for item in mod_mod.get_moderation_audit_logs(self.sa1)))

        # get_audit_logs for dist=1 super_admin must NOT match dist=10
        logs_sa1 = auth_mod.get_audit_logs(self.sa1)
        self.assertFalse(any("dist=10" in str(r.get("new_value") or "") for r in logs_sa1))

        # Super Admin 1 cannot see Kurnool spike alerts or mark D10 notifications read
        now_dt = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute(
                """
                INSERT INTO notifications (user_id, target_role, complaint_id, incident_id, type, title, body, message, is_read, channel, status, created_at)
                VALUES (NULL, 'super_admin', ?, ?, 'anomaly_alert', 'Spike Alert: Water (Kurnool)', 'Spike msg', 'Spike msg', 0, 'in_app', 'sent', ?)
                """,
                (c10["id"], "ANOM-KURNOO-1", now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")),
            )
            nid_d10 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.assertEqual(anom_mod.get_anomaly_alerts(self.sa1), [])
        self.assertFalse(any(n["id"] == nid_d10 for n in notif_mod.get_user_inbox(self.sa1)))
        with self.assertRaises(PermissionError):
            ov_mod.mark_notification_read(self.sa1, nid_d10)

    def test_03_lifecycle_terminal_guards_pause_resume_appeal_and_autoclose_notify(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        inc = comp_mod.submit_complaint(
            self.cit, self.depts["Water"], "Major leak outside colony for 3 days.",
            "Colony Gate", pincode="522002", district_id=1, mandal_id=1, town_village_id=1, area_id=1,
        )
        c = self._get_by_inc(self.adm_m1, inc)
        # Pause before accept while Assigned -> resume must restore 'Assigned' (not 'In Progress')
        comp_mod.assign_task(self.adm_m1, c["id"], self.emp_m1["id"])
        comp_mod.pause_complaint_sla(self.adm_m1, c["id"], "Waiting for pipeline valve material", now=t0)
        with self.assertRaises(ValueError):
            comp_mod.accept_task(self.emp_m1, c["id"])
        resumed = comp_mod.resume_complaint_sla(self.adm_m1, c["id"], "Valve delivered", now=t0 + timedelta(hours=5))
        self.assertEqual(resumed["status"], "Assigned")
        self.assertGreater(resumed["total_paused_seconds"], 0)

        # Updating priority preserves total_paused_seconds in recomputed due_at
        prior_paused = resumed["total_paused_seconds"]
        comp_mod.update_complaint(self.adm_m1, c["id"], priority="High", override_reason="Escalate urgency")
        after_prio = comp_mod.get_complaint_detail(self.adm_m1, c["id"])
        self.assertEqual(after_prio["total_paused_seconds"], prior_paused)

        # Accept, resolve, wait 8 days -> auto-close notifies citizen; then appeal -> Upheld_Reopened resets escalation & resolved_at
        comp_mod.accept_task(self.emp_m1, c["id"])
        comp_mod.update_task_status(
            self.emp_m1, c["id"], new_status="Resolved", remark="Replaced damaged valve completely."
        )
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute(
                "UPDATE complaints SET resolved_at = ?, escalation_level = 2 WHERE id = ?",
                ((t0 - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"), c["id"]),
            )
        esc_res = sla_mod.run_escalation_check(now=t0 + timedelta(days=1))
        self.assertEqual(esc_res["auto_closed"], 1)
        inbox = notif_mod.get_user_inbox(self.cit)
        self.assertTrue(any(n["complaint_id"] == c["id"] and "Closed" in (n["title"] + n["body"]) for n in inbox))

        # Terminal status rejects assign / transfer / update_location / claim
        with self.assertRaises(ValueError):
            comp_mod.assign_task(self.adm_m1, c["id"], self.emp_m1["id"])
        with self.assertRaises(ValueError):
            comp_mod.transfer_complaint(self.adm_m1, c["id"], self.depts["Roads"], "Cannot transfer closed")
        with self.assertRaises(ValueError):
            comp_mod.update_complaint_location(
                self.adm_m1, c["id"], reason="Cannot re-route closed", pincode="522201", district_id=1, mandal_id=2, area_id=2
            )

        ap = comp_mod.submit_complaint_appeal(self.cit, c["id"], "Water leak started again next morning.")
        comp_mod.decide_complaint_appeal(self.sa1, ap["id"], "Upheld_Reopened", "Reopening for thorough repair.")
        reopened = comp_mod.get_complaint_detail(self.adm_m1, c["id"])
        self.assertEqual(reopened["status"], "Reopened")
        self.assertEqual(reopened["escalation_level"], 0)
        self.assertIsNone(reopened["resolved_at"])

    def test_04_privacy_scrubbing_transparency_quota_refund_and_smaller_fixes(self) -> None:
        # 1. Quota not consumed on failed email delivery
        cit2 = auth_mod.register("cit_priv_p3", "=CMD|calc", "PrivPass@2026", phone="9876543211", email="priv@example.com")
        cit2 = auth_mod.verify_user_email(self.sh, verified=True, target_user_id=cit2["id"])
        notif_mod.queue_notification(
            cit2["id"], "complaint_created", "Created", "Created ticket", incident_id="CIV-FAILSMTP", status_label="Open", deliver_now=False
        )
        notif_mod.deliver_pending_emails(smtp_sender=lambda *_a: (_ for _ in ()).throw(RuntimeError("SMTP down")))
        self.assertEqual(notif_mod.get_email_quota_status()["sent_today"], 0)

        # 2. Submit complaint with photo + feedback + appeal -> DPDP export CSV escapes formulas -> anonymize scrubs ALL PII
        inc = comp_mod.submit_complaint(
            cit2, self.depts["Water"], "=2+2 Secret street address phone 9876543211", "My Street",
            files=[_png_tuple("priv.png")], pincode="522002", district_id=1, mandal_id=1, town_village_id=1, area_id=1,
        )
        c = self._get_by_inc(self.adm_m1, inc)
        # Chatbot assignee key uses assigned_full_name/username
        comp_mod.assign_task(self.adm_m1, c["id"], self.emp_m1["id"])
        bot_reply = bot_mod.answer_citizen_query(cit2, f"check {inc}")["reply"]
        self.assertIn("Emp M1", bot_reply)

        comp_mod.accept_task(self.emp_m1, c["id"])
        comp_mod.update_task_status(self.emp_m1, c["id"], new_status="Resolved", remark="Fixed pipe leak for citizen verification.")
        comp_mod.submit_feedback(cit2, c["id"], accepted=True, rating=4, comment="PII comment here")
        comp_mod.submit_complaint_appeal(cit2, c["id"], "Secret appeal PII text about house.")
        auth_mod.send_email_otp(cit2["email"], "email_change", user_id=cit2["id"])

        exp_csv = priv_mod.export_own_data(cit2, "csv")
        self.assertIn("'=2+2", exp_csv["content"])
        self.assertIn("appeal", exp_csv["content"])
        exp_json = json.loads(priv_mod.export_own_data(cit2, "json")["content"])
        self.assertEqual(len(exp_json["appeals"]), 1)

        # Retention excludes user with recent session activity
        old_ts = (datetime.now(timezone.utc) - timedelta(days=800)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (old_ts, cit2["id"]))
            conn.execute("UPDATE complaints SET updated_at = ? WHERE user_id = ?", (old_ts, cit2["id"]))
            conn.execute("UPDATE complaint_feedback SET created_at = ? WHERE user_id = ?", (old_ts, cit2["id"]))
        auth_mod.create_persistent_session(cit2["id"], device_id="active-dev")
        purge_res = priv_mod.purge_expired_personal_data(retention_days=730)
        self.assertNotIn(cit2["id"], purge_res["anonymized_user_ids"])

        # Anonymize scrubs complaints.text, coordinates, pincode, images, feedback, appeals, otps, email_send_logs
        priv_mod.anonymize_own_account(cit2, "Full erasure check")
        with closing(db_mod.get_connection()) as conn:
            comp_after = conn.execute("SELECT text, pincode, latitude, longitude FROM complaints WHERE id = ?", (c["id"],)).fetchone()
            self.assertEqual(comp_after["text"], "[Anonymized grievance text]")
            self.assertEqual(comp_after["pincode"], "")
            self.assertIsNone(comp_after["latitude"])
            self.assertIsNone(comp_after["longitude"])
            fb_after = conn.execute("SELECT comment FROM complaint_feedback WHERE complaint_id = ?", (c["id"],)).fetchone()
            self.assertEqual(fb_after["comment"], "")
            ap_after = conn.execute("SELECT reason FROM complaint_appeals WHERE complaint_id = ?", (c["id"],)).fetchone()
            self.assertEqual(ap_after["reason"], "[Anonymized appeal reason]")
            img_after = conn.execute("SELECT original_filename, is_removed FROM complaint_images WHERE complaint_id = ?", (c["id"],)).fetchone()
            self.assertEqual(img_after["original_filename"], "anonymized")
            self.assertEqual(img_after["is_removed"], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM email_otps WHERE user_id = ?", (cit2["id"],)).fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM email_send_logs WHERE lower(recipient) = 'priv@example.com'").fetchone()[0], 0
            )
            self.assertFalse(list((Path(os.environ["CGS_UPLOADS_DIR"]) / str(c["id"])).glob("*.png")))

        # 3. Public transparency excludes is_spam & is_demo_spike
        with closing(db_mod.get_connection()) as conn, conn:
            for i in range(6):
                conn.execute(
                    """
                    INSERT INTO complaints (incident_id, user_id, text, location, department_id, district_id, priority, status, is_spam, is_demo_spike)
                    VALUES (?, ?, 'Noise', 'Loc', ?, 10, 'Low', 'Awaiting Assignment', ?, ?)
                    """,
                    (f"CIV-SP{i}", self.cit["id"], self.depts["Water"], 1 if i < 3 else 0, 1 if i >= 3 else 0),
                )
        pub = geo_mod.get_public_transparency_by_district()
        self.assertFalse(any(d["district"] == "Kurnool" for d in pub["visible_districts"]))

        # 4. Moderation repeat-run off-by-one + coverage NULL mandal guard + location mandal mismatch
        self.assertEqual(mod_mod.detect_gibberish("Water leak aaaaa urgent"), "Repeated character spam")
        cov = loc_mod.get_mandal_village_coverage(self.adm_m1)
        self.assertGreaterEqual(len(cov), 1)
        adm_d1 = auth_mod.create_user_account(
            self.sa1, "adm_d1_only", "Admin D1", "AdmPass@2026", "admin", district_id=1, email="admd1only@ap.gov.in"
        )
        with self.assertRaises(ValueError):
            loc_mod.set_village_coverage(adm_d1, 99, "small")
        with self.assertRaises(ValueError):
            loc_mod.resolve_location_selection(pincode="522002", district_id=1, mandal_id=2)


if __name__ == "__main__":
    unittest.main()
