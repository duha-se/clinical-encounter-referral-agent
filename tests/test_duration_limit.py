"""Phase 7b: the 10-minute (600 s) maximum recording length.

Recordings up to 600 s are accepted complete (no sample lost, original kept); longer ones are refused with the code
"too_long" before anything is stored, also when the container hides its length. No Whisper model is run.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import recorder  # noqa: E402
from recorder import DEFAULT_LIMITS, AudioValidationError, ingest, probe  # noqa: E402
from tests.consent_helper import consented_encounter  # noqa: E402

SR = 16000


def write_wav(path: Path, seconds: float, *, streaming: bool = False) -> Path:
    n = int(round(seconds * SR))
    t = np.arange(n) / SR
    x = (3000 * np.sin(2 * np.pi * 220 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.5 * t))).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(x.tobytes())
    if streaming:  # header without lengths, as browsers / the Arabic dataset write it
        data = bytearray(path.read_bytes())
        data[4:8] = b"\xff\xff\xff\xff"
        data[data.index(b"data") + 4:data.index(b"data") + 8] = b"\xff\xff\xff\xff"
        path.write_bytes(bytes(data))
    return path


def samples(path: Path) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype="<i2")


class DurationLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.files = {s: write_wav(cls.dir / f"{s}.wav", s) for s in (599.0, 600.0, 601.0)}
        cls.files["601_streaming"] = write_wav(cls.dir / "601s.wav", 601.0, streaming=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(cls.files[601.0]), "-b:a", "32k",
                        str(cls.dir / "601.mp3")], check=True)
        cls.files["601_mp3"] = cls.dir / "601.mp3"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_default_limit_is_ten_minutes(self):
        self.assertEqual(DEFAULT_LIMITS.max_duration_s, 600.0)

    def test_599_and_600_seconds_are_accepted_complete(self):
        for seconds in (599.0, 600.0):
            with self.subTest(seconds):
                src = self.files[seconds]
                enc = consented_encounter(self.dir / f"enc_{int(seconds)}")
                meta = ingest(src, enc, source_kind="upload")
                processed = samples(enc.processed_audio)
                self.assertEqual(len(processed), int(seconds * SR))  # nothing cut
                self.assertTrue(np.array_equal(processed, samples(src)))
                self.assertEqual(meta["original"]["sha256"], hashlib.sha256(src.read_bytes()).hexdigest())

    def test_601_seconds_is_refused_before_storing(self):
        for key in (601.0, "601_streaming", "601_mp3"):
            with self.subTest(key):
                enc = consented_encounter(self.dir / f"enc_refused_{key}")
                with self.assertRaises(AudioValidationError) as ctx:
                    ingest(self.files[key], enc, source_kind="upload")
                self.assertEqual(ctx.exception.code, "too_long")
                self.assertFalse(enc.processed_audio.exists())  # never a shortened copy

    def test_probe_reports_too_long(self):
        with self.assertRaises(AudioValidationError) as ctx:
            probe(self.files[601.0])
        self.assertEqual(ctx.exception.code, "too_long")
        probe(self.files[600.0])

    def test_clear_message_in_three_languages(self):
        import json
        for lang, needle in (("en", "10 minutes"), ("ar", "10 دقائق"), ("he", "10 דקות")):
            msg = json.loads((ROOT / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))["review"]["err"]["too_long"]
            self.assertIn(needle, msg)


if __name__ == "__main__":
    unittest.main()
