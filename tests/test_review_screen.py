"""The transcript screen (ui/review_screen.py) inside the REAL team app (app.py) via Streamlit AppTest.

Whisper is replaced by a stored visit_002 result; everything else is real: app shell,
navigation, orchestrator, audit log, i18n, review rules, approval and hand-off.
Skipped when streamlit is not installed. Microphone recording and file upload widgets are
not driven by AppTest; they are covered by the browser checks (tests/ui_audit/audit_streamlit.mjs)
and, at the workflow level, by tests/test_review_flow.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app.py"
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import review_flow as rf  # noqa: E402
from asr_engine import ModelLoadError, clear_model_cache  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import State  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class ReviewScreenTests(unittest.TestCase):
    def setUp(self):
        clear_model_cache()
        self.addCleanup(clear_model_cache)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "audio").mkdir()
        self.db = self.tmp / "audit.db"
        env = {"RAFIQ_DEMO": "1", "RAFIQ_AUDIT_DB": str(self.db), "RAFIQ_AUDIO_ROOT": str(self.tmp / "audio")}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(rf, "WhisperEngine", fake_engine_factory()),
                        mock.patch.object(rf, "model_available", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def app(self):
        from streamlit.testing.v1 import AppTest
        import streamlit as st
        st.cache_resource.clear()
        at = AppTest.from_file(str(APP), default_timeout=60)
        # Team layout v1.1: with RAFIQ_DEMO=1 (still needed: no referral module yet) the default page without an
        # encounter is the scripted demo page; the transcript page is chosen explicitly, as a user does.
        at.session_state["page"] = "transcript"
        return at

    def ws(self, at) -> rf.ReviewWorkspace:
        return at.session_state["review_ws"]

    def start_demo(self, at):
        at.session_state["rv_mode"] = "demo"
        at.run()
        at.checkbox(key="rv_consent").check().run()
        at.button(key="rv_start").click().run()
        self.assertFalse(at.exception, at.exception)

    def until_review(self, at, timeout=60):
        deadline = time.monotonic() + timeout
        while self.ws(at).phase == "processing":
            self.assertLess(time.monotonic(), deadline, "transcription did not finish")
            time.sleep(0.1)
            at.run()
        self.assertEqual(self.ws(at).phase, "review", self.ws(at).error)

    def texts(self, elements) -> str:
        return " ".join(str(e.value) for e in elements)

    # ------------------------------------------------------------------ tests
    def test_screen_replaces_the_placeholder_in_all_three_languages(self):
        at = self.app().run()
        self.assertFalse(at.exception, at.exception)
        for lang, direction in (("en", "ltr"), ("he", "rtl"), ("ar", "rtl")):
            with self.subTest(lang):
                at.selectbox(key="lang_select").set_value(lang).run()
                self.assertFalse(at.exception, at.exception)
                tr = Translator(lang)
                self.assertEqual([h.value for h in at.subheader], [tr.t("review.new_title")])
                self.assertNotIn(tr.t("common.not_wired"), self.texts(at.info))
                self.assertIn(f"direction: {direction}", self.texts(at.markdown))
                # Sidebar/RTL corrections for this language are on the page (browser flow `sidebar` checks the effect).
                css = self.texts(at.markdown)
                self.assertIn('[data-testid="stSidebar"][data-collapsed="true"]', css)
                self.assertEqual('[data-testid="stProgressBarTrack"] { transform: scaleX(-1); }' in css, direction == "rtl")
                self.assertEqual(at.button(key="rv_start").label, tr.t("review.start"))

    def test_full_flow_reaches_the_note_page_only_after_approval(self):
        at = self.app()
        at.session_state["doctor_input"] = "dr_screen"
        at.run()
        at.text_input(key="doctor_input").input("dr_screen").run()
        self.start_demo(at)
        self.until_review(at)
        self.assertEqual(at.radio[0].options, [Translator("ar").t(f"nav.{p}") for p in ("transcript", "audit", "demo")])
        players = [h.proto.body for h in at.get("html") if "<audio" in h.proto.body]
        self.assertGreaterEqual(len(players), 2)  # segment player and full recording ...
        self.assertTrue(all('src="data:audio/wav;base64,' in p for p in players))
        self.assertFalse(at.get("audio"))  # ... inside the page: no /media/ address another session could open
        ws = self.ws(at)
        at.button(key="rv_save").click().run()
        self.assertTrue(at.warning)  # not ticked (or items open): refused
        self.assertEqual(ws.session.segments[0]["review"]["status"], "unreviewed")
        for _ in range(len(ws.session.segments)):
            seg = ws.segment
            for w in rf.open_required(seg):
                at.button(key=f"rv_keep_{w['id']}").click().run()
            at.checkbox(key=f"rv_ok_{ws.encounter_id}_{seg['id']}").check().run()
            at.button(key="rv_save").click().run()
            self.assertFalse(at.exception, at.exception)
            if ws.view == "summary":
                break
        self.assertEqual(rf.summary(ws.session)["reviewed"], len(ws.session.segments))  # every unit was reviewed
        self.assertEqual(len(ws.session.segments), 20)
        self.assertIsNone(at.session_state["encounter"])
        at.button(key="rv_approve").click().run()  # attestation not ticked
        self.assertIsNone(at.session_state["encounter"])
        at.checkbox(key="rv_attest").check().run()
        at.button(key="rv_approve").click().run()
        self.assertFalse(at.exception, at.exception)
        enc = at.session_state["encounter"]
        self.assertIsNotNone(enc)
        self.assertIs(enc.state, State.TRANSCRIBED)
        self.assertIn(Translator("ar").t("nav.note"), at.radio[0].options)
        self.assertEqual(self.ws(at).phase, "handed_off")
        events = AuditLog(self.db).events(enc.encounter_id)
        self.assertIn("transcript_review_approved", [e.event_type for e in events])
        self.assertEqual({e.actor for e in events if e.stage == "review"}, {"dr_screen"})

    def test_typed_medical_content_raises_warnings_and_blocks_the_summary(self):
        at = self.app().run()
        self.start_demo(at)
        self.until_review(at)
        ws, tr = self.ws(at), Translator("ar")
        seg = ws.segment
        eid, sid = ws.encounter_id, seg["id"]
        self.assertEqual(rf.open_required(seg), [])
        at.toggle(key=f"rv_edit_{eid}_{sid}").set_value(True).run()
        at.text_area(key=f"rv_text_{eid}_{sid}").input("عندي حساسية من البنسلين وباخد وارفارين").run()
        at.checkbox(key=f"rv_ok_{eid}_{sid}").check().run()
        at.button(key="rv_save").click().run()
        self.assertFalse(at.exception, at.exception)
        self.assertEqual({w["type"] for w in rf.open_required(seg)}, {"allergy", "medical_term"})
        self.assertFalse(at.checkbox(key=f"rv_ok_{eid}_{sid}").value)  # the tick was about the old text
        self.assertIn(tr.t("review.msg.resolve_warnings", n=2), self.texts(at.warning))
        self.assertEqual(ws.segment["id"], sid)
        ws.view = "summary"
        at.run()
        self.assertIn(tr.t("review.block.open_required", n=len(
            [w for s in ws.session.segments for w in rf.open_required(s)])), self.texts(at.warning))
        self.assertNotIn("rv_approve", [b.key for b in at.button])

    def test_state_survives_reruns_view_switches_and_page_changes(self):
        at = self.app().run()
        self.start_demo(at)
        self.until_review(at)
        ws = self.ws(at)
        seg = ws.segment
        key = f"rv_text_{ws.encounter_id}_{seg['id']}"
        at.toggle(key=f"rv_edit_{ws.encounter_id}_{seg['id']}").set_value(True).run()
        at.text_area(key=key).input(seg["text"] + " تعديل").run()
        at.session_state["rv_view_switch"] = "transcript"
        ws.view = "transcript"
        at.run()
        at.radio[0].set_value("audit").run()  # the team audit page
        self.assertFalse(at.exception, at.exception)
        at.radio[0].set_value("transcript").run()  # back to the transcript page
        ws.view = "segment"
        at.run()
        self.assertEqual(ws.drafts[seg["id"]], seg["text"] + " تعديل")       # draft kept
        self.assertEqual(at.text_area(key=key).value, seg["text"] + " تعديل")  # and shown again
        self.assertEqual(seg["text"], seg["original_text"])          # but not applied
        ws.view = "summary"
        at.run()
        self.assertIn(Translator("ar").t("review.block.save_edit_first"), self.texts(at.warning))

    def test_reruns_never_start_a_second_transcription(self):
        with mock.patch.object(rf, "WhisperEngine", fake_engine_factory(delay=1.5)):
            at = self.app().run()
            self.start_demo(at)
            for _ in range(5):
                at.run()
            self.until_review(at)
        self.assertEqual(len(list((self.tmp / "audio" / "encounters").glob("encounter_*"))), 1)

    def test_two_sessions_are_isolated(self):
        a = self.app().run()
        self.start_demo(a)
        self.until_review(a)
        b = self.app().run()
        self.assertEqual(self.ws(b).phase, "new")
        self.assertIsNone(self.ws(b).encounter)
        self.start_demo(b)
        self.until_review(b)
        self.assertNotEqual(self.ws(a).encounter_id, self.ws(b).encounter_id)
        self.assertIsNot(self.ws(a).session, self.ws(b).session)

    def test_model_failure_is_shown_clearly(self):
        def broken(config):
            raise ModelLoadError("missing")
        with mock.patch.object(rf, "WhisperEngine", broken):
            at = self.app().run()
            self.start_demo(at)
            deadline = time.monotonic() + 30
            while self.ws(at).phase == "processing" and time.monotonic() < deadline:
                time.sleep(0.1)
                at.run()
        self.assertEqual(self.ws(at).phase, "failed")
        self.assertIn(Translator("ar").t("review.err.model_load_error"), self.texts(at.error))
        self.assertIsNone(at.session_state["encounter"])



class ShellCssTests(unittest.TestCase):
    """Sidebar collapse and RTL corrections (ui/review_screen.shell_css)."""

    def setUp(self):
        from ui import review_screen
        self.rs = review_screen

    def test_collapsed_sidebar_is_hidden_in_every_direction(self):
        for direction in ("ltr", "rtl"):
            with self.subTest(direction):
                css = self.rs.shell_css(direction)
                self.assertTrue(css.startswith("<style>") and css.endswith("</style>"))
                self.assertIn('[data-testid="stSidebar"][data-collapsed="true"] { visibility: hidden; overflow: hidden; }', css)
                # Streamlit widget labels set `visibility: visible` themselves; they must be hidden too.
                self.assertIn('[data-testid="stSidebar"][data-collapsed="true"] * { visibility: hidden !important; }', css)
                self.assertIn("text-align: start", css)

    def test_rtl_only_corrections(self):
        rtl, ltr = self.rs.shell_css("rtl"), self.rs.shell_css("ltr")
        for rule in ('[data-testid="stSidebar"][data-collapsed="true"] { transform: none; }',
                     '[data-testid="stProgressBarTrack"] { transform: scaleX(-1); }',
                     '[data-testid="stToastContainer"] { right: auto; left: 0; direction: rtl; }'):
            self.assertIn(rule, rtl)
            self.assertNotIn(rule, ltr)

    def test_only_whitelisted_directions(self):
        for bad in ("", "RTL", "rtl;}body{display:none", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.rs.shell_css(bad)


if __name__ == "__main__":
    unittest.main()
