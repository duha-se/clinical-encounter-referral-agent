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
                # The direction is on the content, never on the sidebar container (browser flows `navigation` and
                # `sidebar` check the effect); this screen adds no sidebar rules of its own.
                css = self.texts(at.markdown)
                self.assertIn('[data-testid="stSidebarContent"]', css)
                # the global right-hand sidebar rules are on the page exactly once (this screen adds none)
                self.assertEqual(css.count('[data-testid="stAppViewContainer"] { flex-direction: row-reverse; }'), 1)
                self.assertEqual(css.count('[data-testid="stSidebar"][data-collapsed="true"] {'), 1)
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
            if seg.get("speaker") and seg["text"].strip():  # the speaker card: choose, then save the speaker
                at.session_state[f"rv_spk_{ws.encounter_id}_{seg['id']}"] = "unknown"
                at.button(key=f"rv_spkset_{seg['id']}").click().run()
                self.assertIn(ws.segment["speaker"]["status"], ("confirmed", "corrected"))
            at.checkbox(key=f"rv_ok_{ws.encounter_id}_{seg['id']}").check().run()
            at.button(key="rv_save").click().run()
            self.assertFalse(at.exception, at.exception)
            if ws.view == "summary":
                break
        self.assertEqual(rf.summary(ws.session)["reviewed"], len(ws.session.segments))  # every unit was reviewed
        splits = ws.session.transcript["speakers"]["diarization"].get("segments_split_at_speaker_change", 0)
        self.assertEqual(len(ws.session.segments), 20 + splits)  # units split where the voice changes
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

    def test_listening_advice_is_shown_in_every_language_and_decides_nothing(self):
        at = self.app().run()
        self.start_demo(at)
        self.until_review(at)
        ws = self.ws(at)
        speakers = ws.session.transcript["speakers"]
        # set on the data: both cases need other recordings than the demo one (English overlap, two similar voices)
        speakers["diarization"].update(status="ok", overlap_hints=1, close_voices={"tried": True, "accepted": True})
        ws.segment["speaker"]["overlap_hint"] = 0.8
        status = ws.segment["speaker"]["status"]
        for lang in ("ar", "he", "en"):
            with self.subTest(lang):
                tr = Translator(lang)
                at.selectbox(key="lang_select").set_value(lang).run()
                ws.view = "segment"
                at.run()
                self.assertIn(tr.t("review.spk.overlap_hint"), self.texts(at.caption))
                ws.view = "speakers"
                at.run()
                self.assertFalse(at.exception, at.exception)
                self.assertIn(tr.t("review.spk.close_voices"), self.texts(at.warning))
                self.assertIn(tr.t("review.spk.hints", n=1), self.texts(at.info))
        self.assertEqual(ws.segment["speaker"]["status"], status)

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
    """Page chrome and sidebar CSS: one global rule set (ui/layout.page_css); this screen adds none."""

    def setUp(self):
        from ui import layout, review_screen
        self.rs, self.layout = review_screen, layout

    def test_direction_is_never_set_on_streamlit_layout_containers(self):
        # Regression: `direction: rtl` on .stApp / the sidebar container put the sidebar on the right while
        # Streamlit still collapsed it to the left, leaving a narrow column of widgets over the page.
        import re
        for direction in ("ltr", "rtl"):
            with self.subTest(direction):
                css = self.layout.page_css(direction)
                rules = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                text_dir = re.compile(r"(?<![-\w])direction:")  # `direction:`, not `flex-direction:`
                directed = [sel for sel, body in rules if text_dir.search(body) and "direction: ltr; text-align: left" not in body]
                self.assertTrue(directed)
                for sel in directed:
                    parts = [x.strip() for x in sel.split(",")]
                    self.assertNotIn(".stApp", parts)
                    self.assertNotIn('[data-testid="stSidebar"]', parts)
                    self.assertNotIn('[data-testid="stAppViewContainer"]', parts)
                self.assertIn('[data-testid="stSidebarContent"]', directed[0])
                self.assertIn('[data-testid="stMain"]', directed[0])
                self.assertIn("[data-testid=\"stHeading\"]", css)  # headings follow the language on every page

    def test_sidebar_is_on_the_right_in_every_language(self):
        rtl, ltr = self.layout.page_css("rtl"), self.layout.page_css("ltr")
        sidebar = self.layout.SIDEBAR_CSS
        for css in (rtl, ltr):  # the same layout rules for ar, he and en; only the text direction differs
            self.assertIn(sidebar, css)
        for rule in ('[data-testid="stAppViewContainer"] { flex-direction: row-reverse; }',
                     # collapsed: Streamlit's translateX(-width) would move it over the page; hidden, not squeezed
                     '[data-testid="stSidebar"][data-collapsed="true"] { transform: none !important; visibility: hidden; }',
                     '[data-testid="stSidebar"][data-collapsed="true"] * { visibility: hidden !important; }',
                     # fixed width; the left-hand resize handle is removed
                     '[data-testid="stSidebar"] > :not([data-testid="stSidebarContent"]) { display: none; }',
                     '@media (max-width: 768px)'):
            self.assertIn(rule, sidebar)
        self.assertIn("width: 300px !important", sidebar)
        self.assertIn("position: fixed !important", sidebar.split("@media (max-width: 768px)")[1])  # drawer
        import re
        self.assertIsNone(re.search(r"(?<![-\w])direction:", sidebar))  # text direction never on layout containers

    def test_screen_adds_no_sidebar_or_chrome_rules(self):
        for direction in ("ltr", "rtl"):
            with self.subTest(direction):
                css = self.rs.shell_css(direction)
                self.assertTrue(css.startswith("<style>") and css.endswith("</style>"))
                for forbidden in ("stSidebar", "stMainBlockContainer", "stToastContainer", "stHeading"):
                    self.assertNotIn(forbidden, css)

    def test_rtl_only_corrections(self):
        rtl, ltr = self.rs.shell_css("rtl"), self.rs.shell_css("ltr")
        rule = '.st-key-rv_root [data-testid="stProgressBarTrack"] { transform: scaleX(-1); }'
        self.assertIn(rule, rtl)
        self.assertNotIn(rule, ltr)

    def test_only_whitelisted_directions(self):
        for bad in ("", "RTL", "rtl;}body{display:none", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.rs.shell_css(bad)


if __name__ == "__main__":
    unittest.main()
