"""The list of sample recordings (transcription/sample_recordings.py): what is offered, and above all what is not."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import sample_recordings as sr  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from recorder import AudioLimits  # noqa: E402
from tests.local_data import require  # noqa: E402

TTS = {"data_type": "SYNTHETIC dialogue", "audio_status": "synthetic speech generated (TTS), not a human recording"}
MOCK = {"data_type": "Mock (role-played) consultation. Not a real patient. Human voices (not TTS)."}


class Recordings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.seed = 0

    def visit(self, rel: str, seconds: float = 2.0, *, meta: dict | None = None, language: str = "en",
              name: str = "full_visit.wav", samples: np.ndarray | None = None) -> Path:
        folder = self.root / rel
        folder.mkdir(parents=True, exist_ok=True)
        self.seed += 1
        if samples is None:
            samples = np.random.default_rng(self.seed).integers(-900, 900, int(seconds * 16000))
        with wave.open(str(folder / name), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
            w.writeframes(samples.astype("<i2").tobytes())
        meta = TTS if meta is None else meta
        if meta:
            (folder / "metadata.json").write_text(json.dumps({"language": language, **meta}), encoding="utf-8")
        return folder / name


class DiscoverTests(Recordings):
    def found(self, **kw):
        samples, out = sr.discover(self.root, known=kw.pop("known", {}), **kw)
        return [s.id for s in samples], out

    def test_new_folders_appear_in_language_order(self):
        self.visit("visit_100", language="en", meta=MOCK)
        self.visit("he_set/one", language="he")
        self.visit("visit_101", language="ar")
        self.assertEqual(self.found()[0], ["visit_101", "he_set/one", "visit_100"])
        self.visit("visit_102", language="ar")
        self.assertEqual(self.found()[0], ["visit_101", "visit_102", "he_set/one", "visit_100"])

    def test_origin_is_stated_or_the_recording_is_not_offered(self):
        self.visit("a", meta=TTS)
        self.visit("b", meta=MOCK)
        self.visit("c", meta={"data_type": "clinic recording"})
        self.visit("d", meta={})  # no metadata at all
        self.visit("e", meta={"data_classification": "synthetic"})  # the project label alone does not say what it is
        self.visit("f", language="fr")
        samples, out = sr.discover(self.root, known={})
        self.assertEqual({s.id: s.origin for s in samples}, {"a": sr.SYNTHETIC, "b": sr.SIMULATED})
        self.assertEqual(out, {k: "origin_not_stated" for k in "cdef"})

    def test_listed_facts_hold_for_the_exact_file_only(self):
        path = self.visit("visit_001", meta={})
        fact = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "language": "ar", "origin": sr.SYNTHETIC}
        self.assertEqual(self.found(known={"visit_001": fact})[0], ["visit_001"])
        self.visit("visit_001", meta={})  # another recording under the same name
        self.assertEqual(self.found(known={"visit_001": fact}), ([], {"visit_001": "origin_not_stated"}))

    def test_length_is_measured_and_limited(self):
        limits = AudioLimits(max_duration_s=3.0)
        self.visit("exact", 3.0, meta={**TTS, "audio": {"duration_seconds": 999}})
        self.visit("longer", 3.1, meta={**TTS, "audio": {"duration_seconds": 1}})
        samples, out = sr.discover(self.root, known={}, limits=limits)
        self.assertEqual([(s.id, s.duration_s) for s in samples], [("exact", 3.0)])
        self.assertEqual(out, {"longer": "too_long"})
        self.assertEqual(AudioLimits().max_duration_s, 600.0)
        self.assertEqual(sr.Sample("x", Path("x"), "en", sr.SYNTHETIC, 599.6).clock, "9:59")

    def test_fragments_and_duplicates_are_left_out(self):
        self.visit("visit_1")
        self.visit("visit_1", name="01.wav")
        self.visit("visit_1/turns", name="full_visit.wav")
        self.visit("excerpts/visit_1_060s")
        self.visit("cut", meta={**TTS, "source_visit": "visit_1"})
        self.visit("encounters/encounter_x")
        self.visit("_old/visit_1")
        copy = self.root / "copies" / "visit_1"
        copy.mkdir(parents=True)
        for name in ("full_visit.wav", "metadata.json"):
            (copy / name).write_bytes((self.root / "visit_1" / name).read_bytes())
        self.assertEqual(self.found(), (["visit_1"], {"cut": "excerpt", "copies/visit_1": "duplicate"}))

    def test_damaged_files_are_left_out(self):
        cut = self.visit("cut_short")
        cut.write_bytes(cut.read_bytes()[:-4000])  # the header announces more audio than there is
        self.visit("silent", samples=np.zeros(32000))
        self.visit("no_audio", samples=np.zeros(0))
        (self.root / "text").mkdir()
        (self.root / "text" / "full_visit.wav").write_bytes(b"not audio")
        self.visit("changed", meta={**TTS, "audio": {"sha256": "0" * 64}})
        (self.root / "link").mkdir()
        (self.root / "link" / "full_visit.wav").symlink_to(self.visit("good"))
        ids, out = self.found()
        self.assertEqual(ids, ["good"])
        self.assertEqual(out, {"cut_short": "corrupted", "silent": "corrupted", "no_audio": "corrupted",
                               "text": "corrupted", "changed": "corrupted", "link": "not_a_file"})

    def test_a_missing_folder_is_an_empty_list(self):
        self.assertEqual(sr.discover(self.root / "nothing"), ([], {}))

    def test_titles(self):
        self.visit("v", meta={**TTS, "topic": "Knee   pain"})
        s = sr.discover(self.root, known={"v": {"titles": {"ar": "ألم في الركبة"}}})[0][0]
        self.assertEqual((s.title("ar"), s.title("he")), ("ألم في الركبة", "Knee pain"))

    def test_every_listed_title_has_three_languages(self):
        for name, entry in json.loads(sr.KNOWN.read_text(encoding="utf-8")).items():
            self.assertEqual(set(entry["titles"]), {"ar", "he", "en"}, name)


class LocalRecordingsTests(unittest.TestCase):
    def test_the_local_datasets(self):
        for name in ("arabic_visits", "english_visits", "hebrew_scenarios", "e2e_knee"):
            require(name)
        samples, out = sr.discover()
        by = {lang: [s.id for s in samples if s.language == lang] for lang in sr.LANGUAGES}
        self.assertTrue({"visit_001", "visit_002", "visit_003", "arabic_synthetic/e2e_knee_01"} <= set(by["ar"]))
        self.assertEqual(by["he"], [f"hebrew_synthetic/scenario_0{i}" for i in range(1, 6)])
        self.assertEqual(by["en"], ["visit_004", "visit_007", "visit_009", "visit_010", "visit_011"])
        self.assertEqual({k: out.get(k) for k in ("visit_005", "visit_006", "visit_008")},
                         dict.fromkeys(("visit_005", "visit_006", "visit_008"), "too_long"))
        self.assertTrue(all(0 < s.duration_s <= 600 for s in samples))
        self.assertEqual({s.origin for s in samples if s.language == "en"}, {sr.SIMULATED})
        self.assertEqual({s.origin for s in samples if s.language != "en"}, {sr.SYNTHETIC})

    def test_dataset_audio_is_not_in_git(self):
        if not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)  # noqa: E731
        tracked = [f for f in git("ls-files", "data/sample_audio").stdout.split("\n") if f.count("/") > 2]
        self.assertEqual(tracked, [])
        for rel in ("visit_004/full_visit.wav", "hebrew_synthetic/scenario_01/full_visit.wav", "new_set/a/full_visit.wav"):
            self.assertEqual(git("check-ignore", "-q", f"data/sample_audio/{rel}").returncode, 0, rel)


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class PickerScreenTests(Recordings):
    """The picker in the real screen, on generated recordings (no local dataset needed)."""

    def app(self):
        import streamlit as st
        from streamlit.testing.v1 import AppTest
        import review_flow as rf
        import ui.review_screen as screen
        st.cache_resource.clear()
        (self.root / "encounters").mkdir()
        env = {"RAFIQ_DEMO": "1", "RAFIQ_AUDIT_DB": str(self.root / "audit.db"), "RAFIQ_AUDIO_ROOT": str(self.root)}
        self.started = []
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(rf, "model_available", return_value=True),
                  mock.patch.object(screen, "discover", lambda: sr.discover(self.root, known={})),
                  mock.patch.object(rf.ReviewFlow, "start",
                                    lambda _f, ws, source, **kw: self.started.append((source, kw["kind"])))):
            p.start()
            self.addCleanup(p.stop)
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
        at.session_state["page"], at.session_state["rv_mode"] = "transcript", "demo"
        return at

    def test_labels_notes_and_consent(self):
        self.visit("visit_1", 61, language="ar", meta={**TTS, "topic": "T1"})
        self.visit("visit_2", 75, language="en", meta={**MOCK, "topic": "T2", "source": {"dataset": "PriMock57: x"}})
        at = self.app().run()
        for lang in ("ar", "he", "en"):
            t = Translator(lang).t
            at.selectbox(key="lang_select").set_value(lang).run()
            self.assertFalse(at.exception, at.exception)
            plain = [o.replace("\u2068", "").replace("\u2069", "") for o in at.selectbox(key="rv_demo").options]
            self.assertEqual(plain, [
                " · ".join((t("review.lang_ar"), "T1", "1:01", t("review.sample.synthetic_voice"))),
                " · ".join((t("review.lang_en"), "T2", "1:15", t("review.sample.simulated_human")))])
        captions = lambda: " ".join(c.value for c in at.caption)  # noqa: E731
        self.assertIn(t("review.sample.synthetic_voice_note"), captions())
        self.assertTrue(at.button(key="rv_start").disabled)  # no consent yet
        at.checkbox(key="rv_consent").check().run()
        self.assertFalse(at.button(key="rv_start").disabled)
        at.selectbox(key="rv_demo").set_value("visit_2").run()
        self.assertIn(t("review.sample.simulated_human_note"), captions())
        self.assertIn("PriMock57", captions())
        self.assertFalse(at.checkbox(key="rv_consent").value)  # another recording: the consent has ended
        self.assertTrue(at.button(key="rv_start").disabled)
        at.checkbox(key="rv_consent").check().run()
        at.button(key="rv_start").click().run()
        self.assertEqual(self.started, [(self.root / "visit_2" / "full_visit.wav", "demo")])

    def test_wrong_language_setting_is_pointed_out(self):
        self.visit("visit_1", language="he")
        at = self.app().run()
        self.assertFalse(at.warning)
        at.selectbox(key="rv_set_language").set_value("en").run()
        at.run()
        self.assertEqual(len(at.warning), 1)

    def test_no_recordings_and_a_recording_that_disappears(self):
        path = self.visit("visit_1")
        at = self.app().run()
        at.checkbox(key="rv_consent").check().run()
        path.unlink()
        at.button(key="rv_start").click().run()
        self.assertFalse(at.exception, at.exception)
        self.assertEqual(self.started, [])
        self.assertIn(Translator("ar").t("review.sample.none"), [i.value for i in at.info])
        self.assertTrue(at.button(key="rv_start").disabled)


if __name__ == "__main__":
    unittest.main()
