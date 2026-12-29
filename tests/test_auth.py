"""Continue with Google (OpenID Connect), account linking, the database migration and the email settings.

Google's endpoints are stood in for by tests/oidc_provider.py on 127.0.0.1: real HTTP, real authorization codes with
PKCE, real RS256-signed ID tokens. Everything on Rafiq's side is the production code (api/google.py, api/security.py,
api/main.py). A sign-in against Google itself needs the project's own OAuth client: see api/README.md.
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "transcription"), str(ROOT)]

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api.google import GoogleOidc, rsa_sha256_verify  # noqa: E402
from api.main import clinical_approval_required  # noqa: E402
from api.mailer import MailError, SmtpConfig  # noqa: E402
from api.store import Store  # noqa: E402
from tests.oidc_provider import LocalOidcProvider  # noqa: E402
from tests.test_api import ANON, PASSWORD, ApiCase  # noqa: E402

GOOGLE_USER = {"sub": "109876543210", "email": "amal@clinic.test", "name": "Dr Amal Google", "email_verified": True}


class GoogleCase(ApiCase):
    @classmethod
    def setUpClass(cls):
        cls.google = LocalOidcProvider().start()  # one RSA key for the class (generation takes a few seconds)

    @classmethod
    def tearDownClass(cls):
        cls.google.stop()

    def setUp(self):
        super().setUp()
        self.google.next_user = dict(GOOGLE_USER)
        self.google.tamper = None

    def start(self, c: TestClient, intent="login", password=None, headers=None) -> httpx.Response:
        return c.post("/api/auth/google/start", json={"intent": intent, **({"password": password} if password else {})},
                      headers=headers or ANON)

    def google_round_trip(self, c: TestClient, intent="login", password=None, headers=None, user=None) -> str:
        """Start -> provider (account chosen) -> callback. Returns where Rafiq sends the browser."""
        if user is not None:
            self.google.next_user = user
        r = self.start(c, intent, password, headers)
        self.assertEqual(r.status_code, 200, r.text)
        to_provider = httpx.get(r.json()["url"], follow_redirects=False)
        self.assertEqual(to_provider.status_code, 302)
        back = urllib.parse.urlsplit(to_provider.headers["location"])
        r = c.get(f"{back.path}?{back.query}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        return r.headers["location"]


class GoogleSignInTests(GoogleCase):
    def test_new_doctor_with_google(self):
        c = TestClient(self.app)
        self.assertTrue(c.get("/api/auth/config").json()["google_enabled"])
        self.assertEqual(self.google_round_trip(c), "/#/new?google=created")
        me = c.get("/api/auth/me").json()["doctor"]
        self.assertEqual((me["email"], me["display_name"], me["email_verified"], me["google_linked"], me["has_password"]),
                         ("amal@clinic.test", "Dr Amal Google", True, True, False))
        self.assertFalse(me["clinician_approved"])  # Google proves who it is, not that they may see patients
        self.assertEqual(c.get("/api/visits").json()["error"], "clinician_not_approved")
        query = self.google.requests[-1]
        self.assertEqual(query["scope"], "openid email profile")  # nothing else: no Gmail, no Drive
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertTrue(query["nonce"] and query["state"])
        self.assertEqual(query["redirect_uri"], "http://testserver/api/auth/google/callback")

        again = TestClient(self.app)  # the same Google account later: the same Rafiq account, found by `sub`
        self.assertEqual(self.google_round_trip(again), "/#/new")
        self.assertEqual(again.get("/api/auth/me").json()["doctor"]["id"], me["id"])
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 1)
        # a Google-only account has no Rafiq password: password sign-in fails like any wrong password
        r = TestClient(self.app).post("/api/auth/login", json={"email": "amal@clinic.test", "password": ""}, headers=ANON)
        self.assertEqual(r.status_code, 422)
        r = TestClient(self.app).post("/api/auth/login", json={"email": "amal@clinic.test", "password": "x" * 12},
                                      headers=ANON)
        self.assertEqual(r.json()["error"], "login_failed")

    def test_google_only_doctor_can_set_a_rafiq_password_by_email(self):
        self.google_round_trip(TestClient(self.app))
        TestClient(self.app).post("/api/auth/forgot-password", json={"email": "amal@clinic.test"}, headers=ANON)
        token = self.sink.link(self.sink.wait_for("amal@clinic.test")[0], "reset")
        r = TestClient(self.app).post("/api/auth/reset-password", json={"token": token, "password": PASSWORD,
                                                                       "password_confirm": PASSWORD}, headers=ANON)
        self.assertEqual(r.status_code, 200)
        self.login()

    def test_existing_verified_account_is_never_linked_automatically(self):
        self.client()  # password account, verified, with clinical access
        c = TestClient(self.app)
        self.assertEqual(self.google_round_trip(c), "/#/signin?google=google_link_required")
        self.assertEqual(c.get("/api/auth/me").status_code, 401)  # no session
        row = self.services.store.one("SELECT google_sub FROM doctors WHERE email = 'amal@clinic.test'")
        self.assertIsNone(row["google_sub"])
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 1)  # no duplicate

    def test_link_google_after_password_confirmation(self):
        c, h = self.client()
        r = self.start(c, "link", "wrong password 1", h)
        self.assertEqual(r.json()["error"], "password_wrong")
        r = self.start(TestClient(self.app), "link", None, ANON)  # signed out
        self.assertEqual(r.json()["error"], "not_signed_in")
        r = self.start(c, "link", PASSWORD, {"X-Rafiq-CSRF": "forged"})
        self.assertEqual(r.json()["error"], "csrf")
        self.assertEqual(self.google_round_trip(c, "link", PASSWORD, h), "/#/account?google=linked")
        self.assertTrue(c.get("/api/auth/me").json()["doctor"]["google_linked"])
        later = TestClient(self.app)
        self.assertEqual(self.google_round_trip(later), "/#/new")
        me = later.get("/api/auth/me").json()["doctor"]
        self.assertEqual((me["email"], me["clinician_approved"]), ("amal@clinic.test", True))
        self.login()  # the password still works too

    def test_link_refuses_a_google_account_with_another_email(self):
        c, h = self.client()
        other = {**GOOGLE_USER, "sub": "5555", "email": "someone.else@clinic.test"}
        self.assertEqual(self.google_round_trip(c, "link", PASSWORD, h, user=other),
                         "/#/account?google=google_email_differs")
        self.assertFalse(c.get("/api/auth/me").json()["doctor"]["google_linked"])

    def test_a_google_account_links_to_one_rafiq_account_only(self):
        c, h = self.client()
        self.google_round_trip(c, "link", PASSWORD, h)
        self.register("second@clinic.test", "Dr Second")
        self.verify("second@clinic.test")
        c2, h2 = self.login("second@clinic.test")
        same_google = {**GOOGLE_USER, "email": "second@clinic.test"}  # same sub, as if its email had changed
        self.assertEqual(self.google_round_trip(c2, "link", PASSWORD, h2, user=same_google),
                         "/#/account?google=google_account_in_use")

    def test_unverified_registration_is_claimed_by_the_verified_owner(self):
        """Someone registered the owner's address first (never verified). The owner then uses Google."""
        self.register(password="attacker pass 2026")
        c = TestClient(self.app)
        self.assertEqual(self.google_round_trip(c), "/#/new")
        me = c.get("/api/auth/me").json()["doctor"]
        self.assertEqual((me["google_linked"], me["email_verified"], me["has_password"]), (True, True, False))
        r = TestClient(self.app).post("/api/auth/login", json={"email": "amal@clinic.test",
                                                               "password": "attacker pass 2026"}, headers=ANON)
        self.assertEqual(r.json()["error"], "login_failed")  # the earlier registrant's password is gone
        old_link = self.sink.link(self.sink.wait_for("amal@clinic.test")[0], "verify")
        r = TestClient(self.app).post("/api/auth/verify-email", json={"token": old_link}, headers=ANON)
        self.assertEqual(r.json()["error"], "link_invalid")  # and so is their verification link

    def test_unverified_google_email_is_refused(self):
        c = TestClient(self.app)
        user = {**GOOGLE_USER, "email_verified": False}
        self.assertEqual(self.google_round_trip(c, user=user), "/#/signin?google=google_email_unverified")
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 0)

    def test_forged_or_altered_tokens_are_refused(self):
        for tamper in ("bad_signature", "wrong_aud", "wrong_iss", "expired", "wrong_nonce", "alg_none", "hs256"):
            self.google.tamper = tamper
            c = TestClient(self.app)
            where = self.google_round_trip(c)
            self.assertTrue(where.startswith("/#/signin?google=token_"), (tamper, where))
            self.assertEqual(c.get("/api/auth/me").status_code, 401, tamper)
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 0)

    def test_state_is_bound_to_the_browser_and_single_use(self):
        c = TestClient(self.app)
        r = self.start(c)
        back = urllib.parse.urlsplit(httpx.get(r.json()["url"], follow_redirects=False).headers["location"])
        stranger = TestClient(self.app)  # login CSRF: another browser presents the code and state
        r2 = stranger.get(f"{back.path}?{back.query}", follow_redirects=False)
        self.assertEqual(r2.headers["location"], "/#/signin?google=expired")
        self.assertEqual(stranger.get("/api/auth/me").status_code, 401)
        r3 = c.get(f"{back.path}?{back.query}", follow_redirects=False)  # the state was used up by that attempt
        self.assertEqual(r3.headers["location"], "/#/signin?google=expired")
        r4 = c.get("/api/auth/google/callback?state=made-up-state-value-000&code=x", follow_redirects=False)
        self.assertEqual(r4.headers["location"], "/#/signin?google=expired")

    def test_authorization_code_is_exchanged_once_and_with_pkce(self):
        c = TestClient(self.app)
        r = self.start(c)
        back = urllib.parse.urlsplit(httpx.get(r.json()["url"], follow_redirects=False).headers["location"])
        code = urllib.parse.parse_qs(back.query)["code"][0]
        # the code alone (without our PKCE verifier and secret) is useless at the token endpoint
        r = httpx.post(self.services.google.token_endpoint, data={
            "code": code, "client_id": self.google.client_id, "client_secret": self.google.client_secret,
            "redirect_uri": self.services.google.redirect_uri, "grant_type": "authorization_code",
            "code_verifier": "guessed-verifier-" + "x" * 40})
        self.assertEqual(r.json()["error"], "invalid_grant")

    def test_cancel_at_google(self):
        c = TestClient(self.app)
        r = self.start(c)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(r.json()["url"]).query)["state"][0]
        r = c.get(f"/api/auth/google/callback?error=access_denied&state={state}", follow_redirects=False)
        self.assertEqual(r.headers["location"], "/#/signin?google=cancelled")

    def test_wrong_address_is_explained(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:9999")
        r = self.start(c)
        self.assertEqual(r.json(), {"error": "google_wrong_address", "params": {"url": "http://testserver"}})


class AcademicAccessTests(GoogleCase):
    """The local academic version: a verified account has clinical access at once, without an administrator."""
    clinical_approval = False

    def test_verified_email_gives_access_at_once(self):
        self.register()
        r = TestClient(self.app).post("/api/auth/login", json={"email": "amal@clinic.test", "password": PASSWORD},
                                      headers=ANON)
        self.assertEqual(r.json()["error"], "email_not_verified")  # still: no sign-in before the emailed link
        self.verify("amal@clinic.test")
        c, h = self.login()  # no admin step
        self.assertTrue(c.get("/api/auth/me").json()["doctor"]["clinician_approved"])
        self.assertEqual(c.get("/api/visits").status_code, 200)
        self.assertEqual(self.visit(c, h)[:4], "vis_")
        self.assertTrue(c.get("/api/auth/config").json()["clinical_approval_required"] is False)
        # the stored approval is untouched: a later switch to "required" still needs an administrator
        self.assertEqual(self.services.store.one("SELECT clinician_approved FROM doctors")["clinician_approved"], 0)

    def test_google_gives_access_at_once(self):
        c = TestClient(self.app)
        self.assertEqual(self.google_round_trip(c), "/#/new?google=created")
        self.assertTrue(c.get("/api/auth/me").json()["doctor"]["clinician_approved"])
        self.assertEqual(c.get("/api/visits").status_code, 200)

    def test_isolation_and_linking_rules_still_hold(self):
        a, ha = self.client("a@clinic.test", "Dr A")
        b, hb = self.client("b@clinic.test", "Dr B")
        vid = self.visit(a, ha)
        self.assertEqual(b.get(f"/api/visits/{vid}").status_code, 404)
        self.assertEqual(b.get(f"/api/visits/{vid}/audio").status_code, 404)
        self.google.next_user = {**GOOGLE_USER, "email": "a@clinic.test"}
        self.assertEqual(self.google_round_trip(TestClient(self.app)), "/#/signin?google=google_link_required")
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 2)


class AccessPolicyTests(unittest.TestCase):
    def test_approval_is_optional_only_on_this_computer(self):
        self.assertFalse(clinical_approval_required("http://localhost:8000", {}))
        self.assertFalse(clinical_approval_required("http://127.0.0.1:8000", {}))
        self.assertTrue(clinical_approval_required("http://localhost:8000", {"RAFIQ_CLINICAL_APPROVAL": "required"}))
        self.assertTrue(clinical_approval_required("https://rafiq.example.org", {}))  # any real deployment
        self.assertTrue(clinical_approval_required("http://192.168.1.20:8000", {}))
        with self.assertRaises(ValueError):  # can not be switched off on a real deployment
            clinical_approval_required("https://rafiq.example.org", {"RAFIQ_CLINICAL_APPROVAL": "off"})
        with self.assertRaises(ValueError):
            clinical_approval_required("http://localhost:8000", {"RAFIQ_CLINICAL_APPROVAL": "maybe"})


class OidcUnitTests(unittest.TestCase):
    def test_endpoints_must_be_https(self):
        with self.assertRaises(ValueError):
            GoogleOidc("id", "secret", "http://x/cb", token_endpoint="http://evil.example/token")

    def test_from_env_uses_googles_endpoints(self):
        g = GoogleOidc.from_env("http://localhost:8000", {"RAFIQ_GOOGLE_CLIENT_ID": "abc.apps.googleusercontent.com",
                                                          "RAFIQ_GOOGLE_CLIENT_SECRET": "very-secret-value"})
        self.assertEqual((g.auth_endpoint, g.token_endpoint, g.jwks_uri, g.redirect_uri),
                         ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
                          "https://www.googleapis.com/oauth2/v3/certs", "http://localhost:8000/api/auth/google/callback"))
        self.assertNotIn("very-secret-value", repr(g))
        self.assertIsNone(GoogleOidc.from_env("http://localhost:8000", {}))

    def test_small_keys_and_garbage_signatures_fail(self):
        self.assertFalse(rsa_sha256_verify(3233, 17, b"m", b"\x00" * 2))  # toy key
        n = (1 << 2047) + 1
        self.assertFalse(rsa_sha256_verify(n, 65537, b"m", b"\x01" * 256))


class MailSettingsTests(unittest.TestCase):
    def test_smtp_settings(self):
        self.assertIsNone(SmtpConfig.from_env({}))
        c = SmtpConfig.from_env({"RAFIQ_SMTP_HOST": "smtp.example.org", "RAFIQ_MAIL_FROM": "Rafiq <r@example.org>"})
        self.assertEqual((c.port, c.security), (587, "starttls"))
        with self.assertRaises(MailError):  # never in clear text over a network
            SmtpConfig.from_env({"RAFIQ_SMTP_HOST": "smtp.example.org", "RAFIQ_SMTP_SECURITY": "none",
                                 "RAFIQ_MAIL_FROM": "r@example.org"})
        with self.assertRaises(MailError):
            SmtpConfig.from_env({"RAFIQ_SMTP_HOST": "smtp.example.org"})


class MigrationTests(unittest.TestCase):
    """A database from before email sign-in keeps every account, patient, visit and document."""

    def test_old_database_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE doctors (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL, password_hash TEXT NOT NULL, created_at REAL NOT NULL,
                    failed_logins INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE patients (id TEXT PRIMARY KEY, doctor_id INTEGER NOT NULL REFERENCES doctors(id),
                    full_name TEXT NOT NULL, file_number TEXT NOT NULL, birth_year INTEGER, sex TEXT,
                    language TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE (doctor_id, file_number));
                INSERT INTO doctors (username, display_name, password_hash, created_at) VALUES ('dr.old', 'Dr Old',
                    'scrypt$32768$00$00', 1);
                INSERT INTO patients VALUES ('pt_0000000000000001', 1, 'Synthetic', 'F-1', 1970, NULL, 'ar', 1);
            """)
            db.commit()
            db.close()
            store = Store(path)
            store.run("INSERT INTO visits (id, doctor_id, created_at, updated_at, phase, session_key, "
                      "settings) VALUES ('vs_0000000000000001', 1, 1, 1, 'new', 'k', '{}')")
            store.run("INSERT INTO documents (visit_id, kind, sha256, body, approved_by, created_at) VALUES "
                      "('vs_0000000000000001', 'transcript', 'h', 'b', 'dr.old', 1)")
            Store(path)  # opening again changes nothing
            old = store.one("SELECT * FROM doctors WHERE username = 'dr.old'")
            self.assertEqual((old["display_name"], old["password_hash"], old["clinician_approved"], old["email"]),
                             ("Dr Old", "scrypt$32768$00$00", 1, None))  # access kept; email set by the admin
            self.assertIsNone(store.one("SELECT name FROM sqlite_master WHERE name = 'patients'"))  # legacy table removed
            self.assertEqual(store.one("SELECT COUNT(*) AS n FROM visits")["n"], 1)
            self.assertEqual(store.one("SELECT COUNT(*) AS n FROM documents")["n"], 1)
            store.run("INSERT INTO doctors (username, display_name, password_hash, created_at, email) VALUES "
                      "('dr-new', 'Dr New', '', ?, 'new@clinic.test')", time.time())
            self.assertEqual(store.one("SELECT clinician_approved FROM doctors WHERE username = 'dr-new'")
                             ["clinician_approved"], 0)
            with self.assertRaises(sqlite3.IntegrityError):  # one account per address
                store.run("INSERT INTO doctors (username, display_name, password_hash, created_at, email) VALUES "
                          "('dr-dup', 'Dr Dup', '', 1, 'new@clinic.test')")


class PatientRemovalMigrationTests(unittest.TestCase):
    """A database with the legacy `patients` table and visits.patient_id: both are removed; every account, visit,
    attempt, document, account event and token is kept; a backup is taken first; the checks pass."""

    def legacy_database(self, path: Path) -> None:
        Store(path)  # current tables
        db = sqlite3.connect(path)
        db.executescript("""
            PRAGMA foreign_keys = OFF;
            CREATE TABLE patients (id TEXT PRIMARY KEY, doctor_id INTEGER NOT NULL REFERENCES doctors(id),
                full_name TEXT NOT NULL, file_number TEXT NOT NULL, birth_year INTEGER, sex TEXT,
                language TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE (doctor_id, file_number));
            DROP TABLE visits;
            CREATE TABLE visits (id TEXT PRIMARY KEY, doctor_id INTEGER NOT NULL REFERENCES doctors(id),
                patient_id TEXT NOT NULL REFERENCES patients(id), created_at REAL NOT NULL, updated_at REAL NOT NULL,
                phase TEXT NOT NULL, encounter_id TEXT, session_key TEXT NOT NULL, settings TEXT NOT NULL,
                source_kind TEXT, error TEXT, review TEXT, orchestrator TEXT, timing TEXT);
            CREATE INDEX idx_visits_patient ON visits (patient_id, created_at);
            INSERT INTO doctors (username, display_name, password_hash, created_at) VALUES ('dr-old', 'Dr Old', '', 1);
            INSERT INTO patients VALUES ('pt_0000000000000001', 1, 'Zzsynthetic Qqpatient', 'F-1', 1970, NULL, 'ar', 1);
            INSERT INTO visits VALUES ('vis_0000000000000001', 1, 'pt_0000000000000001', 1, 2, 'handed_off',
                'enc-1', 'k', '{"language": "ar"}', 'upload', NULL, '{"r": 1}', '{"state": "completed"}', '{"t": 3}');
            INSERT INTO visit_encounters VALUES ('vis_0000000000000001', 'enc-1');
            INSERT INTO documents (visit_id, kind, sha256, body, approved_by, created_at)
                VALUES ('vis_0000000000000001', 'transcript', 'h', 'b', 'dr-old', 1);
            INSERT INTO auth_events (ts, doctor_id, event, method) VALUES (1, 1, 'signed_in', 'password');
        """)
        db.commit()
        db.close()

    def test_patients_and_the_link_are_removed_and_everything_else_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.db"
            self.legacy_database(path)
            store = Store(path)  # migrates
            self.assertIsNone(store.one("SELECT name FROM sqlite_master WHERE name = 'patients'"))
            self.assertNotIn("patient_id", [r["name"] for r in store.all("PRAGMA table_info(visits)")])
            self.assertIsNone(store.one("SELECT name FROM sqlite_master WHERE name = 'idx_visits_patient'"))
            row = store.one("SELECT * FROM visits WHERE id = 'vis_0000000000000001'")
            self.assertEqual({k: row[k] for k in ("doctor_id", "phase", "encounter_id", "settings", "source_kind",
                                                  "review", "orchestrator", "timing")},
                             {"doctor_id": 1, "phase": "handed_off", "encounter_id": "enc-1",
                              "settings": '{"language": "ar"}', "source_kind": "upload", "review": '{"r": 1}',
                              "orchestrator": '{"state": "completed"}', "timing": '{"t": 3}'})
            for table, n in (("doctors", 1), ("visit_encounters", 1), ("documents", 1), ("auth_events", 1)):
                self.assertEqual(store.one(f"SELECT COUNT(*) AS n FROM {table}")["n"], n, table)
            self.assertEqual(store.all("PRAGMA foreign_key_check"), [])
            self.assertEqual(store.one("PRAGMA integrity_check")["integrity_check"], "ok")
            self.assertNotIn(b"Zzsynthetic", path.read_bytes())  # not left in free pages (VACUUM)
            backups = list(Path(tmp).glob("app.before_patient_removal-*.db"))
            self.assertEqual(len(backups), 1)
            self.assertIn(b"Zzsynthetic", backups[0].read_bytes())  # the backup is the way back
            store.run("INSERT INTO visits (id, doctor_id, created_at, updated_at, phase, session_key, settings) "
                      "VALUES ('vis_0000000000000002', 1, 3, 3, 'new', 'k2', '{}')")
            Store(path)  # a second start changes nothing and takes no second backup
            self.assertEqual(len(list(Path(tmp).glob("app.before_patient_removal-*.db"))), 1)
            self.assertEqual(store.one("SELECT COUNT(*) AS n FROM visits")["n"], 2)

    def test_a_failed_check_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.db"
            self.legacy_database(path)
            db = sqlite3.connect(path)
            db.execute("INSERT INTO documents (visit_id, kind, sha256, body, approved_by, created_at) VALUES "
                       "('vis_does_not_exist', 'note', 'h', 'b', 'x', 1)")  # a broken foreign key
            db.commit()
            db.close()
            with self.assertRaises(sqlite3.DatabaseError):
                Store(path)
            db = sqlite3.connect(path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM patients").fetchone()[0], 1)  # rolled back
            self.assertEqual(db.execute("SELECT COUNT(*) FROM visits").fetchone()[0], 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
