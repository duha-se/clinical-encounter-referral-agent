"""Read-only access to the original recording and exact segment extraction.

The original file is opened read-only and never rewritten. Segment clips are
returned as in-memory arrays (sample_rate, int16 samples) suitable for any
player; nothing is written next to the original audio.
"""

from __future__ import annotations

import hashlib
import math
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


class AudioError(ValueError):
    pass


@dataclass
class AudioSource:
    path: Path
    sample_rate: int
    channels: int
    samples: np.ndarray = field(repr=False)  # int16, shape (n,) or (n, channels)
    sha256: str

    @property
    def duration_seconds(self) -> float:
        return len(self.samples) / self.sample_rate

    @classmethod
    def open(cls, path: str | Path) -> "AudioSource":
        p = Path(path)
        if not p.is_file():
            raise AudioError(f"Audio file not found: {p}")
        try:
            with wave.open(str(p), "rb") as w:
                if w.getsampwidth() != 2:
                    raise AudioError("Only 16-bit PCM WAV is supported by the review player")
                rate, channels = w.getframerate(), w.getnchannels()
                frames = w.readframes(w.getnframes())
        except (wave.Error, EOFError) as exc:
            raise AudioError(f"Not a readable PCM WAV file: {p}") from exc
        samples = np.frombuffer(frames, dtype="<i2")
        if channels > 1:
            samples = samples.reshape(-1, channels)
        if len(samples) == 0:
            raise AudioError(f"Audio contains no samples: {p}")
        return cls(p, rate, channels, samples.copy(), hashlib.sha256(p.read_bytes()).hexdigest())

    def sample_range(self, start: float, end: float, pad: float = 0.0) -> tuple[int, int]:
        """Sample indices [first, last) covering [start - pad, end + pad], clamped to the file."""
        if start is None or end is None or math.isnan(start) or math.isnan(end):
            raise AudioError("Segment timestamps are missing")
        if end < start:
            raise AudioError(f"Invalid interval: end {end} < start {start}")
        if pad < 0:
            raise AudioError("pad must be >= 0")
        if start > self.duration_seconds:
            raise AudioError(f"Interval starts after the end of the audio ({start} > {self.duration_seconds:.3f})")
        first = max(0, math.floor((start - pad) * self.sample_rate))
        last = min(len(self.samples), math.ceil((end + pad) * self.sample_rate))
        if last <= first:
            raise AudioError("Interval is empty")
        return first, last

    def extract(self, start: float, end: float, pad: float = 0.0) -> tuple[int, np.ndarray]:
        first, last = self.sample_range(start, end, pad)
        return self.sample_rate, self.samples[first:last].copy()

    def extract_segment(self, segment: dict, pad: float = 0.0) -> tuple[int, np.ndarray]:
        return self.extract(segment["start"], segment["end"], pad)

    def matches(self, sha256: str) -> bool:
        return self.sha256 == sha256
