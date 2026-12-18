"""Sentence-like review units (transcription/sentence_segmentation.py), their times, provenance and confidence.

Raw Whisper results are synthetic or the stored outputs of the two synthetic visits (read-only). The visits are
concatenations of single-speaker clips, so the true utterance boundaries are known to the sample.
"""
from __future__ import annotations

import copy
import json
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

import handoff  # noqa: E402
import review_flow as rf  # noqa: E402
from core.validate_schemas import validate  # noqa: E402
from guardrails import SOURCE, analyze_transcript  # noqa: E402
from pipeline import PipelineSettings  # noqa: E402
from review import AudioSource, ReviewSession  # noqa: E402
from sentence_segmentation import build_units, check_mode, default_mode, words_usable  # noqa: E402
from team_contract import to_team_transcript  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.test_negation_scope import polarities  # noqa: E402
from tests.test_review_flow import ACTOR, FlowTestCase, review_everything  # noqa: E402
from tests.test_transcription import make_result  # noqa: E402
from transcribe import build_transcript  # noqa: E402
from transcript_validation import TranscriptValidationError, validate_transcript  # noqa: E402

AUDIO = ROOT / "data" / "sample_audio"
STORED = [(v, m) for v in ("visit_001", "visit_002") for m in ("turbo", "turbo_mps", "large_v3", "large_v3_mps")]


def stored(visit: str, model: str = "turbo_mps") -> dict:
    return json.loads((AUDIO / visit / f"whisper_{model}.json").read_text(encoding="utf-8"))


def raw(*segments, gap: float = 0.0, lang: str = "ar", step: float = 0.4) -> dict:
    """Whisper-shaped result. A segment is a text or (text, {word index: extra silence before that word})."""
    t, out = 0.0, []
    for i, spec in enumerate(segments):
        text, pauses = (spec, {}) if isinstance(spec, str) else spec
        words = []
        for k, w in enumerate(text.split()):
            t += pauses.get(k, 0.0)
            words.append({"word": " " + w, "start": round(t, 3), "end": round(t + step, 3), "probability": 0.9})
            t += step
        out.append({"id": i, "seek": 0, "start": words[0]["start"], "end": words[-1]["end"], "text": " " + text,
                    "tokens": [], "temperature": 0.0, "avg_logprob": -0.2, "compression_ratio": 1.1,
                    "no_speech_prob": 0.01, "words": words})
        t += gap
    return {"text": "".join(s["text"] for s in out), "segments": out, "language": lang}


def units(*segments, lang: str = "ar", **kw) -> list[str]:
    return [u["text"] for u in build_units(raw(*segments, lang=lang, **kw)["segments"], lang)[0]]


def true_cuts(visit: str) -> np.ndarray:
    lengths = []
    for clip in sorted((AUDIO / visit).glob("[01][0-9].wav")):
        data = clip.read_bytes()
        lengths.append((len(data) - data.index(b"data") - 8) // 2)
    return np.cumsum(lengths)[:-1] / 16000


class TranscriptCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def transcript(self, result: dict, seconds: float = 60.0, mode: str = "sentence") -> dict:
        path = self.tmp / "a.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
            w.writeframes(b"\x01\x00" * int(seconds * 16000))
        asr = make_result(result, path)
        asr.language.code = result["language"]
        t = build_transcript(asr, "enc_1", segmentation=mode)
        validate_transcript(t)
        return t


class BoundaryTests(unittest.TestCase):
    def test_pieces_of_one_sentence_are_joined(self):
        for lang, parts in (("ar", ["باخد أملوديبين", "خمسة مليغرام كل يوم الصبح", "عشان الضغط"]),
                            ("ar", ["باخد ميتفورمين 500 مليغرام", "مرتين باليوم"]),
                            ("ar", ["وعندي حساسية", "من البنسلين"]),
                            ("ar", ["ما عندي حساسية من أي دواء", "على حسب علمي"]),
                            ("ar", ["باخد ميتفورمين 500", "مليغرام"]),
                            ("en", ["I am allergic to", "penicillin"]), ("en", ["I take metformin", "500 mg"]),
                            ("he", ["אני לוקח מטפורמין בגלל", "סוכרת"]), ("he", ["יש לי בעיה של", "לחץ דם גבוה"])):
            with self.subTest(parts):
                self.assertEqual(units(*parts, lang=lang), [" ".join(parts)])

    def test_unrelated_or_uncertain_parts_stay_separate(self):
        for lang, parts in (("ar", ["عندي سكري من خمس سنين", "بس ما عندي ضغط"]),
                            ("ar", ["طيب عندك حرارة؟", "أو بتحس بضيق بالنفس؟"]),      # punctuation
                            ("ar", ["كم مرة بتاخد الدوا", "مرتين باليوم"]),            # question | answer
                            ("ar", ["شو بتاخد", "من البنسلين"]), ("ar", ["باخد أملوديبين", "خمسة مليغرام؟"]),
                            ("ar", ["ما عندي حرارة", "لا"]), ("ar", ["لا", "عندي ضغط"]),  # short answers
                            ("ar", ["وجع قوي", "حرارة عالية"]), ("en", ["I take metformin", "yes"]),
                            ("he", ["יש לי חום", "כאב ראש"])):
            with self.subTest(parts):
                self.assertEqual(units(*parts, lang=lang), parts)

    def test_a_pause_keeps_the_boundary(self):
        parts = ["باخد أملوديبين", "خمسة مليغرام"]
        self.assertEqual(len(units(*parts)), 1)
        self.assertEqual(units(*parts, gap=1.0), parts)

    def test_split_after_punctuation_in_three_languages(self):
        for lang, a, b in (("ar", "عندك حرارة؟", "لا ما عندي حرارة"), ("en", "No.", "I take warfarin 5 mg."),
                           ("he", "יש לך חום?", "לא אין לי חום")):
            with self.subTest(lang):
                self.assertEqual(units(f"{a} {b}", lang=lang), [a, b])

    def test_split_at_a_pause_without_punctuation(self):
        self.assertEqual(units(("عندي وجع براسي باخد أكامول", {3: 0.9})), ["عندي وجع براسي", "باخد أكامول"])

    def test_protected_expressions_are_never_cut(self):
        """A long pause in the middle of each expression must not cut it."""
        for lang, text, at in (("ar", "باخد ميتفورمين خمسمية مليغرام", 2), ("ar", "باخد ميتفورمين خمسمية مليغرام", 3),
                               ("ar", "ما عندي حرارة", 1), ("ar", "ما عندي حرارة", 2), ("ar", "باخده مرتين باليوم", 2),
                               ("ar", "عندي ضغط دم", 2), ("ar", "وكان ميتين وعشرين", 2),
                               ("en", "I have high blood pressure", 4), ("en", "I take 5 mg", 3),
                               ("he", "יש לי לחץ דם גבוה", 3)):
            with self.subTest(text, at=at):
                self.assertEqual(units((text, {at: 1.5}), lang=lang), [text])

    def test_decimals_and_abbreviations_are_not_sentence_ends(self):
        for lang, text in (("en", "Dr. Cohen gave me 2.5 mg daily"), ("en", "my temperature was 37. 5 today"),
                           ("ar", "حرارتي 37.5 اليوم")):
            with self.subTest(text):
                self.assertEqual(units(text, lang=lang), [text])

    def test_long_segment_is_cut_only_before_a_new_statement(self):
        first = "عندي وجع قوي براسي من يومين وما بقدر أنام بالليل أبدا والوجع بيزيد لما أمشي أو أطلع الدرج بالبيت"
        second = "وباخد أكامول كل يوم الصبح وبعد الظهر بس ما بيساعدني كتير والله يا دكتور تعبت كتير"
        got = units(f"{first} {second}")
        self.assertGreater(len(got), 1)
        self.assertEqual(" ".join(got), f"{first} {second}")
        self.assertTrue(all(g.startswith(("و", "بس")) for g in got[1:]))
        plain = " ".join(["كلمة"] * 40)  # no evidence at all: one clearly marked review segment
        made = build_units(raw(plain)["segments"], "ar")[0]
        self.assertEqual((len(made), made[0]["source"]["ends_with"]), (1, "whisper_boundary"))

    def test_joining_is_limited(self):
        self.assertEqual(len(units("باخد أملوديبين " + "كلمة " * 34 + "من", "البنسلين")), 2)

    def test_unknown_mode_fails_loudly(self):
        with self.assertRaises(ValueError):
            check_mode("sentences")
        with mock.patch.dict("os.environ", {"RAFIQ_SEGMENTATION": "nope"}), self.assertRaises(ValueError):
            default_mode()


class EvidenceTests(TranscriptCase):
    def test_every_word_once_in_order_and_no_true_boundary_lost(self):
        require("arabic_visits")  # stored Whisper outputs and audio of visit_001/002
        for visit, model in STORED:
            path = AUDIO / visit / f"whisper_{model}.json"
            if not path.is_file():
                continue
            with self.subTest(visit=visit, model=model):
                result = stored(visit, model)
                before = copy.deepcopy(result)
                made, block = build_units(result["segments"], "ar")
                self.assertEqual(result, before)  # the raw output is not touched
                self.assertEqual([w for u in made for w in u["words"]], [w for s in result["segments"] for w in s["words"]])
                self.assertEqual(" ".join(u["text"] for u in made).split(), result["text"].split())
                self.assertEqual([w["text"] for w in block["whisper_segments"]], [s["text"] for s in result["segments"]])
                starts = {u["start"] for u in made}
                whisper = np.array([s["start"] for s in result["segments"]])
                for cut in true_cuts(visit):  # two speakers are never joined: Whisper's boundary there is kept
                    self.assertIn(float(whisper[np.abs(whisper - cut).argmin()]), starts)

    def test_transcript_keeps_whisper_segments_and_is_deterministic(self):
        result = raw("باخد أملوديبين", "خمسة مليغرام", "عندك حرارة؟ لا ما عندي")
        t = self.transcript(result)
        self.assertEqual([s["id"] for s in t["segments"]], ["seg_0000", "seg_0001", "seg_0002"])
        self.assertEqual(t["segments"][0]["source"]["whisper"],
                         [{"segment": 0, "first_word": 0, "last_word": 1}, {"segment": 1, "first_word": 0, "last_word": 1}])
        self.assertEqual(t["segments"][0]["source"]["joined_because"], ["dose_of_medication"])
        self.assertEqual(t["segments"][2]["source"]["starts_after"], "sentence_punctuation")
        self.assertEqual(t["asr"]["raw_text"], result["text"])
        self.assertEqual(self.transcript(result)["segments"], t["segments"])

    def test_whisper_mode_is_unchanged(self):
        t = self.transcript(raw("باخد أملوديبين", "خمسة مليغرام"), mode="whisper")
        self.assertEqual(len(t["segments"]), 2)
        self.assertNotIn("segmentation", t)
        self.assertFalse(any("source" in s for s in t["segments"]))

    def test_validation_finds_lost_moved_or_unlinked_words(self):
        good = self.transcript(raw("باخد أملوديبين", "خمسة مليغرام", "وعندي حرارة"))
        def drop(t): t["segments"].pop()
        def relink(t): t["segments"][1]["source"]["whisper"][0]["segment"] = 1
        def rewrite(t): t["segments"][1]["original_text"] = t["segments"][1]["text"] = "وعندي سعلة"
        def evidence(t): t["segmentation"]["whisper_segments"][0]["text"] = " نص آخر"
        def unlabelled(t): del t["segmentation"]
        for damage in (drop, relink, rewrite, evidence, unlabelled):
            with self.subTest(damage.__name__):
                t = copy.deepcopy(good)
                damage(t)
                with self.assertRaises(TranscriptValidationError):
                    validate_transcript(t)


class TimestampTests(TranscriptCase):
    def test_bounds_are_the_first_and_last_word(self):
        for s in self.transcript(raw("باخد أملوديبين", "خمسة مليغرام", "عندك حرارة؟ لا ما عندي"))["segments"]:
            self.assertEqual((s["start"], s["end"]), (s["words"][0]["start"], s["words"][-1]["end"]))
            self.assertEqual(s["source"]["timing"], "word_timestamps")

    def test_without_word_times_the_whisper_segment_is_kept_whole(self):
        result = raw("عندك حرارة؟ لا", "باخد أملوديبين", "خمسة مليغرام")
        for s in result["segments"]:
            s["words"] = []
        t = self.transcript(result)
        self.assertEqual([(s["start"], s["end"]) for s in t["segments"]],
                         [(s["start"], s["end"]) for s in result["segments"]])
        self.assertEqual({s["source"]["timing"] for s in t["segments"]}, {"segment_bounds"})

    def test_unusable_word_times_are_not_used_but_kept_as_evidence(self):
        def backwards(w): w[1]["start"], w[1]["end"] = w[0]["start"] - 0.3, w[0]["start"] - 0.1
        def negative(w): w[1]["end"] = w[1]["start"] - 0.2
        def far_away(w): w[-1]["end"] += 5
        def missing(w): w[0]["start"] = None
        def beyond_audio(w): w[-1]["end"] = 3.4
        for damage in (backwards, negative, far_away, missing, beyond_audio):
            with self.subTest(damage.__name__):
                result = raw("مرحبا يا دكتور", ("عندي حرارة عالية", {0: 0.3}))
                damage(result["segments"][1]["words"])
                self.assertFalse(words_usable(result["segments"][1], 3.0))
                t = self.transcript(result, seconds=3.0)
                seg = t["segments"][1]
                self.assertEqual((seg["words"], seg["source"]["timing"], seg["text"]), ([], "segment_bounds", "عندي حرارة عالية"))
                kept = t["segmentation"]["whisper_segments"][1]["unusable_words"]
                self.assertEqual([w["text"] for w in kept], ["عندي", "حرارة", "عالية"])

    def test_overlapping_segments_and_end_after_the_audio(self):
        result = raw("مرحبا يا دكتور", "عندي حرارة عالية")
        result["segments"][0]["words"][-1]["end"] += 0.2
        result["segments"][1]["words"] = []
        result["segments"][1]["end"] = 30.0  # Whisper's padded window
        segs = self.transcript(result, seconds=2.5)["segments"]
        self.assertEqual((segs[0]["end"], segs[1]["start"], segs[1]["end"]), (1.2, 1.2, 2.5))

    def test_every_unit_has_playable_audio_at_its_interval(self):
        require("arabic_visits")  # stored Whisper outputs and audio of visit_001/002
        for visit in ("visit_001", "visit_002"):
            with self.subTest(visit):
                made, _ = build_units(stored(visit)["segments"], "ar")
                audio = AudioSource.open(AUDIO / visit / "full_visit.wav")
                last = 0.0
                for u in made:
                    self.assertGreaterEqual(u["start"], last - 1e-9)
                    last = u["end"]
                    rate, clip = audio.extract_segment(u)
                    self.assertAlmostEqual(len(clip) / rate, u["end"] - u["start"], delta=0.001)
                    self.assertGreater(int(np.abs(clip).max()), 500)  # speech, not silence
                self.assertLessEqual(last, audio.duration_seconds + 0.05)


class ConfidenceTests(TranscriptCase):
    def setUp(self):
        super().setUp()
        self.raw = raw("باخد أملوديبين", "خمسة مليغرام")
        for w, p in zip([w for s in self.raw["segments"] for w in s["words"]], (0.9, 0.5, 0.8, 0.6)):
            w["probability"] = p
        self.raw["segments"][1].update(avg_logprob=-0.6, no_speech_prob=0.3, compression_ratio=1.9, temperature=0.2)

    def test_joined_unit_uses_its_words_and_the_worst_window_signal(self):
        c = self.transcript(self.raw)["segments"][0]["confidence"]
        self.assertEqual(c, {"mean_word_probability": 0.7, "min_word_probability": 0.5, "avg_logprob": -0.6,
                             "no_speech_prob": 0.3, "compression_ratio": 1.9, "temperature": 0.2})

    def test_missing_probability_gives_null_not_a_partial_mean(self):
        self.raw["segments"][0]["words"][1]["probability"] = None
        for mode in ("whisper", "sentence"):
            t = self.transcript(self.raw, mode=mode)
            c = t["segments"][0]["confidence"]
            self.assertEqual((c["mean_word_probability"], c["min_word_probability"]), (None, None))
            self.assertIsNone(t["segments"][0]["words"][1]["probability"])
            self.assertNotIn("confidence", to_team_transcript(t)["segments"][0])
            analyze_transcript(t)  # the guardrails accept it and report the missing value

    def test_edit_changes_neither_confidence_nor_source_and_is_not_exported_as_asr_confidence(self):
        s = ReviewSession(analyze_transcript(self.transcript(self.raw)))
        before = copy.deepcopy(s.segments[0])
        s.edit_segment("seg_0000", "باخد أملوديبين عشرة مليغرام", "dr_test")
        seg = s.segments[0]
        for key in ("confidence", "words", "source", "start", "end", "original_text", "id"):
            self.assertEqual(seg[key], before[key], key)
        out = to_team_transcript(s.to_dict())["segments"][0]
        self.assertNotIn("confidence", out)  # neither the old score nor 1.0 for typed words
        self.assertTrue(out["corrected"])

    def test_reviewed_is_not_corrected_and_keeps_the_low_confidence(self):
        s = ReviewSession(analyze_transcript(self.transcript(self.raw)))
        for w in s.segments[0]["warnings"]:
            if w.get("requires_confirmation"):
                s.confirm_warning("seg_0000", w["id"], "dr_test")
        self.assertTrue([w for w in s.segments[0]["warnings"] if w["type"] == "low_confidence"])
        s.mark_segment_reviewed("seg_0000", "dr_test")
        out = to_team_transcript(s.to_dict())
        self.assertEqual((out["segments"][0]["corrected"], out["segments"][0]["confidence"]), (False, 0.7))
        self.assertEqual(validate("transcript", out), [])


class GuardrailOnSentencesTests(TranscriptCase):
    def test_joined_text_keeps_the_dose_link_and_the_negation_scope(self):
        t = analyze_transcript(self.transcript(raw("ما عندي ضغط وباخد وارفارين", "خمسة مليغرام", "وعندي حساسية", "من البنسلين")))
        self.assertEqual([s["text"] for s in t["segments"]],
                         ["ما عندي ضغط وباخد وارفارين خمسة مليغرام", "وعندي حساسية من البنسلين"])
        self.assertEqual(polarities(t), {"cond_hypertension": "negated", "med_warfarin": "affirmed",
                                         "allergy:med_penicillin": "affirmed"})
        dose = next(w for w in t["segments"][0]["warnings"] if w["type"] == "critical_value")
        self.assertEqual((dose["details"]["medication"]["term_id"], dose["details"]["medication_link"]),
                         ("med_warfarin", "preceding"))


class SentenceModeWorkflowTests(FlowTestCase):
    """The complete review, approval and hand-off with sentence units (stored Whisper output, real orchestrator)."""

    def transcribed(self, demo: str = "visit_002"):
        require("arabic_visits")  # the demo recording and its stored Whisper output
        ws = rf.ReviewWorkspace(settings=PipelineSettings(segmentation="sentence"))
        self.flow.update_settings(ws, language="ar")
        self.assertEqual(ws.settings.segmentation, "sentence")  # other settings do not reset it
        self.assertIsNone(self.flow.confirm_consent(ws, "demo", ACTOR, "ar"))
        self.assertIsNone(self.flow.start(ws, SAMPLE_AUDIO / demo / "full_visit.wav", kind="demo", actor=ACTOR))
        from tests.test_review_flow import wait
        wait(self.flow, ws)
        self.assertEqual(ws.phase, "review", ws.error)
        return ws

    def test_review_edit_approval_and_handoff(self):
        ws = self.transcribed()
        self.assertEqual(len(ws.session.segments), 20)
        self.assertEqual(ws.encounter.read_metadata()["settings"]["segmentation"], "sentence")
        dose = next(s for s in ws.session.segments if len(s["source"]["whisper"]) > 1)
        review_everything(self.flow, ws)
        self.assertEqual(self.flow.save_and_next(ws, dose["id"], dose["text"] + " وباخد وارفارين", True, ACTOR).code,
                         "resolve_warnings")
        self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, False)[0].code, "approval_blocked")
        review_everything(self.flow, ws)
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off")
        self.assertEqual(validate("transcript", result.encounter.transcript), [])
        approved = handoff.load_approved(ws.encounter_id, ws.encounter.processed_audio)
        raw_file = json.loads(ws.encounter.transcript.read_text(encoding="utf-8"))
        self.assertEqual(approved["segmentation"], raw_file["segmentation"])
        for a, b in zip(approved["segments"], raw_file["segments"]):
            self.assertEqual({k: a[k] for k in ("id", "source", "words", "confidence", "original_text", "start", "end")},
                             {k: b[k] for k in ("id", "source", "words", "confidence", "original_text", "start", "end")})
        doc = json.loads(handoff.latest_approved(ws.encounter)[1].read_text(encoding="utf-8"))
        ref = next(s for s in doc["segments"] if s["id"] == dose["id"])["source_ref"]
        self.assertEqual(ref["whisper"], dose["source"]["whisper"])


class ExistingTranscriptTests(unittest.TestCase):
    def test_stored_transcript_keeps_its_ids_and_segments(self):
        require("arabic_transcripts")
        path = ROOT / "data" / "transcripts" / "visit_002" / "transcript.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        validate_transcript(old)
        s = ReviewSession(analyze_transcript(old))
        self.assertEqual([x["id"] for x in s.segments], [x["id"] for x in old["segments"]])
        self.assertTrue(any(w.get("source") == SOURCE for x in s.segments for w in x["warnings"]))
        self.assertNotIn("segmentation", s.transcript)


del FlowTestCase

if __name__ == "__main__":
    unittest.main()
