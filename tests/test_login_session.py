"""Tests for ui.login: sign-in, idle expiry, tampered sessions, sign-out and audit behaviour."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.audit_log import AuditLog, AuditLogError
from core.auth import DoctorRegistry, Principal, hash_password
from core.orchestrator import Encounter, State
from ui import layout, login
from ui.login import AUTH_STREAM, KEY_AUTH, KEY_NOTICE

PW = "correct horse battery"
SECRET_ID = "SECRET-DOCTOR-ID"


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class FlakyAudit:
    """Wraps an AuditLog and fails for chosen events."""

    def __init__(self, inner: AuditLog, fail_on: set[str]):
        self.inner, self.fail_on = inner, fail_on

    def record(self, eid, stage, event, **kwargs):
        if event in self.fail_on:
            raise AuditLogError("disk full")
        return self.inner.record(eid, stage, event, **kwargs)


class LoginTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = AuditLog(Path(tmp.name) / "audit.db")
        self.clock = Clock()
        self.registry = DoctorRegistry({"dr_levi": hash_password(PW, n=2**10)}, secret=b"s" * 32, clock=self.clock, max_failures=3, lockout_seconds=60)
        self.state: dict = {}

    def login(self, doctor_id="dr_levi", password=PW, audit=None):
        return login.attempt_login(self.state, self.registry, audit or self.audit, doctor_id, password, clock=self.clock)

    def events(self):
        return [(e.event_type, e.actor) for e in self.audit.events(AUTH_STREAM)]

    def audit_text(self):
        return json.dumps([e.details for e in self.audit.events(AUTH_STREAM)], ensure_ascii=False)


class AttemptLoginTests(LoginTestCase):
    def test_success_creates_a_verifiable_session_and_audit_record(self):
        result = self.login()
        self.assertEqual((result.ok, result.reason), (True, None))
        principal = self.state[KEY_AUTH]["principal"]
        self.assertTrue(self.registry.verify(principal))
        self.assertEqual(self.events(), [("login_succeeded", "dr_levi")])
        self.assertNotIn(PW, repr(self.state))

    def test_login_clears_leftovers_from_an_earlier_session(self):
        self.state[layout.KEY_ENCOUNTER] = Encounter("enc_001", State.NOTE_APPROVED)
        self.login()
        self.assertIsNone(self.state[layout.KEY_ENCOUNTER])

    def test_failures_all_look_the_same_and_leak_nothing(self):
        cases = [("dr_levi", "wrong password!!"), (SECRET_ID, PW), (None, PW), ("dr_levi", None), ("", PW),
                 ("x" * 65, PW), ("dr_levi", "p" * 1000), (5, 5), ([], {})]
        for doctor_id, password in cases:
            with self.subTest((str(doctor_id)[:10], str(password)[:10])):
                result = self.login(doctor_id, password)
                self.assertEqual((result.ok, result.reason), (False, "invalid_credentials"))
                self.assertNotIn(KEY_AUTH, self.state)
                self.registry._failures.clear()  # keep the lockout out of this test
        text = self.audit_text()
        self.assertNotIn(SECRET_ID, text)
        self.assertNotIn("wrong password", text)
        self.assertTrue(all(name == "login_failed" for name, _ in self.events()))

    def test_lockout_is_reported_and_audited(self):
        for _ in range(3):
            self.login(password="wrong password!!")
        result = self.login()  # correct password, but locked
        self.assertEqual((result.ok, result.reason), (False, "locked"))
        self.assertEqual(self.events()[-1][0], "login_locked")
        self.clock.now += 61
        self.assertTrue(self.login().ok)

    def test_no_audit_record_means_no_session(self):
        result = self.login(audit=FlakyAudit(self.audit, {"login_succeeded"}))
        self.assertEqual((result.ok, result.reason), (False, "service_unavailable"))
        self.assertNotIn(KEY_AUTH, self.state)

    def test_audit_outage_never_turns_a_failure_into_an_error_or_a_success(self):
        flaky = FlakyAudit(self.audit, {"login_failed", "login_locked"})
        self.assertEqual(self.login(password="wrong password!!", audit=flaky).reason, "invalid_credentials")
        for _ in range(3):
            self.login(password="wrong password!!", audit=flaky)
        self.assertEqual(self.login(audit=flaky).reason, "locked")


class CurrentPrincipalTests(LoginTestCase):
    def current(self):
        return login.current_principal(self.state, self.registry, self.audit, clock=self.clock)

    def test_no_session(self):
        self.assertIsNone(self.current())

    def test_valid_session_refreshes_activity(self):
        self.login()
        self.clock.now += 600
        principal = self.current()
        self.assertEqual(principal.doctor_id, "dr_levi")
        self.assertEqual(self.state[KEY_AUTH]["last_seen"], self.clock.now)
        self.clock.now += 1700  # would be idle since login, but activity was refreshed
        self.assertIsNotNone(self.current())

    def test_idle_session_expires_and_clears_patient_data(self):
        self.login()
        self.state[layout.KEY_ENCOUNTER] = Encounter("enc_001", State.NOTE_APPROVED)
        self.clock.now += login.IDLE_TIMEOUT_SECONDS + 1
        self.assertIsNone(self.current())
        self.assertEqual((KEY_AUTH in self.state, self.state[layout.KEY_ENCOUNTER], self.state[KEY_NOTICE]), (False, None, "expired"))
        self.assertEqual(self.events()[-1], ("session_expired", "dr_levi"))

    def test_revoked_or_expired_tokens_end_the_session(self):
        self.login()
        self.registry.revoke("dr_levi")
        self.assertIsNone(self.current())
        self.assertEqual(self.events()[-1][0], "session_expired")

        self.setUp()
        self.login()
        self.clock.now += 9 * 3600  # past the token lifetime (and idle limit)
        self.assertIsNone(self.current())

    def test_tampered_session_values_are_rejected(self):
        principal = self.registry.authenticate("dr_levi", PW)
        forged = Principal("dr_levi", principal.expires_at, "0" * 64)
        bad_entries = ["dr_levi", 5, ["principal"], {}, {"principal": "dr_levi", "last_seen": self.clock.now},
                       {"principal": principal, "last_seen": "now"}, {"principal": principal, "last_seen": True},
                       {"principal": principal}, {"principal": forged, "last_seen": self.clock.now}]
        for entry in bad_entries:
            with self.subTest(repr(entry)[:40]):
                self.state[KEY_AUTH] = entry
                self.state[layout.KEY_ENCOUNTER] = Encounter("enc_001")
                self.assertIsNone(self.current())
                self.assertNotIn(KEY_AUTH, self.state)
                self.assertIsNone(self.state[layout.KEY_ENCOUNTER])


class LogoutTests(LoginTestCase):
    def test_logout_clears_everything_and_is_audited(self):
        self.login()
        self.state[layout.KEY_ENCOUNTER] = Encounter("enc_001", State.REFERRAL_READY)
        login.logout(self.state, self.audit)
        self.assertEqual((KEY_AUTH in self.state, self.state[layout.KEY_ENCOUNTER]), (False, None))
        self.assertEqual(self.events()[-1], ("logout", "dr_levi"))

    def test_logout_without_a_session_is_safe(self):
        login.logout(self.state, self.audit)
        login.logout(self.state, FlakyAudit(self.audit, {"logout"}))
        self.assertNotIn(KEY_AUTH, self.state)

    def test_signing_in_again_after_logout_works(self):
        self.login()
        login.logout(self.state, self.audit)
        self.assertTrue(self.login().ok)


class SessionInitIntegrationTests(LoginTestCase):
    def test_page_is_reset_after_expiry(self):
        self.login()
        layout.init_session(self.state)
        self.state[layout.KEY_ENCOUNTER] = Encounter("enc_001", State.NOTE_APPROVED)
        self.state[layout.KEY_PAGE] = "referral"
        self.clock.now += login.IDLE_TIMEOUT_SECONDS + 1
        login.current_principal(self.state, self.registry, self.audit, clock=self.clock)
        layout.init_session(self.state)
        self.assertEqual((self.state[layout.KEY_PAGE], self.state[layout.KEY_ENCOUNTER]), ("transcript", None))


if __name__ == "__main__":
    unittest.main()
