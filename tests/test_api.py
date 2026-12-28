"""HTTP API (api/): accounts, access control, input checks and the visit workflow through the real modules.

Whisper is replaced by its stored output for visit_002 in the workflow tests (no model is loaded here); everything
after it is real: audio validation, guardrails, review rules, ReviewFlow, the orchestrator with the team's
documentation agent, the audit log. The real end-to-end run with Whisper is tests/e2e_react/ (browser).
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
from api import main as api_main  # noqa: E402
from api.store import Store  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402

PASSWORD = "synthetic pass 2026"


class ApiCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "audio").mkdir()
        for p in (mock.patch.object(rf, "model_available", return_value=True),
                  mock.patch.dict(os.environ, {"RAFIQ_AUDIO_ROOT": str(self.tmp / "audio")})):
            p.start()
            self.addCleanup(p.stop)
        self.services = api_main.Services(store=Store(self.tmp / "app.db"), audit=AuditLog(self.tmp / "audit.db"),
                                          root=self.tmp / "audio", engine_factory=fake_engine_factory())
        self.app = api_main.create_app(self.services, serve_frontend=False)

    def client(self, username="dr.amal", name="Dr Amal") -> tuple[TestClient, dict]:
        c = TestClient(self.app)
        r = c.post("/api/auth/register", json={"username": username, "display_name": name, "password": PASSWORD})
        self.assertEqual(r.status_code, 201, r.text)
        headers = {"X-Rafiq-CSRF": r.json()["csrf"], "X-Rafiq-Lang": "en"}
        return c, headers

    def patient(self, c, h, file_number="F-1", name="Synthetic Patient") -> str:
        r = c.post("/api/patients", json={"full_name": name, "file_number": file_number, "birth_year": 1970}, headers=h)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]


class AccountTests(ApiCase):
    def test_register_login_logout(self):
        c, h = self.client()
        self.assertEqual(c.get("/api/auth/me").json()["doctor"]["username"], "dr.amal")
        self.assertEqual(c.post("/api/auth/logout", headers=h).status_code, 200)
        self.assertEqual(c.get("/api/auth/me").status_code, 401)
        r = c.post("/api/auth/login", json={"username": "dr.amal", "password": PASSWORD})
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)

    def test_password_is_hashed_and_rules_hold(self):
        c, _ = self.client()
        row = self.services.store.one("SELECT password_hash FROM doctors WHERE username = 'dr.amal'")
        self.assertNotIn(PASSWORD, row["password_hash"])
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        for body, code in ((dict(username="dr.amal", display_name="X Y", password=PASSWORD), "username_taken"),
                           (dict(username="Bad Name!", display_name="X Y", password=PASSWORD), "username_invalid"),
                           (dict(username="dr.new", display_name="X Y", password="short"), "password_length"),
                           (dict(username="dr.new", display_name="X Y", password="aaaaaaaaaaaa"), "password_weak")):
            r = TestClient(self.app).post("/api/auth/register", json=body)
            self.assertEqual(r.json()["error"], code)

    def test_wrong_passwords_lock_the_account(self):
        self.client()
        c = TestClient(self.app)
        for _ in range(5):
            self.assertEqual(c.post("/api/auth/login", json={"username": "dr.amal", "password": "wrong one 123"}).json()["error"],
                             "login_failed")
        r = c.post("/api/auth/login", json={"username": "dr.amal", "password": PASSWORD})
        self.assertEqual(r.json()["error"], "account_locked")
        self.assertEqual(c.post("/api/auth/login", json={"username": "nobody", "password": "x"}).json()["error"],
                         "login_failed")  # the same answer for an unknown name

    def test_registration_code(self):
        self.services.registration_code = "clinic-code"
        body = {"username": "dr.b", "display_name": "Dr B", "password": PASSWORD}
        self.assertEqual(TestClient(self.app).post("/api/auth/register", json=body).status_code, 403)
        self.assertEqual(TestClient(self.app).post("/api/auth/register",
                                                   json={**body, "registration_code": "clinic-code"}).status_code, 201)

    def test_everything_needs_a_session_and_changes_need_the_csrf_header(self):
        anon = TestClient(self.app)
        for method, url in (("post", "/api/patients/search"), ("get", "/api/visits"), ("get", "/api/audit"),
                            ("get", "/api/samples"), ("post", "/api/visits")):
            self.assertEqual(anon.request(method.upper(), url, json={}).status_code, 401, url)
        c, h = self.client()
        r = c.post("/api/patients", json={"full_name": "A B", "file_number": "1"})
        self.assertEqual((r.status_code, r.json()["error"]), (403, "csrf"))
        r = c.post("/api/patients", json={"full_name": "A B", "file_number": "1"}, headers={"X-Rafiq-CSRF": "forged"})
        self.assertEqual(r.status_code, 403)

    def test_security_headers_and_no_input_echo(self):
        c, h = self.client()
        r = c.post("/api/patients", json={"full_name": "<script>alert(1)</script>", "file_number": "1"}, headers=h)
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("script", r.text)
        r = c.post("/api/patients", json={"full_name": "Ok Name", "file_number": "../../etc"}, headers=h)
        self.assertEqual(r.status_code, 422)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["cache-control"], "no-store")


class AccessTests(ApiCase):
    def test_a_doctor_sees_only_their_own_records(self):
        a, ha = self.client("dr.a", "Dr A")
        b, hb = self.client("dr.b", "Dr B")
        pid = self.patient(a, ha, name="Only For A")
        vid = a.post("/api/visits", json={"patient_id": pid}, headers=ha).json()["visit"]["id"]
        self.assertEqual(b.post("/api/patients/search", json={"query": "Only"}, headers=hb).json()["patients"], [])
        for method, url in (("get", f"/api/patients/{pid}"), ("get", f"/api/visits/{vid}"),
                            ("post", f"/api/visits/{vid}/consent"), ("get", f"/api/visits/{vid}/audio"),
                            ("get", f"/api/audit?visit_id={vid}")):
            r = b.request(method.upper(), url, json={"source": "upload"}, headers=hb)
            self.assertEqual(r.status_code, 404, url)
        r = b.post("/api/visits", json={"patient_id": pid}, headers=hb)
        self.assertEqual(r.status_code, 404)

    def test_search_is_literal(self):
        c, h = self.client()
        self.patient(c, h, "F-1", "Maya Haddad")
        self.patient(c, h, "F-2", "Omar Saleh")
        found = lambda q: [p["full_name"] for p in c.post("/api/patients/search", json={"query": q}, headers=h).json()["patients"]]  # noqa: E731
        self.assertEqual(found("maya"), ["Maya Haddad"])
        self.assertEqual(found("%"), [])
        self.assertEqual(found("' OR 1=1 --"), [])
        self.assertEqual(sorted(found("")), ["Maya Haddad", "Omar Saleh"])
        self.assertEqual(c.post("/api/patients", json={"full_name": "Other", "file_number": "F-1"}, headers=h).json()["error"],
                         "file_number_taken")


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
        pid = self.patient(c, h)
        vid = c.post("/api/visits", json={"patient_id": pid, "language": "ar"}, headers=h).json()["visit"]["id"]
        return c, h, vid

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
        r = c.put(f"/api/visits/{vid}/audio", content=audio, headers={**h, "X-File-Name": "visit.wav"})
        self.assertTrue(r.json()["visit"]["staged"])
        self.assertEqual(c.get(f"/api/visits/{vid}/audio?which=staged", headers=h).content, audio)
        r = c.post(f"/api/visits/{vid}/start", json={"language": "ar"}, headers=h)
        self.assertIsNone(r.json()["feedback"], r.json())
        view = self.wait(c, h, vid)
        self.assertEqual(view["phase"], "review", view.get("error"))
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
