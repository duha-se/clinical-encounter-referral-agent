"""HTTP API (api/): accounts, access control, input checks and the visit workflow through the real modules.

Whisper is replaced by its stored output for visit_002 in the workflow tests (no model is loaded here); everything
after it is real: audio validation, guardrails, review rules, ReviewFlow, the orchestrator with the team's
documentation agent, the audit log. The real end-to-end run with Whisper is tests/e2e_react/ (browser).

Accounts go through the real paths: verification emails are sent with smtplib over SMTP to tests/smtp_sink.py and
the link is read from the delivered message; clinical access is granted with the real admin command. Google sign-in
is tested in tests/test_auth.py.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "transcription"), str(ROOT)]

from fastapi.testclient import TestClient  # noqa: E402

import review_flow as rf  # noqa: E402
from api import admin  # noqa: E402
from api import main as api_main  # noqa: E402
from api.mailer import Mailer, SmtpConfig  # noqa: E402
from api.store import Store  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.smtp_sink import SmtpSink  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402

PASSWORD = "synthetic pass 2026"
ANON = {"X-Rafiq-CSRF": "-"}  # what the web client sends before it has a session


class ApiCase(unittest.TestCase):
    google = None  # tests/test_auth.py sets a local OpenID provider
    clinical_approval = None  # None: the policy for http://testserver (not this computer) = approval required

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "audio").mkdir()
        for p in (mock.patch.object(rf, "model_available", return_value=True),
                  mock.patch.dict(os.environ, {"RAFIQ_AUDIO_ROOT": str(self.tmp / "audio"),
                                               "RAFIQ_APP_DB": str(self.tmp / "app.db")})):
            p.start()
            self.addCleanup(p.stop)
        self.sink = SmtpSink().start()
        self.addCleanup(self.sink.stop)
        mailer = Mailer(SmtpConfig("127.0.0.1", self.sink.port, "none", None, None, "Rafiq <no-reply@rafiq.test>"))
        self.services = api_main.Services(store=Store(self.tmp / "app.db"), audit=AuditLog(self.tmp / "audit.db"),
                                          root=self.tmp / "audio", engine_factory=fake_engine_factory(),
                                          mailer=mailer, public_url="http://testserver",
                                          google=self.google.config("http://testserver/api/auth/google/callback")
                                          if self.google else None, clinical_approval=self.clinical_approval)
        self.app = api_main.create_app(self.services, serve_frontend=False)

    # ------------------------------------------------------------ account helpers (all through the real routes)
    def register(self, email="amal@clinic.test", name="Dr Amal", password=PASSWORD, c=None) -> TestClient:
        c = c or TestClient(self.app)
        r = c.post("/api/auth/register", json={"full_name": name, "email": email, "password": password,
                                               "password_confirm": password}, headers=ANON)
        self.assertEqual(r.status_code, 202, r.text)
        return c

    def verify(self, email: str, count: int = 1) -> None:
        token = SmtpSink.link(self.sink.wait_for(email, count)[-1], "verify")
        r = TestClient(self.app).post("/api/auth/verify-email", json={"token": token}, headers=ANON)
        self.assertEqual(r.status_code, 200, r.text)

    def approve(self, email: str) -> None:
        with mock.patch("sys.stdout"):
            self.assertEqual(admin.main(["approve", email]), 0)

    def login(self, email="amal@clinic.test", password=PASSWORD, c=None) -> tuple[TestClient, dict]:
        c = c or TestClient(self.app)
        r = c.post("/api/auth/login", json={"email": email, "password": password}, headers=ANON)
        self.assertEqual(r.status_code, 200, r.text)
        return c, {"X-Rafiq-CSRF": r.json()["csrf"], "X-Rafiq-Lang": "en"}

    def client(self, email="amal@clinic.test", name="Dr Amal") -> tuple[TestClient, dict]:
        """A verified doctor with clinical access, signed in."""
        self.register(email, name)
        self.verify(email)
        self.approve(email)
        return self.login(email)

    def visit(self, c, h, language="ar") -> str:
        """A new encounter: no patient is registered or chosen."""
        r = c.post("/api/visits", json={"language": language}, headers=h)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["visit"]["id"]


class AccountTests(ApiCase):
    def test_register_verify_login_logout(self):
        c, h = self.client()
        me = c.get("/api/auth/me").json()["doctor"]
        self.assertEqual((me["email"], me["email_verified"], me["clinician_approved"]), ("amal@clinic.test", True, True))
        self.assertRegex(me["username"], r"^dr-[0-9a-f]{10}$")  # the clinician id in the audit log, not the email
        self.assertEqual(c.post("/api/auth/logout", headers=h).status_code, 200)
        self.assertEqual(c.get("/api/auth/me").status_code, 401)
        r = c.post("/api/auth/login", json={"email": "Amal@Clinic.test ", "password": PASSWORD}, headers=ANON)
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)

    def test_registration_does_not_sign_in_and_needs_the_email_link(self):
        c = self.register()
        self.assertEqual(c.get("/api/auth/me").status_code, 401)
        r = c.post("/api/auth/login", json={"email": "amal@clinic.test", "password": PASSWORD}, headers=ANON)
        self.assertEqual((r.status_code, r.json()["error"]), (403, "email_not_verified"))
        r = c.post("/api/auth/login", json={"email": "amal@clinic.test", "password": "wrong pass 2026"}, headers=ANON)
        self.assertEqual(r.json()["error"], "login_failed")  # the unverified state is only told to the password holder
        mail = self.sink.wait_for("amal@clinic.test")[0]
        self.assertIn("http://testserver/#/verify/", mail["body"])
        self.assertTrue(mail["body"].startswith("For the Rafiq account amal@clinic.test"))  # named in the preview line
        self.assertNotIn(PASSWORD, mail["raw"].decode("utf-8", "replace"))
        token = SmtpSink.link(mail, "verify")
        anon = TestClient(self.app)
        r = anon.post("/api/auth/verify-email", json={"token": token}, headers=ANON)
        self.assertEqual((r.status_code, r.json()), (200, {"status": "verified", "email": "amal@clinic.test"}))
        r = anon.post("/api/auth/verify-email", json={"token": token}, headers=ANON)
        self.assertEqual((r.status_code, r.json()["error"]), (400, "link_invalid"))  # single use
        self.login()

    def test_verification_link_expires_and_can_be_sent_again(self):
        self.register()
        old = SmtpSink.link(self.sink.wait_for("amal@clinic.test")[0], "verify")
        self.services.store.run("UPDATE auth_tokens SET expires_at = ?", time.time() - 1)
        r = TestClient(self.app).post("/api/auth/verify-email", json={"token": old}, headers=ANON)
        self.assertEqual(r.json()["error"], "link_expired")
        r = TestClient(self.app).post("/api/auth/resend-verification", json={"email": "amal@clinic.test"}, headers=ANON)
        self.assertEqual(r.status_code, 202)
        self.verify("amal@clinic.test", count=2)
        r = TestClient(self.app).post("/api/auth/verify-email", json={"token": old}, headers=ANON)
        self.assertEqual(r.json()["error"], "link_invalid")

    def test_password_is_hashed_and_rules_hold(self):
        self.client()
        row = self.services.store.one("SELECT password_hash FROM doctors WHERE email = 'amal@clinic.test'")
        self.assertNotIn(PASSWORD, row["password_hash"])
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        base = dict(full_name="Dr New", email="new@clinic.test", password=PASSWORD, password_confirm=PASSWORD)
        for change, code in ((dict(email="not an email"), "email_invalid"),
                             (dict(email="a@b.c\r\nBcc: x@y.z"), "email_invalid"),
                             (dict(full_name="X"), "display_name_invalid"),
                             (dict(password="short", password_confirm="short"), "password_length"),
                             (dict(password="aaaaaaaaaaaa", password_confirm="aaaaaaaaaaaa"), "password_weak"),
                             (dict(password="new@clinic.test", password_confirm="new@clinic.test"), "password_weak"),
                             (dict(password_confirm="something else"), "password_mismatch")):
            r = TestClient(self.app).post("/api/auth/register", json={**base, **change}, headers=ANON)
            self.assertEqual(r.json()["error"], code, change)
        self.assertIsNone(self.services.store.one("SELECT id FROM doctors WHERE email = 'new@clinic.test'"))

    def test_a_second_registration_for_an_address_creates_nothing_and_reveals_nothing(self):
        self.client()
        before = self.services.store.one("SELECT * FROM doctors WHERE email = 'amal@clinic.test'")
        r = TestClient(self.app).post("/api/auth/register", json={
            "full_name": "Someone Else", "email": "AMAL@clinic.test", "password": "another pass 2026",
            "password_confirm": "another pass 2026"}, headers=ANON)
        self.assertEqual((r.status_code, r.json()), (202, {"status": "check_email"}))  # same answer as a new address
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM doctors")["n"], 1)
        after = self.services.store.one("SELECT * FROM doctors WHERE email = 'amal@clinic.test'")
        self.assertEqual(before, after)  # name and password unchanged
        notice = self.sink.wait_for("amal@clinic.test", 2)[-1]
        self.assertIn("#/forgot", notice["body"])  # the owner is told; no verification link for the new person
        self.assertNotIn("#/verify/", notice["body"])
        self.login(password=PASSWORD)

    def test_password_reset_by_email(self):
        c, h = self.client()
        unknown = TestClient(self.app).post("/api/auth/forgot-password", json={"email": "nobody@clinic.test"}, headers=ANON)
        known = TestClient(self.app).post("/api/auth/forgot-password", json={"email": "amal@clinic.test"}, headers=ANON)
        self.assertEqual((unknown.status_code, unknown.json()), (known.status_code, known.json()))
        token = SmtpSink.link(self.sink.wait_for("amal@clinic.test", 2)[-1], "reset")
        time.sleep(0.3)
        self.assertEqual([m for m in self.sink.messages if "nobody@clinic.test" in m["to"]], [])
        anon = TestClient(self.app)
        r = anon.post("/api/auth/reset-password", json={"token": token, "password": "aaaaaaaaaaaa",
                                                        "password_confirm": "aaaaaaaaaaaa"}, headers=ANON)
        self.assertEqual(r.json()["error"], "password_weak")  # the link still works after a refused choice
        new = "a new synthetic pass 77"
        r = anon.post("/api/auth/reset-password", json={"token": token, "password": new, "password_confirm": new},
                      headers=ANON)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c.get("/api/auth/me").status_code, 401)  # every session of the account ended
        r = anon.post("/api/auth/login", json={"email": "amal@clinic.test", "password": PASSWORD}, headers=ANON)
        self.assertEqual(r.json()["error"], "login_failed")
        self.login(password=new)
        r = anon.post("/api/auth/reset-password", json={"token": token, "password": "third pass 2026 x",
                                                        "password_confirm": "third pass 2026 x"}, headers=ANON)
        self.assertEqual(r.json()["error"], "link_invalid")  # single use

    def test_signing_in_does_not_grant_clinical_access(self):
        self.register()
        self.verify("amal@clinic.test")
        c, h = self.login()
        self.assertFalse(c.get("/api/auth/me").json()["doctor"]["clinician_approved"])
        for method, url in (("post", "/api/visits"), ("get", "/api/visits"), ("get", "/api/audit"),
                            ("get", "/api/samples")):
            r = c.request(method.upper(), url, json={"language": "ar"}, headers=h)
            self.assertEqual((r.status_code, r.json()["error"]), (403, "clinician_not_approved"), url)
        self.approve("amal@clinic.test")
        self.assertEqual(c.post("/api/visits", json={}, headers=h).status_code, 201)
        with mock.patch("sys.stdout"):
            self.assertEqual(admin.main(["revoke", "amal@clinic.test"]), 0)
        self.assertEqual(c.get("/api/visits").status_code, 401)  # revoking also ends the sessions
        events = [r["event"] for r in self.services.store.all("SELECT event FROM auth_events ORDER BY id")]
        self.assertEqual(events, ["account_created", "email_verified", "signed_in", "clinician_approved",
                                  "clinician_access_revoked"])

    def test_auth_events_hold_no_personal_data_and_are_append_only(self):
        self.client()
        text = repr(self.services.store.all("SELECT * FROM auth_events"))
        self.assertNotIn("amal@clinic.test", text)
        self.assertNotIn(PASSWORD, text)
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            self.services.store.run("DELETE FROM auth_events")

    def test_wrong_passwords_lock_the_account(self):
        self.client()
        c = TestClient(self.app)
        for _ in range(5):
            self.assertEqual(c.post("/api/auth/login", json={"email": "amal@clinic.test", "password": "wrong one 123"},
                                    headers=ANON).json()["error"], "login_failed")
        r = c.post("/api/auth/login", json={"email": "amal@clinic.test", "password": PASSWORD}, headers=ANON)
        self.assertEqual(r.json()["error"], "account_locked")
        self.assertEqual(c.post("/api/auth/login", json={"email": "nobody@clinic.test", "password": "x"},
                                headers=ANON).json()["error"], "login_failed")  # the same answer for an unknown address

    def test_registration_code(self):
        self.services.registration_code = "clinic-code"
        body = {"full_name": "Dr B", "email": "b@clinic.test", "password": PASSWORD, "password_confirm": PASSWORD}
        self.assertEqual(TestClient(self.app).post("/api/auth/register", json=body, headers=ANON).status_code, 403)
        self.assertEqual(TestClient(self.app).post("/api/auth/register", json={**body, "registration_code": "clinic-code"},
                                                   headers=ANON).status_code, 202)

    def test_no_email_service_means_no_registration(self):
        self.services.mailer = Mailer(None)
        r = TestClient(self.app).post("/api/auth/register", json={
            "full_name": "Dr B", "email": "b@clinic.test", "password": PASSWORD, "password_confirm": PASSWORD},
            headers=ANON)
        self.assertEqual((r.status_code, r.json()["error"]), (503, "email_unavailable"))
        self.assertIsNone(self.services.store.one("SELECT id FROM doctors WHERE email = 'b@clinic.test'"))
        self.assertFalse(TestClient(self.app).get("/api/auth/config").json()["email_enabled"])

    def test_everything_needs_a_session_and_changes_need_the_csrf_header(self):
        anon = TestClient(self.app)
        for method, url in (("post", "/api/visits/vis_0123456789abcdef/consent"), ("get", "/api/visits"), ("get", "/api/audit"),
                            ("get", "/api/samples"), ("post", "/api/visits")):
            self.assertEqual(anon.request(method.upper(), url, json={}).status_code, 401, url)
        for url in ("/api/auth/login", "/api/auth/register", "/api/auth/forgot-password", "/api/auth/verify-email",
                    "/api/auth/reset-password", "/api/auth/resend-verification"):
            r = anon.post(url, json={"email": "amal@clinic.test", "password": PASSWORD})  # no header: cross-site form
            self.assertEqual((r.status_code, r.json()["error"]), (403, "csrf"), url)
        c, h = self.client()
        r = c.post("/api/visits", json={})
        self.assertEqual((r.status_code, r.json()["error"]), (403, "csrf"))
        r = c.post("/api/visits", json={}, headers={"X-Rafiq-CSRF": "forged"})
        self.assertEqual(r.status_code, 403)

    def test_security_headers_and_no_input_echo(self):
        c, h = self.client()
        r = c.post("/api/visits", json={"language": "<script>alert(1)</script>"}, headers=h)
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("script", r.text)
        r = c.get("/api/visits/..%2F..%2Fetc", headers=h)
        self.assertEqual(r.status_code, 404)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["cache-control"], "no-store")


class AccessTests(ApiCase):
    def test_a_doctor_sees_only_their_own_records(self):
        a, ha = self.client("a@clinic.test", "Dr A")
        b, hb = self.client("b@clinic.test", "Dr B")
        vid = self.visit(a, ha)
        a.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=ha)  # now listed for A
        self.assertEqual([x["id"] for x in a.get("/api/visits").json()["visits"]], [vid])
        self.assertEqual(b.get("/api/visits").json()["visits"], [])
        for method, url in (("get", f"/api/visits/{vid}"), ("post", f"/api/visits/{vid}/consent"),
                            ("get", f"/api/visits/{vid}/audio"), ("get", f"/api/audit?visit_id={vid}"),
                            ("post", f"/api/visits/{vid}/withdraw")):
            r = b.request(method.upper(), url, json={"source": "upload"}, headers=hb)
            self.assertEqual(r.status_code, 404, url)

    def test_no_patient_identity_is_asked_for_stored_or_returned(self):
        c, h = self.client()
        r = c.post("/api/visits", json={"language": "ar", "patient_id": "pt_0000000000000001", "full_name": "Maya Haddad",
                                        "file_number": "F-1", "birth_year": 1970}, headers=h)  # an old client
        self.assertEqual(r.status_code, 201)
        view = r.json()["visit"]
        self.assertNotIn("patient", view)
        self.assertRegex(view["label"], r"^ENC-[0-9A-F]{4}(-[0-9A-F]{4}){3}$")
        self.assertNotIn("Maya", r.text)
        row = self.services.store.one("SELECT * FROM visits WHERE id = ?", view["id"])
        self.assertNotIn("patient_id", row)  # the database has no place for a patient at all
        self.assertIsNone(self.services.store.one("SELECT name FROM sqlite_master WHERE name = 'patients'"))
        for url in ("/api/patients", "/api/patients/search"):  # the patient routes are gone
            self.assertIn(c.post(url, json={"full_name": "X Y", "file_number": "1"}, headers=h).status_code, (404, 405))

    def test_new_visit_reuses_an_untouched_one(self):
        c, h = self.client()
        first = self.visit(c, h)
        self.assertEqual(self.visit(c, h, "he"), first)  # opening "New visit" again: no empty visit left behind
        self.assertEqual(c.get(f"/api/visits/{first}").json()["visit"]["settings"]["language"], "he")
        self.assertEqual(c.get("/api/visits").json()["visits"], [])  # an untouched visit is not a previous visit
        c.post(f"/api/visits/{first}/consent", json={"source": "demo"}, headers=h)
        second = self.visit(c, h)
        self.assertNotEqual(second, first)
        self.assertEqual([x["id"] for x in c.get("/api/visits").json()["visits"]], [first])


class WorkflowTests(ApiCase):
    def wait(self, c, h, vid, timeout=60):
        end = time.monotonic() + timeout
        while True:
            view = c.get(f"/api/visits/{vid}", headers=h).json()["visit"]
            if view["phase"] != "processing" or time.monotonic() > end:
                return view
            time.sleep(0.1)

    def started(self):
        require("arabic_visits")
        c, h = self.client()
        return c, h, self.visit(c, h)

    def test_nothing_before_consent(self):
        c, h, vid = self.started()
        audio = (SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes()
        r = c.put(f"/api/visits/{vid}/audio", content=audio, headers=h)
        self.assertEqual(r.json()["error"], "consent_required")
        r = c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        self.assertIn(r.status_code, (409, 422))
        self.assertEqual(self.services.audit.events(), [])

    def review_all(self, c, h, vid, view):
        for seg in view["transcript"]["segments"]:
            sp = seg["speaker"]
            if sp and seg["text"].strip() and sp["status"] not in ("confirmed", "corrected"):
                r = c.post(f"/api/visits/{vid}/review/segment_speaker",
                           json={"segment_id": seg["id"], "role": sp["proposed_role"]}, headers=h)
                self.assertIsNone(r.json()["feedback"], r.json())
            for w in seg["warnings"]:
                if w["blocking"] and w["status"] == "open":
                    r = c.post(f"/api/visits/{vid}/review/keep", json={"segment_id": seg["id"], "warning_id": w["id"]},
                               headers=h)
                    self.assertIsNone(r.json()["feedback"], r.json())
            r = c.post(f"/api/visits/{vid}/review/save", json={"segment_id": seg["id"], "text": seg["text"], "verified": True},
                       headers=h)
            self.assertIn(r.json()["feedback"]["code"], ("saved", "all_reviewed"), r.json())
        return r.json()["visit"]

    def test_upload_review_approve_and_document(self):
        c, h, vid = self.started()
        self.assertIsNone(c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h).json()["feedback"])
        self.assertEqual(c.get(f"/api/visits/{vid}", headers=h).json()["visit"]["consent"],
                         {"status": "granted", "source": "upload", "valid": True})
        audio = (SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes()
        r = c.put(f"/api/visits/{vid}/audio", content=audio, headers={**h, "X-File-Name": "Maya%20Haddad%20visit.wav"})
        self.assertTrue(r.json()["visit"]["staged"])
        self.assertEqual(c.get(f"/api/visits/{vid}/audio?which=staged", headers=h).content, audio)
        r = c.post(f"/api/visits/{vid}/start", json={"language": "ar"}, headers=h)
        self.assertIsNone(r.json()["feedback"], r.json())
        view = self.wait(c, h, vid)
        self.assertEqual(view["phase"], "review", view.get("error"))
        stored = "".join(p.read_text() for p in (self.tmp / "audio").rglob("metadata.json"))
        self.assertIn('"recording.wav"', stored)  # only the extension of the browser's file name is kept
        self.assertNotIn("Maya", stored)
        segs = view["transcript"]["segments"]
        self.assertTrue(segs and all("confidence" in s and "tokens" in s for s in segs))
        self.assertTrue(any(w["blocking"] for s in segs for w in s["warnings"]))  # real guardrail warnings
        self.assertEqual(c.get(f"/api/visits/{vid}/segments/{segs[0]['id']}/audio", headers=h).content[:4], b"RIFF")

        r = c.post(f"/api/visits/{vid}/approve-transcript", json={"attested": True}, headers=h)
        self.assertEqual(r.json()["feedback"]["code"], "approval_blocked")  # nothing reviewed yet
        self.assertIsNone(r.json()["visit"].get("encounter"))
        view = self.review_all(c, h, vid, view)
        self.assertEqual(view["blockers"], [])
        r = c.post(f"/api/visits/{vid}/approve-transcript", json={"attested": False}, headers=h)
        self.assertEqual(r.json()["feedback"]["code"], "attest_required")
        r = c.post(f"/api/visits/{vid}/approve-transcript", json={"attested": True}, headers=h)
        self.assertEqual(r.json()["feedback"]["code"], "handed_off", r.json())
        self.assertEqual(r.json()["visit"]["phase"], "transcribed")
        r = c.post(f"/api/visits/{vid}/review/save", json={"segment_id": segs[0]["id"], "text": "x", "verified": True},
                   headers=h)
        self.assertEqual(r.json()["error"], "read_only")  # the approved transcript can not change any more

        r = c.post(f"/api/visits/{vid}/draft", headers=h).json()  # the team's real documentation agent
        self.assertIn(r["visit"]["phase"], ("transcribed", "note_drafted"))
        if not r["ok"]:
            self.assertTrue(r["reasons"])  # refused safely, with a translated reason, and nothing invented
        r = c.post(f"/api/visits/{vid}/referral", headers=h)
        self.assertIn(r.status_code, (200, 501))

        events = c.get(f"/api/audit?visit_id={vid}", headers=h).json()
        names = [e["event"] for e in events["events"]]
        self.assertTrue({"consent_recorded", "transcription_started", "transcript_review_approved",
                         "transcript_created"} <= set(names))
        self.assertTrue(events["chain"]["ok"])
        self.assertEqual(self.services.store.one("SELECT COUNT(*) AS n FROM documents WHERE kind = 'transcript'")["n"], 1)

    def test_visit_survives_a_restart(self):
        c, h, vid = self.started()
        c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h)
        c.put(f"/api/visits/{vid}/audio", content=(SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes(), headers=h)
        c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        view = self.wait(c, h, vid)
        seg = view["transcript"]["segments"][0]
        c.post(f"/api/visits/{vid}/review/save", json={"segment_id": seg["id"], "text": seg["text"] + " نص", "verified": False},
               headers=h)
        self.services.visits._live.clear()  # as after a server restart
        after = c.get(f"/api/visits/{vid}", headers=h).json()["visit"]
        self.assertEqual(after["phase"], "review")
        self.assertTrue(after["transcript"]["segments"][0]["corrected"])
        self.assertTrue(after["consent"]["valid"])

    def test_conversation_review_autosaves_and_one_approval_confirms_the_conversation(self):
        """The React conversation editor: autosave, individual safety and speaker decisions, one attested approval."""
        c, h, vid = self.started()
        c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h)
        c.put(f"/api/visits/{vid}/audio", content=(SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes(), headers=h)
        c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        view = self.wait(c, h, vid)
        segs = view["transcript"]["segments"]
        review = lambda action, **body: c.post(f"/api/visits/{vid}/review/{action}", json=body, headers=h)
        approve = lambda **body: c.post(f"/api/visits/{vid}/approve-transcript", json=body, headers=h)
        self.assertNotIn("unreviewed", [b["code"] for b in view["blockers"]])  # no per-segment confirmation asked
        self.assertIn("open_required", [b["code"] for b in view["blockers"]])
        self.assertEqual(review("confirm", segment_ids=[segs[0]["id"]]).status_code, 422)  # no such step any more

        first = segs[0]
        r = review("edit", segment_id=first["id"], text=first["text"] + " نص")
        self.assertIsNone(r.json()["feedback"], r.json())  # quiet: the screen shows its own save state
        after = r.json()["visit"]["transcript"]["segments"][0]
        self.assertEqual((after["corrected"], after["reviewed"]), (True, False))
        self.assertEqual(review("edit", segment_id=first["id"]).status_code, 422)  # no text
        self.assertEqual(review("edit", segment_id="seg_9999", text="x").status_code, 422)

        self.assertEqual(approve(attested=True).json()["feedback"]["code"], "approval_blocked")  # items still open
        v = r.json()["visit"]
        for s in v["transcript"]["segments"]:  # individual decisions: safety items and speakers only
            for w in s["warnings"]:
                if w["blocking"] and w["status"] == "open":
                    self.assertIsNone(review("keep", segment_id=s["id"], warning_id=w["id"]).json()["feedback"])
        v = c.get(f"/api/visits/{vid}", headers=h).json()["visit"]
        spoken = [s["id"] for s in v["transcript"]["segments"]
                  if s["speaker"] and s["text"].strip() and s["speaker"]["status"] not in ("confirmed", "corrected")]
        if spoken:  # one request for a paragraph, one decision and one audit record per segment
            r = review("segment_speaker", segment_ids=spoken[:50], role="patient")
            self.assertIsNone(r.json()["feedback"], r.json())
            for x in spoken[50:]:
                review("segment_speaker", segment_id=x, role="patient")
        v = c.get(f"/api/visits/{vid}", headers=h).json()["visit"]
        self.assertEqual(v["blockers"], [])
        self.assertFalse(any(s["reviewed"] for s in v["transcript"]["segments"] if s["id"] != first["id"]))  # nothing auto
        version = v["transcript"]["version"]
        review("edit", segment_id=first["id"], text=first["text"] + " نص آخر")  # changed after the screen was shown
        r = approve(attested=True, version=version)
        self.assertEqual((r.status_code, r.json()["error"]), (409, "transcript_changed"))
        v = c.get(f"/api/visits/{vid}", headers=h).json()["visit"]
        self.assertEqual(approve(attested=False, version=v["transcript"]["version"]).json()["feedback"]["code"], "attest_required")
        r = approve(attested=True, version=v["transcript"]["version"])
        self.assertEqual(r.json()["feedback"]["code"], "handed_off", r.json())
        events = c.get(f"/api/audit?visit_id={vid}", headers=h).json()["events"]
        approved = [e for e in events if e["event"] == "transcript_review_approved"]
        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[0]["details"]["confirmed_by_approval"], len(segs))
        self.assertEqual(sum(e["event"] == "transcript_segment_speaker_set" for e in events), len(spoken))
        self.assertFalse(any("play" in e["event"] or "listen" in e["event"] for e in events))
        self.assertEqual(review("edit", segment_id=first["id"], text="x").json()["error"], "read_only")

    def test_withdrawal_stops_everything(self):
        c, h, vid = self.started()
        c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h)
        c.put(f"/api/visits/{vid}/audio", content=(SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes(), headers=h)
        c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        self.wait(c, h, vid)
        r = c.post(f"/api/visits/{vid}/withdraw", headers=h).json()
        self.assertEqual(r["visit"]["phase"], "withdrawn")
        self.assertEqual(c.post(f"/api/visits/{vid}/approve-transcript", json={"attested": True}, headers=h).json()["error"],
                         "read_only")
        self.assertEqual(c.get(f"/api/visits/{vid}/audio", headers=h).status_code, 403)

    def test_sample_audio_only_by_listed_id(self):
        c, h, vid = self.started()
        for bad in ("../../core/orchestrator.py", "/etc/passwd", "visit_002/../../app.py", "encounters/x"):
            self.assertEqual(c.get("/api/samples/audio", params={"id": bad}, headers=h).status_code, 404, bad)
        listed = c.get("/api/samples", headers=h).json()["samples"]
        self.assertTrue(listed and all(s["origin"] in ("synthetic_voice", "simulated_human") for s in listed))
        self.assertEqual(c.get("/api/samples/audio", params={"id": listed[0]["id"]}, headers=h).content[:4], b"RIFF")

    def test_cancel_then_start_again_with_a_new_consent(self):
        c, h, vid = self.started()
        slow = fake_engine_factory(delay=1.5)
        self.services.visits.flow.engine_factory = slow
        c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h)
        c.put(f"/api/visits/{vid}/audio", content=(SAMPLE_AUDIO / "visit_002" / "full_visit.wav").read_bytes(), headers=h)
        c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        r = c.post(f"/api/visits/{vid}/cancel", headers=h).json()["visit"]
        self.assertEqual((r["phase"], r["error"]), ("failed", ["transcription", "cancelled_by_clinician"]))
        self.assertFalse(r["consent"]["valid"])
        time.sleep(2)  # the abandoned Whisper call ends; its result is not used
        self.assertEqual(c.get(f"/api/visits/{vid}", headers=h).json()["visit"]["phase"], "failed")
        self.assertIsNone(c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h).json()["feedback"])
        events = [e["event"] for e in c.get(f"/api/audit?visit_id={vid}", headers=h).json()["events"]]
        self.assertIn("transcription_cancelled", events)

    def test_invalid_upload_is_refused_by_the_real_validation(self):
        c, h, vid = self.started()
        c.post(f"/api/visits/{vid}/consent", json={"source": "upload"}, headers=h)
        c.put(f"/api/visits/{vid}/audio", content=b"<html>not audio</html>" * 100, headers=h)
        c.post(f"/api/visits/{vid}/start", json={}, headers=h)
        view = self.wait(c, h, vid)
        self.assertEqual(view["phase"], "failed")
        self.assertTrue(view["error"])


if __name__ == "__main__":
    unittest.main()
