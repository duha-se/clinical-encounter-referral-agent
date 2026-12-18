"""Trailing empty, zero-duration Whisper segments (rule trailing_empty_zero_duration_v1).

Whisper sometimes ends its output with segments that have no text, no words and start == end, often with a
start BEFORE the previous segment. Before the fix they made validation fail ("segments not in time order") and
the whole transcript was lost. Only such a run at the end of the output is removed; everything else is kept
and validated exactly as before. The shapes below are taken from real outputs
(english/latency/mlx_fp16_greedy_wt/visit_009.*, ow_mps_fp32_beam5_wt/visit_010_480s.run0_ac.json).
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))

from asr_engine import ASRResult, EngineConfig, LanguageDecision, load_audio  # noqa: E402
from transcribe import (  # noqa: E402
    TRAILING_EMPTY_RULE,
    TranscriptValidationError,
    build_transcript,
    split_trailing_empty_segments,
    validate_transcript,
)


def seg(text, start, end, *, words=True, temperature=0.0, avg_logprob=-0.2, no_speech_prob=0.01):
    ws = []
    if words and text.strip():
        parts = text.split()
        step = (end - start) / len(parts)
        ws = [{"word": " " + w, "start": start + k * step, "end": start + (k + 1) * step, "probability": 0.9}
              for k, w in enumerate(parts)]
    return {"id": 0, "seek": 0, "start": start, "end": end, "text": (" " + text) if text.strip() else text,
            "tokens": [], "temperature": temperature, "avg_logprob": avg_logprob, "compression_ratio": 1.1,
            "no_speech_prob": no_speech_prob, "words": ws}


def raw_of(segs):
    return {"text": "".join(s["text"] for s in segs), "segments": segs, "language": "en"}


SPEECH = [seg("No chest pain at all.", 0.0, 1.5), seg("Ibuprofen 400 milligrams two times a day.", 1.7, 3.6)]
# the real tail shape: several empty zero-duration segments at the audio end, the last one earlier in time
TAIL = [seg("", 3.98, 3.98, temperature=1.0, avg_logprob=-0.51, no_speech_prob=8e-12),
        seg("", 3.98, 3.98, temperature=1.0, avg_logprob=-0.51, no_speech_prob=8e-12),
        seg("", 3.96, 3.96, temperature=1.0, avg_logprob=-3.0, no_speech_prob=1.8e-10)]


class TrailingEmptySegmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.wav = Path(cls.tmp.name) / "a.wav"
        with wave.open(str(cls.wav), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000 * 4)  # 4.0 s

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def build(self, segs, segmentation="whisper"):
        raw = raw_of(copy.deepcopy(segs))
        result = ASRResult(raw=raw, audio=load_audio(self.wav), language=LanguageDecision("explicit", "en"),
                           model="turbo", device_requested="auto", device_used="cpu",
                           decode_options=EngineConfig(model="turbo").decode_options("en"), fallbacks=[],
                           runtime_workarounds=[], model_cache_hit=False, load_seconds=1.0, transcribe_seconds=2.0)
        before = copy.deepcopy(result.raw)
        t = build_transcript(result, "enc_trailing", created_at="2026-12-18T00:00:00+00:00",
                             segmentation=segmentation)
        self.assertEqual(result.raw, before, "the raw ASR output must not be modified")
        return t

    # --- the fix --------------------------------------------------------------------------------------- #
    def test_trailing_empty_zero_duration_segments_are_removed_and_recorded(self):
        t = self.build(SPEECH + TAIL)
        validate_transcript(t)  # failed before the fix: segments not in time order
        self.assertEqual([s["text"] for s in t["segments"]],
                         ["No chest pain at all.", "Ibuprofen 400 milligrams two times a day."])
        removed = t["asr"]["removed_segments"]
        self.assertEqual([r["index"] for r in removed], [2, 3, 4])
        self.assertEqual({r["reason"] for r in removed}, {TRAILING_EMPTY_RULE})
        self.assertEqual([r["start"] for r in removed], [3.98, 3.98, 3.96])
        self.assertEqual(removed[2]["avg_logprob"], -3.0)

    def test_kept_segments_are_identical_to_a_build_without_the_tail(self):
        with_tail, without = self.build(SPEECH + TAIL), self.build(SPEECH)
        self.assertEqual(with_tail["segments"], without["segments"])  # timestamps, words, confidence, text
        self.assertEqual(with_tail["asr"]["raw_text"], without["asr"]["raw_text"])
        self.assertNotIn("removed_segments", without["asr"])

    def test_sentence_segmentation_uses_the_kept_segments(self):
        t = self.build(SPEECH + TAIL, segmentation="sentence")
        validate_transcript(t)
        self.assertEqual(len(t["segmentation"]["whisper_segments"]), 2)
        self.assertEqual(len(t["asr"]["removed_segments"]), 3)

    def test_whitespace_only_text_counts_as_empty(self):
        t = self.build(SPEECH + [seg("  ", 3.98, 3.98)])
        validate_transcript(t)
        self.assertEqual(len(t["asr"]["removed_segments"]), 1)

    # --- what must NOT be removed -------------------------------------------------------------------- #
    def test_empty_segment_between_real_segments_is_kept(self):
        segs = [SPEECH[0], seg("", 1.6, 1.6), SPEECH[1]]
        kept, removed = split_trailing_empty_segments(segs)
        self.assertEqual((len(kept), removed), (3, []))
        self.assertNotIn("removed_segments", self.build(segs)["asr"])

    def test_trailing_segment_with_text_is_kept_and_still_rejected(self):
        t = self.build(SPEECH + [seg("thank you", 3.0, 3.0)])  # zero duration but has text: not removed
        self.assertNotIn("removed_segments", t["asr"])
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)

    def test_trailing_segment_with_words_but_empty_text_is_kept(self):
        s = seg("", 3.98, 3.98)
        s["words"] = [{"word": " pain", "start": 3.98, "end": 3.98, "probability": 0.4}]
        kept, removed = split_trailing_empty_segments(SPEECH + [s])
        self.assertEqual((len(kept), removed), (3, []))

    def test_trailing_empty_segment_with_duration_is_kept(self):
        kept, removed = split_trailing_empty_segments(SPEECH + [seg("", 3.7, 3.9)])
        self.assertEqual((len(kept), removed), (3, []))

    def test_content_beyond_the_audio_end_is_still_rejected(self):
        # real case: hallucinated words after the end of the audio, then an empty tail
        segs = SPEECH + [seg("You", 4.9, 5.4), seg("", 3.96, 3.96)]
        t = self.build(segs)
        self.assertEqual(len(t["asr"]["removed_segments"]), 1)
        with self.assertRaises(TranscriptValidationError) as cm:
            validate_transcript(t)
        self.assertIn("beyond audio duration", str(cm.exception))

    def test_only_the_suffix_is_removed(self):
        segs = SPEECH[:1] + [seg("", 1.5, 1.5)] + SPEECH[1:] + TAIL
        kept, removed = split_trailing_empty_segments(segs)
        self.assertEqual((len(kept), len(removed)), (3, 3))

    # --- schema ---------------------------------------------------------------------------------------- #
    def test_schema_refuses_a_removed_segment_with_text(self):
        t = self.build(SPEECH + TAIL)
        t["asr"]["removed_segments"][0]["text"] = "chest pain"
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)

    def test_schema_refuses_an_unknown_reason(self):
        t = self.build(SPEECH + TAIL)
        t["asr"]["removed_segments"][0]["reason"] = "looked_wrong"
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)


if __name__ == "__main__":
    unittest.main()
