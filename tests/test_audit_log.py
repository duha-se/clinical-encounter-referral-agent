"""Unit tests for core.audit_log: validation, injection safety, integrity, failure modes."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.audit_log import AuditInputError, AuditLog, AuditLogError, fingerprint

FIXED = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


class AuditTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "audit.db"
        self.log = AuditLog(self.path, clock=lambda: FIXED)

    def raw(self):
        conn = sqlite3.connect(self.path)
        self.addCleanup(conn.close)
        return conn


class RecordAndReadTests(AuditTestCase):
    def test_roundtrip_with_unicode_and_timestamp(self):
        event_id = self.log.record("enc_001", "review", "segment_corrected", actor="doctor",
                                   details={"note": "ركبة", "n": 2}, source_ids=[3, 1, 3])
        (event,) = self.log.events("enc_001")
        self.assertEqual(event.id, event_id)
        self.assertEqual(event.ts, "2026-12-07T12:00:00.000000Z")
        self.assertEqual(event.details, {"note": "ركبة", "n": 2})
        self.assertEqual(event.source_ids, (1, 3))
        self.assertEqual((event.stage, event.actor), ("review", "doctor"))

    def test_filter_order_and_limit(self):
        for i in range(5):
            self.log.record("enc_a" if i % 2 == 0 else "enc_b", "orchestrator", "step_done", details={"i": i})
        self.assertEqual([e.details["i"] for e in self.log.events("enc_a")], [0, 2, 4])
        self.assertEqual(len(self.log.events()), 5)
        self.assertEqual(len(self.log.events(limit=2)), 2)

    def test_default_details_and_chain_after_many_events(self):
        for _ in range(10):
            self.log.record("enc_001", "services", "lookup_done")
        status = self.log.verify_chain()
        self.assertTrue(status.ok)
        self.assertEqual(status.checked, 10)

    def test_empty_log_is_valid(self):
        self.assertEqual((self.log.verify_chain().ok, self.log.verify_chain().checked), (True, 0))

    def test_reopening_continues_the_chain(self):
        self.log.record("enc_001", "review", "a")
        reopened = AuditLog(self.path)
        reopened.record("enc_001", "review", "b")
        self.assertEqual(reopened.verify_chain().checked, 2)

    def test_fingerprint_is_deterministic_and_order_independent(self):
        self.assertEqual(fingerprint({"a": 1, "b": 2}), fingerprint({"b": 2, "a": 1}))
        self.assertNotEqual(fingerprint({"a": 1}), fingerprint({"a": 2}))
        with self.assertRaises(AuditInputError):
            fingerprint({"a": float("nan")})


class InputValidationTests(AuditTestCase):
    def assertRejected(self, *args, **kwargs):
        with self.assertRaises(AuditInputError):
            self.log.record(*args, **kwargs)
        self.assertEqual(self.log.events(), [], "rejected input must not be stored")

    def test_bad_identifiers(self):
        for enc in ("", "../x", "enc 1", "enc_001\n", "a" * 65, None, 5, "x'; DROP TABLE audit_events;--"):
            with self.subTest(enc=enc):
                self.assertRejected(enc, "review", "ok_event")
        for stage in ("hacking", "", None):
            with self.subTest(stage=stage):
                self.assertRejected("enc_001", stage, "ok_event")
        for event in ("Bad", "1bad", "has space", "", "x" * 49):
            with self.subTest(event=event):
                self.assertRejected("enc_001", "review", event)
        for actor in ("", "a b", "dr/levi", "x" * 65):
            with self.subTest(actor=actor):
                self.assertRejected("enc_001", "review", "ok_event", actor=actor)

    def test_bad_details(self):
        for details in ([1], "text", {"x": float("nan")}, {"x": float("inf")}, {"x": object()},
                        {"x": "a" * 20_000}, {"x": "\ud800"}):
            with self.subTest(repr(details)[:30]):
                self.assertRejected("enc_001", "review", "ok_event", details=details)

    def test_bad_source_ids(self):
        for ids in ([True], [-1], ["1"], [1.5], "123", None, list(range(201))):
            with self.subTest(repr(ids)[:30]):
                self.assertRejected("enc_001", "review", "ok_event", source_ids=ids)

    def test_naive_clock_rejected(self):
        log = AuditLog(self.path, clock=lambda: datetime(2026, 12, 7))
        with self.assertRaises(AuditInputError):
            log.record("enc_001", "review", "ok_event")

    def test_bad_query_arguments(self):
        for limit in (0, -1, 10_001, True, "5"):
            with self.subTest(limit=limit), self.assertRaises(AuditInputError):
                self.log.events(limit=limit)
        with self.assertRaises(AuditInputError):
            self.log.events("bad id")

    def test_unsafe_database_paths(self):
        for bad in (":memory:", "", "   ", "file:x.db", "audit.txt", "a\x00.db"):
            with self.subTest(repr(bad)), self.assertRaises(AuditInputError):
                AuditLog(Path(self._tmp.name) / bad if bad and "\x00" not in bad and ":" not in bad else bad)


class SqlInjectionTests(AuditTestCase):
    def test_hostile_strings_are_stored_literally(self):
        payload = "'); DROP TABLE audit_events; --"
        self.log.record("enc_001", "review", "ok_event", details={"note": payload})
        self.assertEqual(self.log.events("enc_001")[0].details["note"], payload)
        self.assertTrue(self.log.verify_chain().ok)
        count = self.raw().execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        self.assertEqual(count, 1)


class IntegrityTests(AuditTestCase):
    def setUp(self):
        super().setUp()
        for i in range(4):
            self.log.record("enc_001", "review", "step_done", details={"i": i})

    def test_update_and_delete_are_blocked(self):
        conn = self.raw()
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("UPDATE audit_events SET actor='evil' WHERE id=1")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM audit_events WHERE id=1")
        self.assertTrue(self.log.verify_chain().ok)

    def test_content_tampering_is_detected(self):
        conn = self.raw()
        conn.execute("DROP TRIGGER audit_no_update")
        conn.execute("""UPDATE audit_events SET details='{"i":99}' WHERE id=2""")
        conn.commit()
        status = self.log.verify_chain()
        self.assertEqual((status.ok, status.broken_at, status.checked), (False, 2, 1))

    def test_deleted_row_is_detected(self):
        conn = self.raw()
        conn.execute("DROP TRIGGER audit_no_delete")
        conn.execute("DELETE FROM audit_events WHERE id=2")
        conn.commit()
        status = self.log.verify_chain()
        self.assertEqual((status.ok, status.broken_at), (False, 3))

    def test_rehashed_row_still_breaks_the_next_link(self):
        conn = self.raw()
        conn.execute("DROP TRIGGER audit_no_update")
        conn.execute("""UPDATE audit_events SET details='{"i":99}', entry_hash='f' WHERE id=2""")
        conn.commit()
        self.assertFalse(self.log.verify_chain().ok)


class ConcurrencyAndFailureTests(AuditTestCase):
    def test_concurrent_writers_keep_a_linear_valid_chain(self):
        errors: list[Exception] = []

        def work(n: int) -> None:
            try:
                for i in range(10):
                    self.log.record("enc_001", "orchestrator", "step_done", details={"t": n, "i": i})
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        ids = [e.id for e in self.log.events(limit=100)]
        self.assertEqual(ids, list(range(1, 41)))
        self.assertTrue(self.log.verify_chain().ok)

    def test_unopenable_database_raises_audit_log_error(self):
        blocked = Path(self._tmp.name) / "dir.db"
        blocked.mkdir()
        with self.assertRaises(AuditLogError):
            AuditLog(blocked)

    def test_failed_write_leaves_no_partial_row_and_log_stays_usable(self):
        conn = self.raw()
        conn.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON audit_events BEGIN SELECT RAISE(ABORT, 'boom'); END")
        conn.commit()
        with self.assertRaises(AuditLogError):
            self.log.record("enc_001", "review", "ok_event")
        conn.execute("DROP TRIGGER fail_insert")
        conn.commit()
        self.assertEqual(self.log.events(), [])
        self.log.record("enc_001", "review", "ok_event")
        self.assertTrue(self.log.verify_chain().ok)


if __name__ == "__main__":
    unittest.main()
