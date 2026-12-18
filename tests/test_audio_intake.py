"""Audio intake: every accepted format valid / cut / damaged, limits, FFmpeg failures, and non-speech audio.

All fixtures are temporary conversions of the synthetic visit_002 recording or generated signals.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import struct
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

import recorder  # noqa: E402
import review_flow as rf  # noqa: E402
from guardrails import SOURCE, analyze_transcript  # noqa: E402
from pipeline import PipelineError, run_pipeline  # noqa: E402
from recorder import AudioLimits, AudioValidationError, ingest, probe  # noqa: E402
from review import ReviewError, ReviewSession  # noqa: E402
from speech_evidence import analyze_samples, flag_segments  # noqa: E402
from team_contract import to_team_transcript  # noqa: E402
from tests.consent_helper import consented_encounter  # noqa: E402
from tests.local_data import require  # noqa: E402
from tests.test_guardrails import make_transcript  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402
from tests.test_review_flow import ACTOR, FlowTestCase, review_everything, wait  # noqa: E402

VISIT = ROOT / "data" / "sample_audio" / "visit_002"
SECONDS = 12
RATE = 16000


def speech(seconds: float = SECONDS) -> np.ndarray:
    require("arabic_visits")  # real speech from the visit_002 recording
    data = (VISIT / "full_visit.wav").read_bytes()
    return np.frombuffer(data[data.index(b"data") + 8:], dtype="<i2")[:int(seconds * RATE)].astype(float)


def save(path: Path, samples: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes(np.clip(samples, -32768, 32767).astype("<i2").tobytes())
    return path


class FormatCase(unittest.TestCase):
    VALID = {  # name: FFmpeg options ("pipe" = written to a pipe, so the header can not state a length)
        "plain.wav": [], "stream.wav": ["pipe", "-f", "wav"], "a.mp3": [], "noheader.mp3": ["-write_xing", "0"],
        "vbr_noheader.mp3": ["-q:a", "4", "-write_xing", "0"], "a.m4a": [], "faststart.m4a": ["-movflags", "+faststart"],
        "a.webm": ["-c:a", "libopus"], "live.webm": ["pipe", "-c:a", "libopus", "-live", "1", "-f", "webm"],
        "opus.ogg": ["-c:a", "libopus"], "a.flac": []}

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name)
        source = save(cls.dir / "source.wav", speech())
        for name, options in cls.VALID.items():
            out = cls.dir / name
            base = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source)]
            if options[:1] == ["pipe"]:
                out.write_bytes(subprocess.run([*base, *options[1:], "pipe:1"], capture_output=True, check=True).stdout)
            else:
                subprocess.run([*base, *options, str(out)], check=True)

    def intake(self, path: Path, **kw):
        self.enc = consented_encounter(self.dir / "encounters")
        return ingest(path, self.enc, source_kind="upload", **kw)

    def assertRejected(self, path: Path, *codes: str, **kw):
        with self.assertRaises(AudioValidationError) as ctx:
            self.intake(path, **kw)
        self.assertIn(ctx.exception.code, codes)
        self.assertFalse(self.enc.processed_audio.exists())  # nothing that Whisper could read

    def variant(self, name: str, change) -> Path:
        out = self.dir / f"changed_{name}"
        out.write_bytes(change((self.dir / name).read_bytes()))
        return out


class CompletenessTests(FormatCase):
    def test_every_valid_format_is_accepted_and_normalized(self):
        for name in self.VALID:
            with self.subTest(name):
                before = (self.dir / name).read_bytes()
                meta = self.intake(self.dir / name)
                self.assertEqual(meta["original"]["container"], name.split(".")[-1])
                self.assertAlmostEqual(meta["processed"]["duration_s"], SECONDS, delta=0.15)
                with wave.open(str(self.enc.processed_audio)) as w:
                    self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, RATE))
                    self.assertAlmostEqual(w.getnframes() / RATE, meta["processed"]["duration_s"], places=2)
                original = self.enc.original_audio()
                self.assertEqual(original.read_bytes(), before)
                self.assertEqual((self.dir / name).read_bytes(), before)
                self.assertEqual(meta["original"]["sha256"], recorder.sha256_file(original))
                self.assertEqual(meta["processed"]["sha256"], recorder.sha256_file(self.enc.processed_audio))

    def test_streaming_wav_of_the_dataset_is_accepted(self):
        clip = VISIT / "01.wav"
        self.assertIn(b"data\xff\xff\xff\xff", clip.read_bytes()[:64])
        self.assertAlmostEqual(self.intake(clip)["processed"]["duration_s"], 2.79, delta=0.01)

    def test_cut_files_are_rejected(self):
        for name in ("plain.wav", "a.mp3", "a.m4a", "faststart.m4a", "a.webm", "live.webm", "opus.ogg", "a.flac"):
            for part in (0.5, 0.9):
                with self.subTest(name, part=part):
                    self.assertRejected(self.variant(name, lambda b: b[:int(len(b) * part)]), "incomplete", "unreadable")

    def test_damaged_files_are_rejected(self):
        def garble(data):
            rng, data = random.Random(3), bytearray(data)
            for i in range(len(data) // 2, len(data) // 2 + len(data) // 20):
                data[i] = rng.randrange(256)
            return bytes(data)
        for name in ("a.mp3", "noheader.mp3", "a.m4a", "a.webm", "live.webm", "opus.ogg", "a.flac"):
            with self.subTest(name):
                self.assertRejected(self.variant(name, garble), "incomplete", "unreadable")

    def test_documented_limits_of_the_check(self):
        """A cut file with nothing to check against is accepted, with a note where the length is unknown."""
        meta = self.intake(self.variant("noheader.mp3", lambda b: b[:len(b) // 2]))
        self.assertEqual(meta["notes"], ["length_not_verifiable"])
        self.assertIn("length_not_verifiable", self.intake(self.dir / "live.webm")["notes"])
        self.assertLess(self.intake(self.variant("stream.wav", lambda b: b[:len(b) // 2 & ~1]))["processed"]["duration_s"], 7)

    def test_wrong_sizes_in_a_wav_header(self):
        def size(value):
            def change(data):
                at = data.index(b"data") + 4
                return data[:at] + struct.pack("<I", value) + data[at + 4:]
            return change
        self.assertRejected(self.variant("plain.wav", size(32000)), "incomplete")  # claims 1 s of 12 s
        self.assertRejected(self.variant("plain.wav", size(32000 * 60)), "incomplete")  # claims 60 s
        extra = self.variant("plain.wav", lambda b: b + b"LIST\x04\x00\x00\x00INFO")  # a normal chunk after the audio
        self.assertAlmostEqual(self.intake(extra)["processed"]["duration_s"], SECONDS, delta=0.01)

    def test_content_decides(self):
        for name, ext in (("a.mp3", "wav"), ("a.webm", "mp3"), ("opus.ogg", "flac"), ("plain.wav", "m4a")):
            with self.subTest(name, named=ext):
                fake = shutil.copy(self.dir / name, self.dir / f"misnamed_{name}.{ext}")
                self.assertEqual(probe(fake).container, name.split(".")[-1])
        for name, data in (("t.wav", b"text"), ("e.mp3", b""), ("p.ogg", b"%PDF-1.7 " * 50), ("z.webm", bytes(5000))):
            with self.subTest(name):
                (self.dir / name).write_bytes(data)
                self.assertRejected(self.dir / name, "unreadable", "empty_file", "unsupported_format", "no_audio_stream")

    def test_video_without_audio(self):
        silent = self.dir / "video.m4a"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=s=32x32:d=1",
                        "-f", "mp4", str(silent)], check=True)
        self.assertRejected(silent, "no_audio_stream")


class LimitTests(FormatCase):
    def test_hidden_length_does_not_pass_the_limit(self):
        for name in ("live.webm", "stream.wav", "a.mp3"):
            with self.subTest(name):
                self.assertRejected(self.dir / name, "too_long", limits=AudioLimits(max_duration_s=5))

    def test_size_limit_and_timeout(self):
        self.assertRejected(self.dir / "plain.wav", "too_large", limits=AudioLimits(max_bytes=1000))
        self.assertRejected(self.dir / "plain.wav", "timeout", limits=AudioLimits(timeout_s=0.0001))

    def test_ffmpeg_missing_or_failing(self):
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            self.assertRejected(self.dir / "plain.wav", "ffmpeg_missing")
        real = recorder._run

        def failing(args, timeout):
            return subprocess.CompletedProcess(args, 1, b"", b"boom") if args[0] == "ffmpeg" else real(args, timeout)
        with mock.patch.object(recorder, "_run", failing):
            self.assertRejected(self.dir / "plain.wav", "conversion_failed")

    def test_endless_decoder_messages_do_not_fill_the_memory(self):
        out = recorder._run([sys.executable, "-c", "import sys; sys.stderr.write('x' * 5_000_000)"], 30)
        self.assertEqual(len(out.stderr), recorder.MAX_TOOL_OUTPUT)

    def test_impossible_numbers_in_the_metadata(self):
        for value in ("nan", "inf", "-5", "abc", None):
            with self.subTest(value):
                info = {"format": {"format_name": "wav", "duration": value},
                        "streams": [{"codec_type": "audio", "sample_rate": "inf", "channels": "nan"}]}
                with mock.patch.object(recorder, "_run", return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(info).encode(), b"")):
                    pr = probe(self.dir / "plain.wav")
                self.assertEqual((pr.duration_s, pr.sample_rate, pr.channels, pr.duration_verifiable),
                                 (None, None, None, False))


def signals() -> dict[str, np.ndarray]:
    n, rng = SECONDS * RATE, np.random.default_rng(1)
    t, s = np.arange(n) / RATE, speech()
    return {"near_silence": rng.integers(-2, 3, n).astype(float), "quiet_noise": rng.normal(size=n) * 20,
            "noise": rng.normal(size=n) * 3000, "tone": 8000 * np.sin(2 * np.pi * 440 * t),
            "hum": 1500 * np.sin(2 * np.pi * 50 * t) + rng.normal(size=n) * 60,
            "beeps": 8000 * np.sin(2 * np.pi * 880 * t) * ((t % 1) < 0.2),
            "speech": s, "quiet_speech": s * 0.01, "noisy_speech": s + rng.normal(size=n) * 600,
            "silence_around_speech": np.concatenate([np.zeros(8 * RATE), s[:6 * RATE], np.zeros(8 * RATE)])}


class SpeechEvidenceTests(unittest.TestCase):
    def test_categories(self):
        expected = {"near_silence": "none", "quiet_noise": "none", "noise": "none", "tone": "none", "hum": "none",
                    "beeps": "uncertain", "speech": "detected", "quiet_speech": "detected", "noisy_speech": "detected",
                    "silence_around_speech": "detected"}
        got = {k: analyze_samples(x.astype("<i2")).status for k, x in signals().items()}
        self.assertEqual(got, expected)

    def test_empty_and_very_short_input(self):
        for n in (0, 10, 480, 700):
            self.assertIn(analyze_samples(np.zeros(n, dtype="<i2")).status, ("none",))

    def test_no_real_segment_is_flagged(self):
        require("arabic_visits")
        for visit in ("visit_001", "visit_002"):
            folder = ROOT / "data" / "sample_audio" / visit
            data = (folder / "full_visit.wav").read_bytes()
            evidence = analyze_samples(np.frombuffer(data[data.index(b"data") + 8:], dtype="<i2"))
            segs = json.loads((folder / "whisper_turbo_mps.json").read_text(encoding="utf-8"))["segments"]
            t = {"segments": [{**s, "warnings": []} for s in segs]}
            self.assertEqual(flag_segments(t, evidence), 0)


class NonSpeechPipelineTests(FlowTestCase):
    INVENTED = {"text": " اشتركوا في القناة", "language": "ar", "segments": [{
        "id": 0, "seek": 0, "start": 9.9, "end": 11.3, "text": " اشتركوا في القناة", "tokens": [], "temperature": 0.0,
        "avg_logprob": -0.16, "compression_ratio": 0.7, "no_speech_prob": 0.0,  # real values of Whisper Turbo
        "words": [{"word": w, "start": 9.9 + i * 0.4, "end": 10.3 + i * 0.4, "probability": 0.94}
                  for i, w in enumerate((" اشتركوا", " في", " القناة"))]}]}

    def run_signal(self, name, raw=None, calls=None):
        enc = consented_encounter(self.root / "encounters")
        return enc, run_pipeline(enc, save(self.tmp / f"{name}.wav", signals()[name]), source_kind="upload",
                                 engine_factory=fake_engine_factory(raw or self.INVENTED, calls=calls))

    def test_steady_sound_never_reaches_whisper(self):
        for name in ("near_silence", "noise", "tone"):
            with self.subTest(name):
                calls = []
                with self.assertRaises(PipelineError) as ctx:
                    self.run_signal(name, calls=calls)
                self.assertEqual((ctx.exception.code, calls), ("no_detectable_speech", []))

    def reviewed(self, name, raw=None):
        ws = self.consented("upload")
        self.flow.engine_factory = fake_engine_factory(raw or self.INVENTED)
        self.flow.start(ws, save(self.tmp / "x.wav", signals()[name]), kind="upload", actor=ACTOR)
        wait(self.flow, ws)
        self.assertEqual(ws.phase, "review", ws.error)
        return ws

    def test_invented_text_needs_a_decision_and_can_be_left_out(self):
        raw = json.loads(json.dumps(self.INVENTED))  # speech from 8 s to 14 s, invented text at 2 s
        real = json.loads(json.dumps(raw["segments"][0]))
        for shift, seg, text in ((-7.9, raw["segments"][0], None), (0, real, " عندي وجع براسي")):
            seg["start"], seg["end"] = seg["start"] + shift, seg["end"] + shift
            for w, word in zip(seg["words"], (text or seg["text"]).split()):
                w.update(start=w["start"] + shift, end=w["end"] + shift, word=" " + word)
            seg["text"] = text or seg["text"]
        raw["segments"].append(real)
        raw["text"] = "".join(s["text"] for s in raw["segments"])
        ws = self.reviewed("silence_around_speech", raw)
        first, second = ws.session.segments
        kinds = [[w["type"] for w in rf.open_required(s)] for s in (first, second)]
        self.assertEqual(kinds, [["possible_hallucination"], []])
        self.assertEqual(rf.warning_kind(rf.open_required(first)[0]), "no_voice")
        self.assertEqual(self.flow.save_and_next(ws, first["id"], first["text"], True, ACTOR).code, "resolve_warnings")
        with self.assertRaises(ReviewError):
            ws.session.mark_non_speech(second["id"], ACTOR)  # only where no voice was measured
        self.assertIsNone(self.flow.mark_non_speech(ws, first["id"], ACTOR))
        self.assertEqual((first["text"], first["original_text"]), ("", "اشتركوا في القناة"))
        self.assertEqual(self.flow.save_and_next(ws, first["id"], "", True, ACTOR).code, "saved")
        review_everything(self.flow, ws)
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off")
        self.assertEqual([s["text"] for s in result.encounter.transcript["segments"]], ["عندي وجع براسي"])

    def test_uncertain_recording_is_marked_and_can_not_be_approved_when_nothing_is_left(self):
        ws = self.reviewed("beeps")
        self.assertIn("little_voice", ws.notes)
        self.assertEqual(self.audit.events(ws.encounter_id)[-1].details["segments_without_voice"], 1)
        seg = ws.session.segments[0]
        self.flow.mark_non_speech(ws, seg["id"], ACTOR)
        self.flow.save_and_next(ws, seg["id"], "", True, ACTOR)
        self.assertEqual(self.flow.blockers(ws, ACTOR, False), [("no_transcript", {})])
        self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, False)[0].code, "approval_blocked")
        self.flow.reset_segment(ws, seg["id"], ACTOR)
        self.assertEqual(seg["text"], seg["original_text"])
        self.assertEqual(len(rf.open_required(seg)), 1)  # asked again

    def test_flag_survives_edits_and_reanalysis(self):
        t = make_transcript(["اشتركوا في القناة"])
        evidence = analyze_samples(np.zeros(RATE * 3, dtype="<i2"))
        self.assertEqual(flag_segments(t, evidence), 1)
        s = ReviewSession(analyze_transcript(analyze_transcript(t)))
        s.edit_segment("seg_0000", "اشتركوا بالقناة", "dr_test")
        found = [w for w in s.segments[0]["warnings"] if w.get("source") == SOURCE and w["type"] == "possible_hallucination"]
        self.assertEqual([w["review_status"] for w in found], ["open"])
        s.mark_non_speech("seg_0000", "dr_test")
        with self.assertRaises(ValueError):
            to_team_transcript(s.to_dict())


del FlowTestCase, FormatCase

if __name__ == "__main__":
    unittest.main()
