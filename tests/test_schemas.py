"""Unit tests for schemas and core.validate_schemas."""
from __future__ import annotations

import unittest

from core import validate_schemas as vs
from core.validate_schemas import SchemaValidationError, ensure_consistent, ensure_valid, validate
from tests.fixtures import valid_note, valid_referral, valid_transcript


def _del(*keys):
    def run(doc):
        target = doc
        for key in keys[:-1]:
            target = target[key]
        del target[keys[-1]]
    return run


def _set(value, *keys):
    def run(doc):
        target = doc
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return run


class SchemaCaseMixin:
    name = ""
    factory = None
    invalid_cases: list = []

    def test_valid_document(self):
        self.assertEqual(validate(self.name, self.factory()), [])

    def test_invalid_cases_are_rejected(self):
        for label, mutate in self.invalid_cases:
            with self.subTest(label):
                doc = self.factory()
                mutate(doc)
                self.assertTrue(validate(self.name, doc), f"{label} should be rejected")

    def test_non_dict_inputs_never_raise(self):
        for bad in (None, [], "x", 5, 1.5, True, (1, 2)):
            with self.subTest(repr(bad)):
                self.assertTrue(validate(self.name, bad))

    def test_non_finite_numbers_rejected(self):
        doc = self.factory()
        doc["x"] = float("nan")
        self.assertEqual(validate(self.name, doc)[0].message, "non-finite number")

    def test_deep_nesting_rejected(self):
        deep: object = "x"
        for _ in range(60):
            deep = [deep]
        doc = self.factory()
        doc["x"] = deep
        self.assertEqual(validate(self.name, doc)[0].message, "document nested too deeply")

    def test_messages_never_echo_input_values(self):
        doc = self.factory()
        doc["encounter_id"] = "SECRET-PHI 123"
        doc["schema_version"] = "SECRET-PHI 456"
        text = " ".join(str(i) for i in validate(self.name, doc))
        self.assertTrue(text)
        self.assertNotIn("SECRET", text)

    def test_ensure_valid_returns_document_or_raises(self):
        doc = self.factory()
        self.assertIs(ensure_valid(self.name, doc), doc)
        doc["encounter_id"] = "../etc/passwd"
        with self.assertRaises(SchemaValidationError) as ctx:
            ensure_valid(self.name, doc)
        self.assertTrue(ctx.exception.issues)

    def test_encounter_id_rejects_traversal_newline_and_unicode_digits(self):
        for bad in ("../x", "enc_001\n", "enc 001", "", "a" * 65, "enc_٠٠١"):
            with self.subTest(repr(bad)):
                doc = self.factory()
                doc["encounter_id"] = bad
                self.assertTrue(validate(self.name, doc))


class TranscriptTests(SchemaCaseMixin, unittest.TestCase):
    name = "transcript"
    factory = staticmethod(valid_transcript)
    invalid_cases = [
        ("missing encounter_id", _del("encounter_id")),
        ("extra top-level key", _set(1, "extra")),
        ("wrong version", _set("2.0", "schema_version")),
        ("empty segments", _set([], "segments")),
        ("bad language", _set("fr", "segments", 0, "lang")),
        ("blank text", _set("   ", "segments", 0, "text")),
        ("newline-only text", _set("\n", "segments", 0, "text")),
        ("negative start", _set(-1, "segments", 0, "start")),
        ("bool id", _set(True, "segments", 0, "id")),
        ("float id", _set(1.5, "segments", 0, "id")),
        ("string corrected", _set("yes", "segments", 0, "corrected")),
        ("confidence above 1", _set(1.2, "segments", 1, "confidence")),
        ("unknown speaker", _set("nurse", "segments", 0, "speaker")),
        ("oversized text", _set("a" * 4001, "segments", 0, "text")),
        ("extra segment key", _set(1, "segments", 0, "extra")),
    ]

    def test_duplicate_ids_and_time_order(self):
        doc = valid_transcript()
        doc["segments"][1]["id"] = 0
        doc["segments"][2]["end"] = 1.0
        paths = {i.path for i in validate("transcript", doc)}
        self.assertEqual(paths, {"/segments/1/id", "/segments/2/end"})

    def test_unknown_schema_name_raises(self):
        with self.assertRaises(ValueError):
            validate("../../etc/passwd", {})


class NoteTests(SchemaCaseMixin, unittest.TestCase):
    name = "note"
    factory = staticmethod(valid_note)
    invalid_cases = [
        ("fact without sources", _set([], "sections", 0, "statements", 0, "source_ids")),
        ("duplicate source ids", _set([1, 1], "sections", 0, "statements", 0, "source_ids")),
        ("negative source id", _set([-1], "sections", 0, "statements", 0, "source_ids")),
        ("unknown kind", _set("guess", "sections", 0, "statements", 0, "kind")),
        ("unknown section", _set("billing", "sections", 0, "name")),
        ("arabic draft language", _set("ar", "language")),
        ("empty sections", _set([], "sections")),
        ("blank statement", _set(" ", "sections", 0, "statements", 0, "text")),
        ("draft carrying approval", _set({"decided_by": "dr", "decided_at": "2026-12-07T10:00:00Z"}, "approval")),
        ("unknown status", _set("final", "status")),
        ("suggestion without references", _del("sections", 1, "statements", 0, "references")),
        ("empty references", _set([], "sections", 1, "statements", 0, "references")),
        ("blank reference", _set([" "], "sections", 1, "statements", 0, "references")),
        ("references on a patient statement", _set(["x"], "sections", 0, "statements", 0, "references")),
        ("review status on a patient statement", _set("accepted", "sections", 0, "statements", 0, "review_status")),
        ("unknown review status", _set("maybe", "sections", 1, "statements", 0, "review_status")),
        ("edited is not a boolean", _set("yes", "sections", 0, "statements", 0, "edited")),
    ]

    def test_suggestion_may_have_no_sources(self):
        self.assertEqual(validate("note", valid_note()), [])

    def test_approved_and_rejected_need_approval(self):
        for status in ("approved", "rejected"):
            with self.subTest(status):
                self.assertEqual(validate("note", valid_note(status)), [])
                doc = valid_note(status)
                del doc["approval"]
                self.assertTrue(validate("note", doc))

    def test_bad_approval_fields(self):
        for key, bad in (("decided_by", "dr levi"), ("decided_at", "2026-12-07 10:15"), ("decided_at", "2026-12-07T10:15:00Z\n")):
            with self.subTest(key, bad=bad):
                doc = valid_note("approved")
                doc["approval"][key] = bad
                self.assertTrue(validate("note", doc))

    def test_impossible_calendar_date_rejected(self):
        doc = valid_note("approved")
        doc["approval"]["decided_at"] = "2026-13-45T25:61:61Z"
        self.assertEqual([i.path for i in validate("note", doc)], ["/approval/decided_at"])

    def test_fractional_seconds_accepted(self):
        doc = valid_note("approved")
        doc["approval"]["decided_at"] = "2026-12-07T10:15:00.123Z"
        self.assertEqual(validate("note", doc), [])

    def test_duplicate_statement_ids(self):
        doc = valid_note()
        doc["sections"][1]["statements"][0]["id"] = 1
        self.assertEqual([i.message for i in validate("note", doc)], ["duplicate statement id"])


class ReferralTests(SchemaCaseMixin, unittest.TestCase):
    name = "referral"
    factory = staticmethod(valid_referral)
    invalid_cases = [
        ("string doctor_approved", _set("true", "doctor_approved")),
        ("missing patient card", _del("patient_card")),
        ("blank where to book", _set("  ", "patient_card", "where_to_book")),
        ("nothing to bring", _set([], "patient_card", "what_to_bring")),
        ("missing coverage confirmation", _del("patient_card", "coverage_confirmed_by")),
        ("missing appointment confirmation", _del("patient_card", "appointment_confirmed_by")),
        ("missing support list", _del("support")),
        ("bad support kind", _set("magic", "support", 0, "kind")),
        ("blank support description", _set(" ", "support", 0, "description")),
        ("missing codes", _del("service", "codes")),
        ("empty codes", _set([], "service", "codes")),
        ("bad authority", _set("Clalit Health", "service", "codes", 0, "authority")),
        ("bad code", _set("../x", "service", "codes", 0, "code")),
        ("no locations", _set([], "service", "locations")),
        ("bad location language", _set(["fr"], "service", "locations", 0, "languages")),
        ("old single code field", _set("MRI-0042", "service", "code")),
        ("old instructions field", _set("text", "patient_instructions_ar")),
        ("missing hebrew name", _del("service", "name", "he")),
        ("bad service id", _set("svc id; DROP", "service", "service_id")),
        ("negative copay", _set(-1, "copay", "amount")),
        ("wrong currency", _set("USD", "copay", "currency")),
        ("handoff 4", _set(4, "handoff_type")),
        ("bool handoff", _set(True, "handoff_type")),
        ("extra key", _set(1, "extra")),
        ("string form17", _set("no", "needs_form17")),
    ]

    def test_duplicate_authority_is_rejected(self):
        doc = valid_referral()
        doc["service"]["codes"].append({"authority": "clalit", "code": "OTHER-1"})
        self.assertEqual([i.message for i in validate("referral", doc)], ["duplicate authority"])

    def test_empty_support_list_is_fine(self):
        doc = valid_referral()
        doc["support"] = []
        self.assertEqual(validate("referral", doc), [])

    def test_all_handoff_types_valid(self):
        for handoff in (1, 2, 3):
            with self.subTest(handoff):
                self.assertEqual(validate("referral", valid_referral(handoff)), [])

    def test_handoff_2_requires_booking_contact(self):
        doc = valid_referral(2)
        del doc["booking_contact"]
        self.assertTrue(validate("referral", doc))
        for bad in ({}, {"url": "http://insecure.example"}, {"url": "https://x.org/a\n"}, {"phone": "abc"}):
            with self.subTest(bad):
                doc["booking_contact"] = bad
                self.assertTrue(validate("referral", doc))

    def test_handoff_3_requires_actions(self):
        doc = valid_referral(3)
        del doc["required_actions"]
        self.assertTrue(validate("referral", doc))
        doc["required_actions"] = []
        self.assertTrue(validate("referral", doc))

    def test_null_copay_amount_allowed_when_exempt(self):
        doc = valid_referral()
        doc["copay"] = {"amount": None, "currency": "ILS", "exempt": True}
        self.assertEqual(validate("referral", doc), [])

    def test_unapproved_referral_is_still_structurally_valid(self):
        # Blocking it is a guardrail decision made in code (orchestrator), not a schema rule.
        self.assertEqual(validate("referral", valid_referral(doctor_approved=False)), [])


class ConsistencyTests(unittest.TestCase):
    def test_consistent_set(self):
        self.assertEqual(vs.check_consistency(valid_transcript(), valid_note(), valid_referral()), [])
        ensure_consistent(valid_transcript())

    def test_note_referencing_unknown_segment(self):
        note = valid_note()
        note["sections"][0]["statements"][0]["source_ids"] = [99]
        issues = vs.check_consistency(valid_transcript(), note)
        self.assertEqual([i.path for i in issues], ["note:/sections/0/statements/0/source_ids"])

    def test_encounter_mismatch(self):
        note, referral = valid_note(), valid_referral()
        note["encounter_id"], referral["encounter_id"] = "enc_002", "enc_003"
        paths = {i.path for i in vs.check_consistency(valid_transcript(), note, referral)}
        self.assertEqual(paths, {"note:/encounter_id", "referral:/encounter_id"})

    def test_invalid_documents_surface_prefixed_issues(self):
        referral = valid_referral()
        del referral["service"]
        issues = vs.check_consistency(valid_transcript(), valid_note(), referral)
        self.assertTrue(all(i.path.startswith("referral:") for i in issues))
        with self.assertRaises(SchemaValidationError):
            ensure_consistent(valid_transcript(), valid_note(), referral)


class SchemaFilesTests(unittest.TestCase):
    def test_all_schemas_load_and_are_valid(self):
        for name in ("transcript", "note", "referral"):
            with self.subTest(name):
                vs._validator(name)


if __name__ == "__main__":
    unittest.main()
