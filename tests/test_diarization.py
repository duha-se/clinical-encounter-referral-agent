"""Automatic speaker identification (transcription/diarization.py) and the clinician's speaker review.

Most tests use a deterministic stand-in for the speaker model: each synthetic "voice" is a tone, and the stand-in
encoder maps a clip to its normalised spectrum. That checks the logic (chunks on Whisper word times, clustering,
fragment merging, splitting at a speaker change, statuses, roles, review, approval, team contract) without the
model. RealModelTests run the real SpeechBrain ECAPA model when it is installed (isolated environment) and the local
data are present; elsewhere they are skipped with the reason.
"""
from __future__ import annotations

import copy
import unittest.mock
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import diarization as dz  # noqa: E402
from review import ReviewSession, approval_blockers  # noqa: E402
from review.session import ReviewError  # noqa: E402
from team_contract import to_team_transcript  # noqa: E402
from tests.local_data import require  # noqa: E402
from tests.test_transcription import make_result  # noqa: E402
from transcribe import build_transcript  # noqa: E402
from transcript_validation import (TranscriptValidationError, approval_problems, content_sha256,  # noqa: E402
                                   validate_transcript)

SR = 16000
TONES = {"A": 220.0, "B": 660.0, "C": 1800.0, "A2": 230.0}
WORD = 0.4
GAP = 0.7


def fake_encoder(chunks: list[np.ndarray]) -> np.ndarray:
    """Spectrum in 40 bands up to 2.4 kHz: one tone -> one band (a stand-in for a speaker embedding)."""
    out = []
    for c in chunks:
        spec = np.abs(np.fft.rfft(c * np.hanning(len(c))))
        freqs = np.fft.rfftfreq(len(c), 1 / SR)
        bands = np.array([spec[(freqs >= lo) & (freqs < lo + 60)].sum() for lo in np.arange(0, 2400, 60)])
        out.append(bands + 1e-6)
    e = np.array(out, dtype=np.float64)
    return e / np.linalg.norm(e, axis=1, keepdims=True)


def build(spec: list[list[tuple[str, str]]], lang: str = "en") -> tuple[dict, np.ndarray]:
    """spec: segments, each a list of (word, voice). Returns (transcript as the pipeline builds it, samples)."""
    t, segs, rng = 0.3, [], np.random.default_rng(0)
    pieces: list[tuple[float, float, str]] = []
    for i, words in enumerate(spec):
        ws = []
        for word, voice in words:
            if word == "<pause>":  # turn-taking pause inside one Whisper segment
                t += 0.7
                continue
            ws.append({"word": " " + word, "start": round(t, 3), "end": round(t + WORD, 3), "probability": 0.9})
            pieces.append((t, t + WORD, voice))
            t += WORD
        text = "".join(w["word"] for w in ws)
        segs.append({"id": i, "seek": 0, "start": ws[0]["start"], "end": ws[-1]["end"], "text": text, "tokens": [],
                     "temperature": 0.0, "avg_logprob": -0.2, "compression_ratio": 1.2, "no_speech_prob": 0.01,
                     "words": ws})
        t += GAP
    n = int((t + 0.5) * SR)
    x = rng.normal(0, 0.002, n).astype(np.float32)
    for a, b, voice in pieces:
        k = np.arange(int(a * SR), int(b * SR))
        x[k] += 0.3 * np.sin(2 * np.pi * TONES[voice] * k / SR).astype(np.float32)
    raw = {"text": "".join(s["text"] for s in segs), "segments": segs, "language": lang}
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    with wave.open(tmp.name, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    from asr_engine import LanguageDecision
    tr = build_transcript(make_result(raw, Path(tmp.name), language=LanguageDecision("explicit", lang)), "enc_test",
                          data_classification="synthetic", segmentation="whisper")
    Path(tmp.name).unlink()
    return tr, x


def words(text: str, voice: str) -> list[tuple[str, str]]:
    return [(w, voice) for w in text.split()]


DOCTOR_EN = ["how are you feeling today?", "do you have any chest pain?", "i will prescribe something for you",
             "any allergies to medicines?"]
PATIENT_EN = ["i have pain in my knee since monday", "my knee hurts when i walk a lot", "i take ibuprofen sometimes",
              "i don't have any allergies at all"]


def dialogue(doctor_voice="A", patient_voice="B") -> list[list[tuple[str, str]]]:
    spec = []
    for d, p in zip(DOCTOR_EN, PATIENT_EN):
        spec += [words(d, doctor_voice), words(p, patient_voice)]
    return spec


class DiarizeLogicTests(unittest.TestCase):
    def test_two_voices_roles_and_valid_transcript(self):
        t, x = build(dialogue())
        before = copy.deepcopy(t)
        out = dz.diarize(t, x, fake_encoder)
        self.assertEqual(t, before)  # the input is never changed
        sp = out["speakers"]
        self.assertEqual([c["kind"] for c in sp["clusters"]], ["main", "main"])
        self.assertEqual(sp["roles"]["status"], "proposed")
        for i, seg in enumerate(out["segments"]):
            self.assertEqual(seg["speaker"]["status"], "proposed")
            self.assertEqual(seg["speaker"]["proposed_role"], "doctor" if i % 2 == 0 else "patient")
            self.assertEqual(seg["speaker"]["role"], "unknown")  # nothing is verified by the machine
        validate_transcript(out)
        self.assertEqual([s["text"] for s in out["segments"]], [s["text"] for s in t["segments"]])  # text untouched

    def test_a_unit_with_two_voices_is_split_at_the_change(self):
        spec = dialogue()
        spec[1] = words("i have pain in my knee since monday", "B") + [("<pause>", "")] \
            + words("how long exactly has it been?", "A")
        t, x = build(spec)
        out = dz.diarize(t, x, fake_encoder)
        self.assertEqual(out["speakers"]["diarization"]["segments_split_at_speaker_change"], 1)
        self.assertEqual(len(out["segments"]), len(t["segments"]) + 1)
        first, second = out["segments"][1], out["segments"][2]
        self.assertEqual(first["speaker_split"], {"from_segment": "seg_0001", "part": 1, "of": 2})
        self.assertEqual(first["text"], "i have pain in my knee since monday")
        self.assertEqual(second["text"], "how long exactly has it been?")
        self.assertNotEqual(first["speaker"]["cluster"], second["speaker"]["cluster"])
        self.assertLessEqual(first["end"], second["start"])
        self.assertEqual(" ".join(s["text"] for s in out["segments"]).split(),
                         " ".join(s["text"] for s in t["segments"]).split())  # every word kept, once, in order
        self.assertEqual([s["id"] for s in out["segments"]], [f"seg_{i:04d}" for i in range(len(out["segments"]))])
        validate_transcript(out)

    def test_a_change_without_any_pause_stays_mixed_for_the_clinician(self):
        spec = dialogue()
        spec[1] = words("i have pain in my knee since monday", "B") + words("how long exactly has it been?", "A")
        t, x = build(spec)
        out = dz.diarize(t, x, fake_encoder)
        seg = out["segments"][1]
        if out["speakers"]["diarization"]["segments_split_at_speaker_change"] == 0:
            self.assertIn(seg["speaker"]["status"], ("mixed", "possible_overlap", "uncertain"))
            self.assertEqual(seg["speaker"]["proposed_role"], "unknown")  # never decided silently
        validate_transcript(out)

    def test_one_voice_is_not_presented_as_a_separation(self):
        t, x = build(dialogue("A", "A"))
        out = dz.diarize(t, x, fake_encoder)
        self.assertFalse(out["speakers"]["diarization"]["voices_separated"])
        self.assertEqual(out["speakers"]["roles"]["status"], "no_two_main_speakers")
        self.assertTrue(all(s["speaker"]["status"] == "uncertain" for s in out["segments"]))
        self.assertTrue(all(s["speaker"]["proposed_role"] == "unknown" for s in out["segments"]))

    def test_a_third_voice_is_flagged_and_a_close_fragment_is_merged(self):
        spec = dialogue()
        spec.insert(3, words("hello i am the nurse", "C"))
        spec.insert(5, words("yes yes", "A2"))  # a short fragment of a voice close to A
        t, x = build(spec)
        out = dz.diarize(t, x, fake_encoder)
        kinds = {c["id"]: c["kind"] for c in out["speakers"]["clusters"]}
        self.assertEqual(sorted(kinds.values()), ["additional", "main", "main"])
        nurse = out["segments"][3]["speaker"]
        self.assertEqual(nurse["status"], "additional_speaker")
        self.assertEqual(kinds[nurse["cluster"]], "additional")
        self.assertEqual(out["segments"][5]["speaker"]["cluster"], out["segments"][0]["speaker"]["cluster"])
        validate_transcript(out)

    def test_no_role_without_clear_evidence(self):
        spec = [words("the the the the the", "A"), words("and and and and and", "B")] * 3
        t, x = build(spec)
        out = dz.diarize(t, x, fake_encoder)
        self.assertEqual(out["speakers"]["roles"]["status"], "roles_uncertain")
        self.assertTrue(all(s["speaker"]["proposed_role"] == "unknown" for s in out["segments"]))

    def test_role_cues_in_three_languages(self):
        doctor = {"ar": "شو مالك اليوم؟", "he": "מה שלומך היום?", "en": "how are you today?"}
        patient = {"ar": "عندي وجع بالركبة من أسبوعين", "he": "יש לי כאב בברך", "en": "i have pain in my knee"}
        for lang in ("ar", "he", "en"):
            with self.subTest(lang):
                d, p = dz.role_evidence(doctor[lang], lang), dz.role_evidence(patient[lang], lang)
                self.assertGreater(d["questions"] + d["doctor"], d["patient"])
                self.assertGreater(p["patient"], p["questions"] + p["doctor"])

    def test_unavailable_model_means_manual_assignment(self):
        t, x = build(dialogue())
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict("os.environ", {"RAFIQ_SPEAKER_MODEL_DIR": d}), \
                unittest.mock.patch.object(dz.EcapaEncoder, "_cached", None):
            out = dz.diarize(t, x)  # no model files in that folder (or no library): never a guess
        self.assertEqual(out["speakers"]["diarization"]["status"], "unavailable")
        self.assertTrue(all(s["speaker"]["status"] == "unassigned" and s["speaker"]["source"] == "none"
                            for s in out["segments"]))
        validate_transcript(out)

    def test_changed_model_file_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for name in dz.MODEL_FILES:
                (Path(d) / name).write_text("x", encoding="utf-8")
            pinned = {name: "0" * 64 for name in dz.MODEL_FILES}
            with self.assertRaises(dz.DiarizationUnavailable) as ctx:
                dz.verify_model(Path(d), pinned)
            self.assertEqual(ctx.exception.code, "model_changed")
        self.assertEqual(set(dz.pinned_hashes()), set(dz.MODEL_FILES))


def vectors(voices: list[np.ndarray], who: list[int], noise: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    e = np.array([voices[w] + rng.normal(0, noise, len(voices[0])) for w in who])
    return e / np.linalg.norm(e, axis=1, keepdims=True)


class CloseVoiceTests(unittest.TestCase):
    """Two similar voices (cosine about 0.9) that plain clustering reports as one."""

    CFG = dz.DiarizationConfig()
    BASE = np.eye(64)[0]
    V = [BASE + 0.3 * np.eye(64)[1], BASE - 0.3 * np.eye(64)[1]]
    SEGMENTS = np.repeat(np.arange(30), 2)            # two chunks per segment
    WHO = [int(s % 2) for s in SEGMENTS]              # segments alternate between the speakers

    def look(self, who, segments=None, noise=0.04, voices=None):
        emb = vectors(voices or self.V, who, noise)
        return dz.separate_close_voices(emb, np.full(len(emb), 1.5),
                                        self.SEGMENTS if segments is None else segments, self.CFG)

    def test_two_similar_voices_are_separated(self):
        emb = vectors(self.V, self.WHO, 0.04)
        self.assertEqual(dz.agglomerate(emb, np.ones(len(emb)), self.CFG.merge_similarity).max(), 0)  # one at first
        labels, info = self.look(self.WHO)
        self.assertTrue(info["accepted"], info)
        self.assertIn(list(labels), (self.WHO, [1 - w for w in self.WHO]))

    def test_one_speaker_is_never_divided(self):
        for seed in range(20):
            emb = vectors(self.V, [0] * 60, 0.04, seed)
            labels, info = dz.separate_close_voices(emb, np.full(60, 1.5), self.SEGMENTS, self.CFG)
            self.assertIsNone(labels, info)

    def test_groups_that_ignore_the_segments_are_refused(self):
        # a clear division that changes inside every segment is not turn-taking (noise, a moving microphone, ...)
        labels, info = self.look([i % 2 for i in range(60)])
        self.assertGreaterEqual(info["explained"], self.CFG.close_min_explained)
        self.assertIsNone(labels)

    def test_too_little_speech_is_not_judged(self):
        labels, info = self.look(self.WHO[:20], self.SEGMENTS[:20])
        self.assertIsNone(labels)
        self.assertFalse(info["tried"])

    def test_diarize_uses_the_second_look_and_still_only_proposes(self):
        spec = []
        for _ in range(5):
            for d, p in zip(DOCTOR_EN, PATIENT_EN):
                spec += [words(d + " please tell me", "A"), words(p + " and so on", "B")]
        t, x = build(spec)
        truth = ["A" if i % 2 == 0 else "B" for i in range(len(spec))]
        who = [0 if truth[c.segment] == "A" else 1 for c in dz.make_chunks(t["segments"], self.CFG)]
        out = dz.diarize(t, x, lambda chunks: vectors(self.V, who, 0.04))
        self.assertTrue(out["speakers"]["diarization"]["close_voices"]["accepted"])
        self.assertEqual(out["speakers"]["roles"]["status"], "proposed")
        for seg, v in zip(out["segments"], truth):
            self.assertEqual(seg["speaker"]["proposed_role"], "doctor" if v == "A" else "patient")
            self.assertEqual(seg["speaker"]["role"], "unknown")
        validate_transcript(out)


class OverlapHintTests(unittest.TestCase):
    def run_with(self, score: float, lang: str = "en") -> dict:
        t, x = build(dialogue() * 3, lang)
        with unittest.mock.patch.object(dz, "overlap_score", lambda f: score):
            return dz.diarize(t, x, fake_encoder)

    def test_a_hint_changes_nothing_but_the_hint(self):
        plain, hinted = self.run_with(-99.0), self.run_with(99.0)
        marked = [s for s in hinted["segments"] if "overlap_hint" in s["speaker"]]
        self.assertEqual(len(marked), int(0.15 * len(hinted["segments"])))  # capped
        self.assertEqual(hinted["speakers"]["diarization"]["overlap_hints"], len(marked))
        validate_transcript(hinted)
        for s in hinted["segments"]:
            s["speaker"].pop("overlap_hint", None)
        self.assertEqual(hinted["segments"], plain["segments"])

    def test_no_hint_in_a_language_where_it_was_not_measured(self):
        for lang in ("ar", "he"):
            self.assertEqual(self.run_with(99.0, lang)["speakers"]["diarization"]["overlap_hints"], 0)

    def test_highest_scores_first(self):
        self.assertEqual(dz.hinted({0: 1.0, 1: 3.0, 2: 2.0, 3: -1.0}, 0.0, 0.5), [1, 2])
        self.assertEqual(len(dz.OVERLAP_HINT["weights"]), len(dz.OVERLAP_FEATURES))


class RoleCueBoundaryTests(unittest.TestCase):
    def test_question_words_match_whole_words_only(self):
        for lang, text in (("he", "אתמול בערב בבית"), ("ar", "كمان وجع بالظهر"), ("en", "however it went away")):
            self.assertEqual(dz.role_evidence(text, lang)["doctor"], 0, text)
        for lang, text in (("he", "את מרגישה טוב"), ("ar", "كم يوم الوجع"), ("en", "how long has it been")):
            self.assertEqual(dz.role_evidence(text, lang)["doctor"], 1, text)


class SpeakerReviewTests(unittest.TestCase):
    def setUp(self):
        spec = dialogue()
        spec.insert(3, words("hello i am the nurse", "C"))
        t, x = build(spec)
        from guardrails import analyze_transcript
        self.session = ReviewSession(analyze_transcript(dz.diarize(t, x, fake_encoder)))  # pipeline order

    def review_all(self):
        from review.session import is_blocking
        for seg in self.session.segments:
            for w in seg["warnings"]:  # every required medical confirmation is decided explicitly
                if is_blocking(w) and w.get("review_status", "open") == "open":
                    self.session.confirm_warning(seg["id"], w["id"], "dr_a")
            self.session.mark_segment_reviewed(seg["id"], "dr_a")

    def test_voice_decision_covers_confident_units_only(self):
        s = self.session
        doctor_voice = s.segments[0]["speaker"]["cluster"]
        changed = s.set_speaker_role(doctor_voice, "doctor", "dr_a")
        self.assertEqual(changed, 4)
        self.assertTrue(all(x["speaker"]["status"] == "confirmed" for x in s.segments
                            if x["speaker"]["cluster"] == doctor_voice))
        self.assertEqual(s.segments[3]["speaker"]["status"], "additional_speaker")  # never decided in bulk
        self.assertEqual(s.transcript["review_log"][-1]["event"], "speaker_role_set")

    def test_correction_and_individual_decisions(self):
        s = self.session
        patient_voice = s.segments[1]["speaker"]["cluster"]
        s.set_speaker_role(patient_voice, "doctor", "dr_a")  # disagrees with the proposal: recorded as a correction
        self.assertTrue(all(x["speaker"]["status"] == "corrected" for x in s.segments
                            if x["speaker"]["cluster"] == patient_voice))
        s.set_segment_speaker("seg_0003", "unknown", "dr_a")
        self.assertEqual(s.segment("seg_0003")["speaker"]["verified_how"], "segment")
        s.set_speaker_role(patient_voice, "patient", "dr_a")  # a later voice decision never overrides a unit decision
        self.assertEqual(s.segment("seg_0003")["speaker"]["role"], "unknown")
        with self.assertRaises(ReviewError):
            s.set_segment_speaker("seg_0000", "nurse", "dr_a")

    def test_approval_needs_every_speaker_verified_and_covers_the_roles(self):
        s = self.session
        self.review_all()
        self.assertTrue(any("verified speaker" in b for b in approval_blockers(s, "dr_a")))
        for seg in s.segments:
            s.set_segment_speaker(seg["id"], seg["speaker"]["proposed_role"], "dr_a")
        self.assertEqual(approval_blockers(s, "dr_a"), [])
        before = content_sha256(s.transcript)
        changed = copy.deepcopy(s.transcript)
        changed["segments"][0]["speaker"]["role"] = "patient"
        self.assertNotEqual(content_sha256(changed), before)  # a speaker changed after approval is detected
        approved = copy.deepcopy(s.transcript)
        approved["review_status"] = "clinician_approved"
        approved["segments"][1]["speaker"]["status"] = "proposed"
        self.assertTrue(any("unverified speakers" in p for p in approval_problems(approved)))

    def test_every_unresolved_status_blocks_approval(self):
        s = self.session
        self.review_all()
        for seg in s.segments:
            s.set_segment_speaker(seg["id"], seg["speaker"]["proposed_role"], "dr_a")
        self.assertEqual(approval_blockers(s, "dr_a"), [])
        sp = s.segments[0]["speaker"]
        for status in dz.PROPOSAL_STATUSES:
            with self.subTest(status):
                kept = copy.deepcopy(sp)
                sp.update(status=status, role="unknown")
                self.assertTrue(any("verified speaker" in b for b in approval_blockers(s, "dr_a")))
                self.assertNotIn("speaker", to_team_transcript(s.transcript)["segments"][0])
                sp.clear()
                sp.update(kept)

    def test_team_contract_gets_only_verified_roles(self):
        s = self.session
        self.review_all()
        s.set_segment_speaker("seg_0000", "doctor", "dr_a")
        team = to_team_transcript(s.transcript)
        self.assertEqual(team["segments"][0]["speaker"], "doctor")
        self.assertTrue(all("speaker" not in x for x in team["segments"][1:]))  # proposals are never passed on

    def test_schema_refuses_a_role_without_verification(self):
        t = copy.deepcopy(self.session.transcript)
        t["segments"][0]["speaker"]["role"] = "doctor"  # status still "proposed": not allowed
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)


def _real_model_available() -> bool:
    try:
        import speechbrain  # noqa: F401
    except Exception:
        return False
    return (dz.model_dir() / "embedding_model.ckpt").is_file()


@unittest.skipUnless(_real_model_available(), "SpeechBrain ECAPA not installed here (isolated environment only)")
class RealModelTests(unittest.TestCase):
    def test_visit_002_two_voices_and_roles(self):
        require("arabic_visits")
        import evaluate_diarization as ed
        import evaluate_guardrails as eg
        t = eg.asr_transcript("visit_002", "whisper_turbo_mps", "sentence")
        out = dz.diarize(t, ed.load_samples("visit_002"))
        self.assertEqual(out["speakers"]["roles"]["status"], "proposed")
        truth = ed.truth_intervals("visit_002")
        for seg in out["segments"]:
            who, _ = ed.truth_at(truth, seg["start"], seg["end"])
            self.assertEqual(seg["speaker"]["proposed_role"], who, seg["id"])
        validate_transcript(out)


if __name__ == "__main__":
    unittest.main()
