"""
tests/test_audit_fixes.py
Verification tests for authentication hardening, input validation,
public ticket lookup anti-enumeration/lockout, < 5 transparency suppression,
DPDP privacy disclosures, and 730-day retention purge.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import os
import shutil
import tempfile
import unittest

import core.analytics_geo as analytics_geo
import core.auth as auth_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.privacy as privacy_mod
import core.public_status as pub_mod
import core.security as sec_mod
import core.utils as utils_mod

_SAVED_ENV: dict[str, str | None] = {}
_TMP_DIR = ""


def setUpModule():
    global _TMP_DIR
    for k in (
        "CGS_DB_PATH",
        "CGS_UPLOADS_DIR",
        "CGS_SEED_PASSWORD",
        "CGS_RESET_CODE_TTL_MINUTES",
        "CGS_RESET_RATE_LIMIT_PER_HOUR",
        "CGS_PUBLIC_LOOKUP_RATE_LIMIT_PER_HOUR",
        "CGS_DATA_RETENTION_DAYS",
        "CGS_DAILY_SUBMISSION_LIMIT",
        "CGS_SUBMISSION_COOLDOWN_SECONDS",
    ):
        _SAVED_ENV[k] = os.environ.get(k)

    _TMP_DIR = tempfile.mkdtemp(prefix="cgs_audit_test_")
    os.environ["CGS_DB_PATH"] = os.path.join(_TMP_DIR, "audit_test.db")
    os.environ["CGS_UPLOADS_DIR"] = os.path.join(_TMP_DIR, "uploads")
    os.environ["CGS_SEED_PASSWORD"] = "TestSeed@2026"
    os.environ.pop("CGS_RESET_CODE_TTL_MINUTES", None)
    os.environ["CGS_RESET_RATE_LIMIT_PER_HOUR"] = "5"
    os.environ["CGS_PUBLIC_LOOKUP_RATE_LIMIT_PER_HOUR"] = "30"
    os.environ["CGS_DATA_RETENTION_DAYS"] = "730"
    os.environ["CGS_DAILY_SUBMISSION_LIMIT"] = "100"
    os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"

    db_mod.init_db()
    with closing(db_mod.get_connection()) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO countries (id, name, code, is_active) VALUES (1, 'India', 'IN', 1)")
        conn.execute("INSERT OR IGNORE INTO states (id, country_id, name, code, is_active) VALUES (1, 1, 'Andhra Pradesh', 'AP', 1)")
        conn.execute("INSERT OR IGNORE INTO districts (id, state_id, name, is_active, allow_self_claim) VALUES (1, 1, 'Guntur', 1, 0)")
        conn.execute("INSERT OR IGNORE INTO districts (id, state_id, name, is_active, allow_self_claim) VALUES (2, 1, 'Krishna', 1, 0)")
        conn.execute("INSERT OR IGNORE INTO areas (id, district_id, name, latitude, longitude, is_active) VALUES (1, 1, 'Brodipet', 16.306, 80.436, 1)")
        conn.execute("INSERT OR IGNORE INTO areas (id, district_id, name, latitude, longitude, is_active) VALUES (2, 2, 'Benz Circle', 16.498, 80.656, 1)")


def tearDownModule():
    for k, v in _SAVED_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    if _TMP_DIR:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


class TestAuditFixes(unittest.TestCase):
    def test_argon2_hashing_and_legacy_pbkdf2_upgrade(self):
        hashed, marker = sec_mod.hash_password("StrongPass@2026")
        self.assertTrue(hashed.startswith("$argon2id$"))
        self.assertEqual(marker, "argon2id")
        self.assertTrue(sec_mod.verify_password("StrongPass@2026", hashed, marker))
        self.assertFalse(sec_mod.needs_password_rehash(hashed))

        # Legacy PBKDF2 account transparently upgrades to Argon2id on login
        user = auth_mod.register(
            "legacy_user",
            "  ravi   kumar ",
            "LegacyPass@2026",
            phone="9876543210",
            email="legacy@example.com",
            require_email=False,
        )
        self.assertEqual(user["full_name"], "Ravi Kumar")
        legacy_salt = os.urandom(16)
        legacy_dk = hashlib.pbkdf2_hmac("sha256", b"LegacyPass@2026", legacy_salt, sec_mod.PBKDF2_ITERATIONS)
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, salt = ? WHERE id = ?",
                (legacy_dk.hex(), legacy_salt.hex(), user["id"]),
            )

        logged_in = auth_mod.login("legacy_user", "LegacyPass@2026")
        self.assertIsNotNone(logged_in)
        with closing(db_mod.get_connection()) as conn:
            new_hash = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()["password_hash"]
        self.assertTrue(new_hash.startswith("$argon2id$"))

    def test_input_validation_and_password_strength(self):
        for bad_pw in ("short1A", "alllowercase1", "ALLUPPERCASE1", "NoDigitsOrSym", "Password123"):
            with self.assertRaises(ValueError):
                utils_mod.validate_password_strength(bad_pw)

        for bad_user in ("ab", "1startsdigit", "bad-dash", "a" * 21):
            with self.assertRaises(ValueError):
                auth_mod.register(bad_user, "Valid Name", "ValidPass@2026", email="u@example.com", require_email=False)

        for bad_phone in ("5123456789", "91234", "abcdefghij"):
            with self.assertRaises(ValueError):
                auth_mod.register("validuser9", "Valid Name", "ValidPass@2026", phone=bad_phone, email="v9@example.com", require_email=False)

    def test_signup_requires_email_otp_verification_before_login(self):
        reg = auth_mod.register(
            "otp_citizen",
            "anu sharma",
            "Citizen@2026",
            phone="9123456789",
            email="otp.citizen@example.com",
            require_email=True,
        )
        self.assertEqual(reg["full_name"], "Anu Sharma")
        self.assertFalse(reg["is_active"])
        self.assertFalse(reg["email_verified"])
        self.assertIsNone(auth_mod.login("otp_citizen", "Citizen@2026"))

        otp_res = auth_mod.send_email_otp("otp.citizen@example.com", "signup", user_id=reg["id"])
        auth_mod.verify_email_otp("otp.citizen@example.com", "signup", otp_res["dev_otp"])
        logged = auth_mod.login("otp_citizen", "Citizen@2026")
        self.assertIsNotNone(logged)
        self.assertEqual(logged["role"], "user")

    def test_reset_code_10min_default_single_use_and_attempt_lockout(self):
        user = auth_mod.register(
            "reset_citizen",
            "Sita Devi",
            "ResetOld@2026",
            email="reset.citizen@example.com",
            require_email=False,
        )
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (user["id"],))
        auth_mod.request_password_reset("reset.citizen@example.com")
        with closing(db_mod.get_connection()) as conn:
            row = conn.execute(
                "SELECT created_at, expires_at FROM password_reset_codes WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user["id"],),
            ).fetchone()
        created = utils_mod.parse_utc(row["created_at"])
        expires = utils_mod.parse_utc(row["expires_at"])
        self.assertEqual(int((expires - created).total_seconds()), 600)

        # 5 wrong guesses invalidate unused reset codes
        for _ in range(5):
            with self.assertRaises(ValueError):
                auth_mod.confirm_password_reset("reset.citizen@example.com", "000000", "NewPass@2026")
        with closing(db_mod.get_connection()) as conn:
            unused = conn.execute(
                "SELECT COUNT(*) AS cnt FROM password_reset_codes WHERE user_id = ? AND used_at IS NULL",
                (user["id"],),
            ).fetchone()["cnt"]
        self.assertEqual(unused, 0)

    def test_public_ticket_non_sequential_and_lockout(self):
        user = auth_mod.register(
            "ticket_citizen",
            "Kiran Rao",
            "TicketPass@2026",
            phone="9876501234",
            email="kiran.rao@example.com",
            require_email=False,
        )
        with closing(db_mod.get_connection()) as conn:
            dept_id = conn.execute("SELECT id FROM departments WHERE is_active = 1 ORDER BY id LIMIT 1").fetchone()["id"]
        c1 = comp_mod.submit_complaint(
            user,
            dept_id,
            "Streetlight dark near Brodipet main junction for three days",
            district_id=1,
            area_id=1,
        )
        c2 = comp_mod.submit_complaint(
            user,
            dept_id,
            "Drainage blocked near Brodipet market causing waterlogging",
            district_id=1,
            area_id=1,
        )
        self.assertRegex(c1, r"^CIV-[0-9A-F]{8}$")
        self.assertRegex(c2, r"^CIV-[0-9A-F]{8}$")
        self.assertNotEqual(c1, c2)

        # Same generic error for nonexistent ticket vs wrong verifier
        err_missing = None
        err_wrong = None
        try:
            pub_mod.lookup_public_status("CIV-99999999", "0000", client_key="client-a")
        except ValueError as exc:
            err_missing = str(exc)
        try:
            pub_mod.lookup_public_status(c1, "0000", client_key="client-a")
        except ValueError as exc:
            err_wrong = str(exc)
        self.assertEqual(err_missing, err_wrong)

        # Repeated failures on the same ticket lock it temporarily
        for _ in range(5):
            with self.assertRaises(ValueError):
                pub_mod.lookup_public_status(c1, "0000", client_key="client-lock")
        with self.assertRaises(ValueError) as lock_exc:
            pub_mod.lookup_public_status(c1, "1234", client_key="client-lock")
        self.assertIn("try again later", str(lock_exc.exception).lower())

        ok = pub_mod.lookup_public_status(c1, "1234", client_key="client-good")
        self.assertEqual(ok["incident_id"], c1)

    def test_transparency_suppression_privacy_and_retention_purge(self):
        user = auth_mod.register(
            "retain_citizen",
            "Meena Iyer",
            "Retain@2026",
            phone="9988776655",
            email="meena@example.com",
            require_email=False,
        )
        with closing(db_mod.get_connection()) as conn:
            dept_id = conn.execute("SELECT id FROM departments WHERE is_active = 1 ORDER BY id LIMIT 1").fetchone()["id"]
        # District 2 gets only 1 complaint -> must stay suppressed (< 5 rule)
        comp_mod.submit_complaint(
            user,
            dept_id,
            "Water pipeline leak in Benz Circle residential street since morning",
            district_id=2,
            area_id=2,
        )
        summary = analytics_geo.get_public_transparency_summary()
        visible_districts = {d["district"] for d in summary["visible_districts"]}
        self.assertNotIn("Krishna", visible_districts)
        self.assertGreaterEqual(summary["suppressed_groups_count"], 1)

        notice = privacy_mod.get_privacy_notice_markdown()
        self.assertIn("designed with the dpdp act, 2023 in mind", notice.lower())
        self.assertIn("Grievance Officer", notice)
        self.assertIn("Right to Correction", notice)
        self.assertIn("Minors", notice)

        # Backdate complaint & user beyond 730 days and verify purge
        old_ts = utils_mod.format_utc(datetime.now(timezone.utc) - timedelta(days=800))
        with closing(db_mod.get_connection()) as conn, conn:
            comp_row = conn.execute("SELECT id FROM complaints WHERE user_id = ? LIMIT 1", (user["id"],)).fetchone()
            conn.execute(
                "UPDATE complaints SET status = 'Closed', resolved_at = ?, updated_at = ?, house_no = 'H-42', street = 'Main Road' WHERE id = ?",
                (old_ts, old_ts, comp_row["id"]),
            )
            conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (old_ts, user["id"]))

        purge_res = privacy_mod.purge_expired_personal_data(retention_days=730)
        self.assertGreaterEqual(purge_res["anonymized_count"], 1)
        with closing(db_mod.get_connection()) as conn:
            u_after = conn.execute("SELECT is_active, email, phone FROM users WHERE id = ?", (user["id"],)).fetchone()
            c_after = conn.execute("SELECT house_no, street FROM complaints WHERE user_id = ? LIMIT 1", (user["id"],)).fetchone()
        self.assertEqual(u_after["is_active"], 0)
        self.assertEqual(u_after["email"], "")
        self.assertEqual(u_after["phone"], "")
        self.assertEqual(c_after["house_no"], "")
        self.assertEqual(c_after["street"], "")

    def test_split_login_messages_15m_lockout_and_attempt_reset(self):
        # 1. Unknown email and wrong password share exact generic error
        u_miss, err_miss = auth_mod.authenticate_user("unknown.person@example.com", "WrongPass@1")
        self.assertIsNone(u_miss)
        self.assertEqual(err_miss, "Wrong email or password")

        user = auth_mod.register(
            "split_user",
            "Split Tester",
            "SplitPass@2026",
            email="split.tester@example.com",
            require_email=False,
        )
        u_badpw, err_badpw = auth_mod.authenticate_user("split.tester@example.com", "WrongPass@1")
        self.assertIsNone(u_badpw)
        self.assertEqual(err_badpw, "Wrong email or password")

        # 2. Failed counter clears on successful login
        t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)
        for idx in range(3):
            u, err = auth_mod.authenticate_user("split.tester@example.com", f"Wrong{idx}!", now=t0 + timedelta(seconds=idx))
            self.assertIsNone(u)
            self.assertEqual(err, "Wrong email or password")

        ok_u, ok_err = auth_mod.authenticate_user("split.tester@example.com", "SplitPass@2026", now=t0 + timedelta(minutes=1))
        self.assertIsNotNone(ok_u)
        self.assertIsNone(ok_err)
        with closing(db_mod.get_connection()) as conn:
            row = conn.execute("SELECT failed_login_attempts, locked_until FROM users WHERE id = ?", (user["id"],)).fetchone()
            la_cnt = conn.execute(
                "SELECT COUNT(*) FROM login_attempts WHERE lower(username) IN ('split_user', 'split.tester@example.com')"
            ).fetchone()[0]
        self.assertEqual(row["failed_login_attempts"], 0)
        self.assertIsNone(row["locked_until"])
        self.assertEqual(la_cnt, 0)

        # 3. 5 consecutive failures trigger 15-minute lockout with minute countdown
        t1 = datetime(2026, 12, 10, 11, 0, 0, tzinfo=timezone.utc)
        for idx in range(5):
            u, err = auth_mod.authenticate_user("split.tester@example.com", f"BadTry{idx}!", now=t1 + timedelta(seconds=idx))
            self.assertIsNone(u)
            self.assertEqual(err, "Wrong email or password")
        u_locked, err_locked = auth_mod.authenticate_user("split.tester@example.com", "SplitPass@2026", now=t1 + timedelta(minutes=2))
        self.assertIsNone(u_locked)
        self.assertRegex(err_locked, r"^Too many attempts, try again in \d+ minutes$")

        # Automatically expires after 15 minutes and clears counters on login
        u_after, err_after = auth_mod.authenticate_user("split.tester@example.com", "SplitPass@2026", now=t1 + timedelta(minutes=16))
        self.assertIsNotNone(u_after)
        self.assertIsNone(err_after)

        # 4. Deactivated account message only shown after valid password
        with closing(db_mod.get_connection()) as conn, conn:
            conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (user["id"],))
        _, err_inact_badpw = auth_mod.authenticate_user("split.tester@example.com", "WrongPass@1")
        self.assertEqual(err_inact_badpw, "Wrong email or password")
        _, err_inact_okpw = auth_mod.authenticate_user("split.tester@example.com", "SplitPass@2026")
        self.assertEqual(err_inact_okpw, "Account deactivated")

    def test_seed_users_requires_seed_password_and_is_idempotent(self):
        import scripts.seed_users as seed_mod

        # Missing SEED_PASSWORD must not silently generate a random password
        self.assertEqual(seed_mod.seed_users(password=""), {})

        initial_pw = sec_mod.generate_temp_password(14)
        created = seed_mod.seed_users(password=initial_pw)
        self.assertEqual(
            set(created.keys()),
            {"superadmin@example.com", "admin@example.com", "officer@example.com", "citizen@example.com"},
        )
        for email, pw in created.items():
            u, err = auth_mod.authenticate_user(email, pw)
            self.assertIsNotNone(u, f"Seeded login failed for {email}: {err}")
            self.assertIsNone(err)
            self.assertTrue(u["is_active"])
            self.assertTrue(u["email_verified"])

        # Re-running without reset preserves existing passwords
        rotated_pw = sec_mod.generate_temp_password(14)
        again = seed_mod.seed_users(password=rotated_pw)
        self.assertEqual(again, {})
        u_keep, _ = auth_mod.authenticate_user("admin@example.com", initial_pw)
        self.assertIsNotNone(u_keep)

        # Reset mode updates existing seeded accounts with an explicit new password
        updated = seed_mod.seed_users(password=rotated_pw, reset_existing=True)
        self.assertEqual(
            set(updated.keys()),
            {"superadmin@example.com", "admin@example.com", "officer@example.com", "citizen@example.com"},
        )
        for email in updated:
            u2, err2 = auth_mod.authenticate_user(email, rotated_pw)
            self.assertIsNotNone(u2, f"Reset login failed for {email}: {err2}")
            self.assertIsNone(err2)


if __name__ == "__main__":
    unittest.main()
