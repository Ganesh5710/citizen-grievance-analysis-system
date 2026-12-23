"""
tests/test_phase2_identity_otp.py
Verification suite for Master Spec Phase 2:
  - Unique required email + E.164 Indian mobile normalization (mobile_verified=0, citizen dup warning)
  - Login with email OR username
  - Hashed 6-digit Email OTP (10m TTL, max 5 attempts, 60s cooldown, single-use, live-mode silence)
  - Staff OTP rules (state_head/super_admin/admin every login; employee new device or >14d)
  - Email change via OTP + security notice to old email + audit log + session revocation
  - Persistent server-side sessions (restore across refresh, revoked on logout/pw change/deactivation)
  - Daily email quota guard (90% pauses non-essential email while keeping OTP; 100% graceful error)
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
import shutil
import tempfile
import unittest

import core.auth as auth_mod
import core.database as db_mod
import notifications.service as notif_mod


class TestPhase2IdentityOtpSessions(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CGS_DB_PATH",
                "CGS_UPLOADS_DIR",
                "SMTP_MODE",
                "EMAIL_DAILY_LIMIT",
                "CGS_OTP_RESEND_COOLDOWN_SECONDS",
                "CGS_OTP_EMAIL_RATE_LIMIT_PER_HOUR",
            )
        }
        self._tmp_dir = tempfile.mkdtemp(prefix="cgs_phase2_id_")
        os.environ["CGS_DB_PATH"] = os.path.join(self._tmp_dir, "phase2_id.db")
        os.environ["CGS_UPLOADS_DIR"] = os.path.join(self._tmp_dir, "uploads")
        os.environ["SMTP_MODE"] = "console"
        os.environ["EMAIL_DAILY_LIMIT"] = "10"
        os.environ["CGS_OTP_RESEND_COOLDOWN_SECONDS"] = "60"
        os.environ["CGS_OTP_EMAIL_RATE_LIMIT_PER_HOUR"] = "10"
        db_mod.init_db()

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_01_email_uniqueness_email_login_and_indian_e164_mobile(self):
        with self.assertRaises(ValueError):
            auth_mod.register("noemail_u", "No Email", "Pass!2026", email="", require_email=True)

        with self.assertRaises(ValueError):
            auth_mod.register("bad_mob", "Bad Mob", "Pass!2026", email="bm@example.com", phone="12345")

        u1 = auth_mod.register(
            "cit_e164_1", "Citizen One", "Pass!2026", phone="9876543210", email="CIT.One@Example.COM", require_email=True
        )
        self.assertEqual(u1["email"], "cit.one@example.com")
        self.assertEqual(u1["phone"], "+919876543210")
        self.assertFalse(u1["mobile_verified"])

        # Duplicate email rejected cleanly
        with self.assertRaises(ValueError):
            auth_mod.register("cit_dup", "Dup Email", "Pass!2026", email="cit.one@example.com")

        # Duplicate mobile on citizen warns non-blockingly
        u2 = auth_mod.register(
            "cit_e164_2", "Citizen Two", "Pass!2026", phone="09876543210", email="cit.two@example.com"
        )
        self.assertEqual(u2["phone"], "+919876543210")
        self.assertTrue(u2.get("warning_duplicate_mobile"))

        # Account with require_email=True stays inactive until Email OTP is verified
        self.assertIsNone(auth_mod.login("cit_e164_1", "Pass!2026"))
        otp_signup = auth_mod.send_email_otp("cit.one@example.com", "signup", user_id=u1["id"])
        auth_mod.verify_email_otp("cit.one@example.com", "signup", otp_signup["dev_otp"])

        # Login with BOTH username and email works cleanly after verification
        by_user = auth_mod.login("cit_e164_1", "Pass!2026")
        by_email = auth_mod.login("cit.one@example.com", "Pass!2026")
        self.assertIsNotNone(by_user)
        self.assertIsNotNone(by_email)
        self.assertEqual(by_user["id"], by_email["id"])

    def test_02_email_otp_hash_cooldown_attempts_expiry_and_live_silence(self):
        t0 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
        cit = auth_mod.register("otp_cit", "OTP Citizen", "Pass!2026", email="otp.cit@example.com")
        self.assertFalse(cit["email_verified"])

        otp_res = auth_mod.send_email_otp("otp.cit@example.com", "signup", user_id=cit["id"], now=t0)
        code = otp_res["dev_otp"]
        self.assertEqual(len(code), 6)

        # Stored hashed, not plaintext
        with closing(db_mod.get_connection()) as conn:
            row = conn.execute("SELECT otp_hash FROM email_otps ORDER BY id DESC LIMIT 1").fetchone()
        self.assertNotIn(code, row["otp_hash"])

        # 60s cooldown enforced
        with self.assertRaises(ValueError):
            auth_mod.send_email_otp("otp.cit@example.com", "signup", user_id=cit["id"], now=t0 + timedelta(seconds=20))

        # 5 wrong attempts lock OTP permanently (even 6th with real code fails)
        for i in range(5):
            with self.assertRaises(ValueError):
                auth_mod.verify_email_otp("otp.cit@example.com", "signup", "000000", now=t0 + timedelta(seconds=30 + i))
        with self.assertRaises(ValueError):
            auth_mod.verify_email_otp("otp.cit@example.com", "signup", code, now=t0 + timedelta(minutes=1))

        # Request fresh OTP after cooldown -> verify succeeds -> marks email_verified=1 & prevents replay
        t1 = t0 + timedelta(seconds=65)
        otp2 = auth_mod.send_email_otp("otp.cit@example.com", "signup", user_id=cit["id"], now=t1)
        code2 = otp2["dev_otp"]

        # Expired after 11 minutes fails
        with self.assertRaises(ValueError):
            auth_mod.verify_email_otp("otp.cit@example.com", "signup", code2, now=t1 + timedelta(minutes=11))

        # Fresh code after another cooldown succeeds inside 10 min
        t2 = t1 + timedelta(seconds=65)
        os.environ["SMTP_MODE"] = "smtp"
        sent_mails: list[tuple[str, str, str]] = []
        otp3 = auth_mod.send_email_otp(
            "otp.cit@example.com",
            "signup",
            user_id=cit["id"],
            now=t2,
            smtp_sender=lambda to, s, b: sent_mails.append((to, s, b)),
        )
        # In live SMTP mode, dev_otp is NEVER returned
        self.assertEqual(otp3["dev_otp"], "")
        self.assertEqual(len(sent_mails), 1)
        live_code = sent_mails[0][2].split("is: ", 1)[1].split("\n", 1)[0].strip()

        verified = auth_mod.verify_email_otp("otp.cit@example.com", "signup", live_code, now=t2 + timedelta(minutes=2))
        self.assertTrue(verified["verified"])
        with closing(db_mod.get_connection()) as conn:
            ev = conn.execute("SELECT email_verified FROM users WHERE id = ?", (cit["id"],)).fetchone()[0]
        self.assertEqual(ev, 1)

        # Replay fails
        with self.assertRaises(ValueError):
            auth_mod.verify_email_otp("otp.cit@example.com", "signup", live_code, now=t2 + timedelta(minutes=3))

    def test_03_staff_login_otp_rules_email_change_and_persistent_sessions(self):
        t0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
            sid = int(conn.execute("INSERT INTO states (country_id, name, is_active) VALUES (1, 'AP', 1)").lastrowid)
            did = int(conn.execute("INSERT INTO districts (state_id, name, is_active) VALUES (?, 'Guntur', 1)", (sid,)).lastrowid)
            mid = int(conn.execute("INSERT INTO mandals (district_id, name, is_active) VALUES (?, 'Mangalagiri', 1)", (did,)).lastrowid)
            dept_id = conn.execute("SELECT id FROM departments ORDER BY id LIMIT 1").fetchone()[0]

        sh = auth_mod.redeem_invite_token(
            auth_mod.create_setup_invite("sh@ap.gov.in", "State Head", role="state_head")["token"],
            "StrongSH!2026",
        )
        sa = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(sh, email="sa@ap.gov.in", full_name="SA Dist", district_id=did)["token"],
            "StrongSA!2026",
        )
        adm = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(sa, email="adm@ap.gov.in", full_name="Adm M", mandal_id=mid)["token"],
            "StrongAdm!2026",
        )
        emp = auth_mod.redeem_invite_token(
            auth_mod.invite_staff_member(adm, email="emp@ap.gov.in", full_name="Emp V", department_id=dept_id, district_id=did, mandal_id=mid)["token"],
            "StrongEmp!2026",
        )

        # state_head, super_admin, admin ALWAYS require login OTP
        self.assertTrue(auth_mod.requires_login_otp(sh, device_id="devA", now=t0))
        self.assertTrue(auth_mod.requires_login_otp(sa, device_id="devA", now=t0))
        self.assertTrue(auth_mod.requires_login_otp(adm, device_id="devA", now=t0))

        # employee requires OTP initially, then NOT on same device within 14d, YES on new device or >14d
        self.assertTrue(auth_mod.requires_login_otp(emp, device_id="devA", now=t0))
        e_otp = auth_mod.send_email_otp(emp["email"], "login_staff", user_id=emp["id"], now=t0)
        auth_mod.verify_email_otp(emp["email"], "login_staff", e_otp["dev_otp"], now=t0 + timedelta(seconds=30))
        tok_a = auth_mod.create_persistent_session(emp["id"], device_id="devA", now=t0 + timedelta(seconds=30))
        emp_refreshed = auth_mod.restore_session_from_token(tok_a, now=t0 + timedelta(minutes=5))
        self.assertIsNotNone(emp_refreshed)
        self.assertEqual(emp_refreshed["id"], emp["id"])

        # Same device within 14 days -> OTP not required
        self.assertFalse(auth_mod.requires_login_otp(emp_refreshed, device_id="devA", now=t0 + timedelta(days=5)))
        # New device -> OTP required
        self.assertTrue(auth_mod.requires_login_otp(emp_refreshed, device_id="devB", now=t0 + timedelta(days=5)))
        # After 14 days on same device -> OTP required again
        self.assertTrue(auth_mod.requires_login_otp(emp_refreshed, device_id="devA", now=t0 + timedelta(days=15)))

        # Logout revokes session
        auth_mod.revoke_session_token(tok_a, now=t0 + timedelta(minutes=10))
        self.assertIsNone(auth_mod.restore_session_from_token(tok_a, now=t0 + timedelta(minutes=11)))

        # Password change revokes active sessions
        tok_adm = auth_mod.create_persistent_session(adm["id"], device_id="devAdm", now=t0)
        self.assertIsNotNone(auth_mod.restore_session_from_token(tok_adm, now=t0 + timedelta(minutes=2)))
        adm = auth_mod.change_own_password(adm, "StrongAdm!2026", "NewStrongAdm!2026")
        self.assertIsNone(auth_mod.restore_session_from_token(tok_adm, now=t0 + timedelta(minutes=3)))

        # Email change sends OTP to new email + notice to old email + audit logs + revokes session
        os.environ["EMAIL_DAILY_LIMIT"] = "50"
        tok_emp2 = auth_mod.create_persistent_session(emp["id"], device_id="devA", now=t0 + timedelta(hours=1))
        chg_mails: list[tuple[str, str, str]] = []
        os.environ["SMTP_MODE"] = "smtp"
        auth_mod.request_email_change(
            emp_refreshed,
            "emp.new@ap.gov.in",
            now=t0 + timedelta(hours=1),
            smtp_sender=lambda to, s, b: chg_mails.append((to, s, b)),
        )
        # 1 OTP email to new + 1 security notice to old
        self.assertEqual([m[0] for m in chg_mails], ["emp.new@ap.gov.in", "emp@ap.gov.in"])
        chg_code = chg_mails[0][2].split("is: ", 1)[1].split("\n", 1)[0].strip()
        emp_updated = auth_mod.confirm_email_change(
            emp_refreshed, "emp.new@ap.gov.in", chg_code, now=t0 + timedelta(hours=1, minutes=1)
        )
        self.assertEqual(emp_updated["email"], "emp.new@ap.gov.in")
        self.assertTrue(emp_updated["email_verified"])
        self.assertIsNone(auth_mod.restore_session_from_token(tok_emp2, now=t0 + timedelta(hours=1, minutes=2)))

        # Deactivation also revokes active sessions
        tok_emp3 = auth_mod.create_persistent_session(emp["id"], device_id="devA", now=t0 + timedelta(hours=2))
        self.assertIsNotNone(auth_mod.restore_session_from_token(tok_emp3, now=t0 + timedelta(hours=2, minutes=1)))
        auth_mod.set_user_active(adm, emp["id"], False)
        self.assertIsNone(auth_mod.restore_session_from_token(tok_emp3, now=t0 + timedelta(hours=2, minutes=2)))

    def test_04_brevo_daily_quota_90_pct_nonessential_pause_and_100_pct_lock(self):
        t0 = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
        os.environ["EMAIL_DAILY_LIMIT"] = "10"

        cit = auth_mod.register("quota_cit", "Quota Cit", "Pass!2026", email="quota.cit@example.com")
        otp_info = auth_mod.send_email_otp(cit["email"], "signup", user_id=cit["id"], now=t0)
        auth_mod.verify_email_otp(cit["email"], "signup", otp_info["dev_otp"], now=t0)
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("DELETE FROM email_send_logs")

        # Simulate 9 sent emails today (= 90% of 10)
        today_str = t0.strftime("%Y-%m-%d")
        now_str = t0.strftime("%Y-%m-%d %H:%M:%S")
        with closing(db_mod.get_connection()) as conn, conn:
            for i in range(9):
                conn.execute(
                    "INSERT INTO email_send_logs (recipient, purpose, is_essential, status, sent_date, created_at) "
                    "VALUES (?, 'general', 0, 'sent', ?, ?)",
                    (f"u{i}@example.com", today_str, now_str),
                )

        q_status = notif_mod.get_email_quota_status(now=t0)
        self.assertTrue(q_status["non_essential_paused"])
        self.assertFalse(q_status["exhausted"])

        # Non-essential notification email is deferred cleanly at >= 90%
        sent_non_ess: list[str] = []
        notif_mod.queue_notification(
            cit["id"],
            "complaint_updated",
            "Update",
            "Status changed",
            deliver_now=False,
        )
        deliv = notif_mod.deliver_pending_emails(
            smtp_sender=lambda to, s, b: sent_non_ess.append(to),
            now=t0,
        )
        self.assertEqual(deliv["sent"], 0)
        self.assertEqual(len(sent_non_ess), 0)

        # Essential OTP STILL succeeds at 90% (uses the 10th/last slot)
        otp_ok = auth_mod.send_email_otp("quota.cit@example.com", "password_reset", user_id=cit["id"], now=t0)
        self.assertEqual(len(otp_ok["dev_otp"]), 6)

        # Now 10/10 sent (100% exhausted) -> EmailQuotaExceededError raised gracefully
        with self.assertRaises(notif_mod.EmailQuotaExceededError):
            auth_mod.send_email_otp(
                "other@example.com", "signup", now=t0 + timedelta(seconds=70)
            )


if __name__ == "__main__":
    unittest.main()
