"""Tests for ui.layout (navigation, RTL CSS, session, messages, screen loading) and core.wiring."""
from __future__ import annotations

import unittest
from unittest import mock

from core import demo_modules
from core import wiring
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig, State
from core.validate_schemas import check_consistency
from i18n.loader import LANGUAGES, Translator
from tests.harness import EID, OrchestratorTestCase
from ui import layout


class NavigationTests(unittest.TestCase):
    def test_every_state_is_covered_and_consistent(self):
        for state in (None, *State):
            with self.subTest(state):
                pages = layout.available_pages(state)
                self.assertIn(layout.default_page(state), pages)
                self.assertIn("audit", pages)
                self.assertTrue(set(pages) <= set(layout.PAGE_IDS))

    def test_referral_page_only_after_approval(self):
        allowed = {s for s in State if "referral" in layout.available_pages(s)}
        self.assertEqual(allowed, {State.NOTE_APPROVED, State.REFERRAL_READY})
        self.assertNotIn("referral", layout.available_pages(None))

    def test_sanitize_page(self):
        self.assertEqual(layout.sanitize_page("note", State.NOTE_DRAFTED), "note")
        for bad in (None, 5, "", "../x", "NOTE", "note\n", ["note"], "referral", "javascript:alert(1)"):
            with self.subTest(repr(bad)):
                self.assertEqual(layout.sanitize_page(bad, State.TRANSCRIBED), "transcript")
        self.assertEqual(layout.sanitize_page("referral", State.TRANSCRIBED), "transcript")  # not yet allowed
        self.assertEqual(layout.sanitize_page("referral", State.NOTE_APPROVED), "referral")


class DemoPageTests(unittest.TestCase):
    def test_demo_page_exists_only_in_demo_mode(self):
        for state in (None, *State):
            with self.subTest(state):
                self.assertNotIn("demo", layout.available_pages(state))
                self.assertEqual(layout.available_pages(state, demo=True)[-1], "demo")
        self.assertEqual(layout.sanitize_page("demo", State.TRANSCRIBED), "transcript")
        self.assertEqual(layout.sanitize_page("demo", State.TRANSCRIBED, demo=True), "demo")

    def test_a_fresh_demo_session_opens_on_the_demo_page(self):
        self.assertEqual(layout.default_page(None, demo=True), "demo")
        self.assertEqual(layout.default_page(State.NOTE_DRAFTED, demo=True), "note")
        state: dict = {}
        layout.init_session(state, demo=True)
        self.assertEqual(state["page"], "demo")
        state = {}
        layout.init_session(state, {"page": "demo"})
        self.assertEqual(state["page"], "transcript")  # not allowed outside demo mode

    def test_demo_flag_comes_from_the_environment(self):
        for value, expected in (("1", True), ("0", False), ("", False), ("true", False), (None, False)):
            with self.subTest(value):
                env = {} if value is None else {"RAFIQ_DEMO": value}
                with mock.patch.dict("os.environ", env, clear=True):
                    self.assertEqual(layout.demo_enabled(), expected)


class CssTests(unittest.TestCase):
    def test_direction_is_applied_and_code_stays_ltr(self):
        rtl, ltr = layout.page_css("rtl"), layout.page_css("ltr")
        self.assertIn("direction: rtl", rtl)
        self.assertNotIn("direction: ltr; text-align: start", rtl)
        self.assertIn("direction: ltr; text-align: start", ltr)
        for css in (rtl, ltr):
            self.assertIn("code, pre", css)
            self.assertIn("unicode-bidi: plaintext", css)
            self.assertEqual(css.count("{"), css.count("}"))
            self.assertIn("Arial", css)

    def test_rejects_anything_but_a_direction(self):
        for bad in ("", "RTL", "rtl; } body { display:none", None, "auto"):
            with self.subTest(repr(bad)), self.assertRaises(ValueError):
                layout.page_css(bad)  # type: ignore[arg-type]


class SessionTests(unittest.TestCase):
    def test_defaults(self):
        state: dict = {}
        layout.init_session(state)
        self.assertEqual((state["lang"], state["page"], state["encounter"]), ("ar", "transcript", None))

    def test_language_from_query_only_seeds_a_fresh_session(self):
        state: dict = {}
        layout.init_session(state, {"lang": "he-IL"})
        self.assertEqual(state["lang"], "he")
        layout.init_session(state, {"lang": "en"})
        self.assertEqual(state["lang"], "he")
        layout.init_session({}, {"lang": ["en", "ar"]})  # list-valued params are accepted

    def test_tampered_values_are_sanitised(self):
        state = {"lang": "<script>", "encounter": {"state": "note_approved"}, "page": "referral"}
        layout.init_session(state)
        self.assertEqual((state["lang"], state["encounter"], state["page"]), ("ar", None, "transcript"))

    def test_page_follows_encounter_state(self):
        enc = Encounter(EID, State.NOTE_APPROVED)
        state = {"lang": "en", "encounter": enc}
        layout.init_session(state, {"page": "referral"})
        self.assertEqual(state["page"], "referral")
        enc.state = State.TRANSCRIBED  # state moved back, e.g. after a correction
        layout.init_session(state)
        self.assertEqual(state["page"], "transcript")

    def test_query_page_is_validated(self):
        for page in ("referral", "../../x", None, "audit"):
            state: dict = {}
            layout.init_session(state, {"page": page})
            self.assertIn(state["page"], layout.available_pages(None))


class DoctorLabelTests(unittest.TestCase):
    def test_sanitize_doctor_id(self):
        cases = [("dr_levi", "dr_levi"), ("Dr. Levi", "Dr._Levi"), ("  Dr  Levi  ", "Dr_Levi"), ("Dr. Levi <x>", "Dr._Levi_x"),
                 ("د. أحمد", "doctor"), ("", "doctor"), ("   ", "doctor"), (None, "doctor"), (5, "doctor"), (["x"], "doctor"),
                 ("a" * 100, "a" * 64), ("x'; DROP TABLE--", "x_DROP_TABLE--"), ("a\nb", "a_b"), ("../../etc", "....etc"),
                 ("\u202e\u202edr", "dr"), ("\x00", "doctor"), ("😀", "doctor"), ("._-", "doctor")]
        for value, expected in cases:
            with self.subTest(repr(value)[:20]):
                self.assertEqual(layout.sanitize_doctor_id(value), expected)

    def test_result_always_matches_the_orchestrator_rule(self):
        from core.orchestrator import _DECIDER_RE
        for value in ("Dr. Levi", "<script>alert(1)</script>", "\u202e\u202edr", "a b\tc\nd", "x" * 500, "د. أحمد", "😀", "dr/levi", "\x00"):
            with self.subTest(repr(value)[:20]):
                self.assertRegex(layout.sanitize_doctor_id(value), _DECIDER_RE)

    def test_session_gets_a_safe_default_and_repairs_tampering(self):
        state: dict = {}
        layout.init_session(state)
        self.assertEqual(state["doctor_id"], "doctor")
        state["doctor_id"] = "<script>"
        layout.init_session(state)
        self.assertEqual(state["doctor_id"], "script")
        state["doctor_id"] = 123
        layout.init_session(state)
        self.assertEqual(state["doctor_id"], "doctor")

    def test_screen_context_exposes_a_sanitised_label(self):
        ctx = layout.ScreenContext(tr=None, orchestrator=None, audit=None, state={"doctor_id": "Dr. Levi!"})  # type: ignore[arg-type]
        self.assertEqual(ctx.doctor_id, "Dr._Levi")


class ReasonMessageTests(OrchestratorTestCase):
    def test_unknown_and_hostile_codes_never_echo(self):
        tr = Translator("en")
        unknown = tr.t("reason.unknown")
        for code in ("bogus", "", "Evil<script>", "x" * 100, "../../etc", "invalid_state:evil<script>"):
            with self.subTest(code[:20]):
                text = " ".join(layout.explain_reasons(tr, [code]))
                self.assertNotIn("evil", text.lower().replace("invalid_state", ""))
                if code != "invalid_state:evil<script>":
                    self.assertEqual(text, unknown)
        self.assertIn("?", layout.explain_reasons(tr, ["invalid_state:evil<script>"])[0])

    def test_invalid_state_shows_the_localized_state(self):
        for lang in LANGUAGES:
            tr = Translator(lang)
            (msg,) = layout.explain_reasons(tr, ["invalid_state:note_drafted"])
            self.assertIn(tr.t("state.note_drafted"), msg)

    def test_duplicates_collapse_and_blocked_message_joins(self):
        tr = Translator("en")
        self.assertEqual(len(layout.explain_reasons(tr, ["module_failed:x", "module_failed:y"])), 1)
        text = layout.blocked_message(tr, ["invalid_audio_ref", "module_failed:transcriber"])
        self.assertIn("; ", text)
        self.assertTrue(text.startswith("The step was blocked:"))

    def test_every_real_orchestrator_reason_has_a_translation(self):
        def boom(*args):
            raise RuntimeError("x")

        def low(eid, p):
            from tests.fixtures import mock_transcriber
            doc = mock_transcriber(eid, p)
            doc["segments"][1].update(confidence=0.1, corrected=False)
            return doc

        def self_approving(t):
            from tests.fixtures import mock_note_drafter
            note = mock_note_drafter(t)
            note.update(status="approved", approval={"decided_by": "m", "decided_at": "2026-12-07T10:00:00Z"})
            return note

        def wrong_speaker(t):
            from tests.fixtures import mock_note_drafter
            note = mock_note_drafter(t)
            note["sections"][0]["statements"][0]["source_ids"] = [0]
            return note

        orch = self.build()
        results = [orch.start(EID, "nope.wav", consent=True, recorded_by="dr_levi"), self.build(transcriber=boom).start(EID, "visit.wav", consent=True, recorded_by="dr_levi"),
                   self.build(transcriber=lambda e, p: None).start(EID, "visit.wav", consent=True, recorded_by="dr_levi")]
        enc = self.started(orch)
        results.append(orch.refer(enc))
        results.append(self.build(drafter=self_approving).draft_note(self.started(self.build())))
        results.append(self.build(drafter=wrong_speaker).draft_note(self.started(self.build())))
        orch.draft_note(enc)
        results += [orch.refer(enc), orch.decide_note(enc, "maybe", self.dr), orch.decide_note(enc, "approved", "bad id"),
                    orch.correct_segment(enc, 99, "x", self.dr)]
        low_orch = self.build(transcriber=low)
        low_enc = self.started(low_orch)
        low_orch.draft_note(low_enc)
        results.append(low_orch.decide_note(low_enc, "approved", self.dr))
        self.assertTrue(all(not r.ok for r in results))
        seen = {code.split(":")[0] for r in results for code in r.reasons}
        self.assertTrue({"invalid_audio_ref", "module_failed", "schema_consistency", "invalid_state", "draft_is_unapproved",
                         "speaker_attribution", "referral_requires_approved_note", "invalid_decision",
                         "invalid_decided_by", "unknown_segment", "low_confidence_uncorrected"} <= seen, seen)
        for lang in LANGUAGES:
            tr = Translator(lang)
            for r in results:
                for msg in layout.explain_reasons(tr, r.reasons):
                    self.assertNotEqual(msg, tr.t("reason.unknown"), (lang, r.reasons))


class ScreenLoadingTests(unittest.TestCase):
    def test_missing_screen_module_gives_a_placeholder(self):
        err = ModuleNotFoundError("nope", name="ui.review_screen")
        with mock.patch.object(layout.importlib, "import_module", side_effect=err):
            self.assertIs(layout.load_screen("transcript"), layout._placeholder)

    def test_missing_dependency_inside_a_screen_is_not_hidden(self):
        err = ModuleNotFoundError("nope", name="some_other_package")
        with mock.patch.object(layout.importlib, "import_module", side_effect=err), self.assertRaises(ModuleNotFoundError):
            layout.load_screen("transcript")

    def test_screen_must_define_render(self):
        module = mock.Mock(spec=[])
        with mock.patch.object(layout.importlib, "import_module", return_value=module), self.assertRaises(TypeError):
            layout.load_screen("note")

    def test_valid_screen_is_returned(self):
        module = mock.Mock(render=lambda ctx: None)
        with mock.patch.object(layout.importlib, "import_module", return_value=module):
            self.assertIs(layout.load_screen("note"), module.render)

    def test_unknown_page_id(self):
        for bad in ("evil", "", None, "../x"):
            with self.subTest(repr(bad)), self.assertRaises(ValueError):
                layout.load_screen(bad)  # type: ignore[arg-type]

    def test_every_page_id_maps_to_a_module(self):
        self.assertEqual(set(layout._SCREEN_MODULES), set(layout.PAGE_IDS))


class WiringTests(OrchestratorTestCase):
    def test_demo_documents_are_schema_valid_and_consistent(self):
        t = demo_modules.demo_transcribe(EID, None)
        n = demo_modules.demo_draft_note(t)
        r = demo_modules.demo_build_referral(n, t)
        self.assertEqual(check_consistency(t, n, r), [])

    def test_demo_modules_run_through_the_orchestrator(self):
        orch = self.build(transcriber=demo_modules.demo_transcribe, drafter=demo_modules.demo_draft_note,
                          referrals=demo_modules.demo_build_referral)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        blocked = orch.decide_note(enc, "approved", self.dr)  # demo segment 1 is low-confidence, the suggestion is pending
        self.assertEqual(blocked.reasons, ("low_confidence_uncorrected", "suggestions_unreviewed"))
        self.assertTrue(orch.correct_segment(enc, 1, "عندي وجع بالركبة من أسبوعين", self.dr).ok)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.review_suggestion(enc, 2, "accepted", self.dr).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        self.assertTrue(orch.refer(enc).ok)

    @staticmethod
    def _no_modules():
        """Simulate missing modules (as in test_env_flag_controls_demo): the real ones may already exist."""
        def missing(name):
            raise ModuleNotFoundError(name, name=name)

        return mock.patch.object(wiring, "importlib", mock.Mock(import_module=missing))

    def test_missing_modules_fail_loudly_without_demo(self):
        with self._no_modules(), self.assertRaises(wiring.WiringError):
            wiring.load_modules(demo=False)

    def test_missing_modules_fall_back_with_demo(self):
        with self._no_modules():
            modules = wiring.load_modules(demo=True)
        self.assertIs(modules.transcriber, demo_modules.demo_transcribe)

    def test_present_module_is_used_and_contract_enforced(self):
        good = mock.Mock(transcribe=lambda e, p: {}, draft_note=lambda t: {}, build_referral=lambda n, t: {})
        with mock.patch.object(wiring.importlib, "import_module", return_value=good):
            self.assertIs(wiring.load_modules(demo=False).transcriber, good.transcribe)
        with mock.patch.object(wiring.importlib, "import_module", return_value=mock.Mock(spec=[])), self.assertRaises(wiring.WiringError):
            wiring.load_modules(demo=True)

    def test_import_errors_inside_a_module_are_not_swallowed(self):
        err = ModuleNotFoundError("x", name="some_dependency")
        with mock.patch.object(wiring.importlib, "import_module", side_effect=err), self.assertRaises(ModuleNotFoundError):
            wiring.load_modules(demo=True)

    def test_env_flag_controls_demo(self):
        def missing(name):
            raise ModuleNotFoundError(name, name=name)

        # Simulate missing modules. Only wiring's reference to importlib is replaced.
        with mock.patch.object(wiring, "importlib", mock.Mock(import_module=missing)):
            with mock.patch.dict("os.environ", {"RAFIQ_DEMO": "1"}):
                self.assertIs(wiring.load_modules().note_drafter, demo_modules.demo_draft_note)
            with mock.patch.dict("os.environ", {"RAFIQ_DEMO": "0"}), self.assertRaises(wiring.WiringError):
                wiring.load_modules()


if __name__ == "__main__":
    unittest.main()
