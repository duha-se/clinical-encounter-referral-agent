"""Is there a human voice in this audio? A conservative, deterministic check on the samples.

Whisper writes fluent text for silence, noise and tones ("اشتركوا في القناة", "Thank you."), with word
probabilities above 0.9 and no_speech_prob near 0, so its own signals can not reveal it. This module
measures voiced speech in the audio instead: frames whose waveform repeats at a human pitch
(80-400 Hz) with several harmonics, in runs whose pitch moves smoothly. The measure does not depend on
loudness: quiet speech counts like loud speech.

It is evidence, not a speech recognizer, and it only ever asks for attention:
  none       no voiced speech AND an unchanging sound level (silence, hum, steady tone or noise).
             The recording is refused before Whisper runs.
  uncertain  almost no voiced speech, but the level changes: beeps, knocks, or whispering, which has no
             pitch. It is transcribed, and every segment needs an explicit decision.
  detected   voiced speech was found. Single segments without any are still flagged.
It can not tell who is speaking, and singing, a TV or an animal can look like speech.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RATE, FRAME, HOP, NFFT = 16000, 480, 160, 1024    # 30 ms frames every 10 ms
SECONDS_PER_FRAME = HOP / RATE
MIN_RMS = 1.5                      # below this a 16-bit frame holds only rounding noise
PERIODICITY = 0.6
MAX_SINGLE_PEAK = 0.85             # more energy in one spectral peak = a pure tone, not a voice
MIN_RUN_FRAMES, MAX_PITCH_STEP = 5, 0.12  # 50 ms; octaves between neighbouring frames
STEADY_LEVEL_DB = 6.0
MIN_RECORDING_SECONDS = 0.5        # shorter total voice = uncertain
MIN_SEGMENT_SECONDS = 0.1          # the shortest real segment of the synthetic visits has 0.2 s
SEGMENT_MARGIN = 0.2               # Whisper's times are off by up to about 0.3 s


@dataclass
class SpeechEvidence:
    voiced: np.ndarray             # one bool per 10 ms
    level_range_db: float

    @property
    def seconds(self) -> float:
        return round(float(self.voiced.sum()) * SECONDS_PER_FRAME, 2)

    @property
    def status(self) -> str:
        if self.seconds >= MIN_RECORDING_SECONDS:
            return "detected"
        return "none" if self.seconds < MIN_SEGMENT_SECONDS and self.level_range_db < STEADY_LEVEL_DB else "uncertain"

    def between(self, start: float, end: float, margin: float = SEGMENT_MARGIN) -> float:
        a = max(0, int((start - margin) / SECONDS_PER_FRAME))
        b = max(a, int((end + margin) / SECONDS_PER_FRAME))
        return round(float(self.voiced[a:b].sum()) * SECONDS_PER_FRAME, 2)

    def to_dict(self) -> dict:
        return {"status": self.status, "voiced_seconds": self.seconds, "level_range_db": round(self.level_range_db, 1)}


def _frames(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(rms, voiced candidate, pitch) per frame; in blocks, so an hour of audio needs little memory."""
    count = max(0, 1 + (len(samples) - FRAME) // HOP)
    rms, ok, pitch = np.zeros(count), np.zeros(count, bool), np.ones(count)
    window = np.hanning(FRAME)
    window_ac = np.fft.irfft(np.abs(np.fft.rfft(window, NFFT)) ** 2, NFFT)[:FRAME]
    low, high = RATE // 400, RATE // 80
    for first in range(0, count, 4000):
        last = min(count, first + 4000)
        index = np.arange(FRAME)[None] + HOP * np.arange(first, last)[:, None]
        x = samples[index].astype(np.float64)
        x -= x.mean(axis=1, keepdims=True)
        rms[first:last] = np.sqrt((x ** 2).mean(axis=1))
        power = np.abs(np.fft.rfft(x * window, NFFT)) ** 2
        ac = np.fft.irfft(power, NFFT)[:, :FRAME]
        ratio = ac[:, low:high] / np.maximum(ac[:, :1], 1e-9) / (window_ac[low:high] / window_ac[0])
        lag = ratio.argmax(axis=1)
        rows = np.arange(last - first)
        peak = power.argmax(axis=1)
        near = np.clip(peak[:, None] + np.arange(-3, 4)[None], 0, power.shape[1] - 1)
        single = np.take_along_axis(power, near, axis=1).sum(axis=1) / np.maximum(power.sum(axis=1), 1e-9)
        ok[first:last] = (rms[first:last] > MIN_RMS) & (ratio[rows, lag] > PERIODICITY) & (single < MAX_SINGLE_PEAK)
        pitch[first:last] = RATE / (lag + low)
    return rms, ok, pitch


def analyze_samples(samples: np.ndarray) -> SpeechEvidence:
    """`samples`: int16 mono at 16 kHz."""
    rms, ok, pitch = _frames(np.asarray(samples))
    voiced = np.zeros(len(ok), bool)
    smooth = np.r_[False, ok[1:] & ok[:-1] & (np.abs(np.diff(np.log2(pitch))) < MAX_PITCH_STEP)] if len(ok) else ok
    start = None
    for i in range(len(ok) + 1):  # keep only runs in which the pitch moves smoothly
        if start is None:
            start = i if i < len(ok) and ok[i] else None
        elif i == len(ok) or not smooth[i]:
            if i - start >= MIN_RUN_FRAMES:
                voiced[start:i] = True
            start = i if i < len(ok) and ok[i] else None
    level = 20 * np.log10(np.maximum(rms, 0.5))
    return SpeechEvidence(voiced, float(np.percentile(level, 95) - np.percentile(level, 10)) if len(level) else 0.0)


def analyze_wav_speech(path: str | Path) -> SpeechEvidence:
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise ValueError("speech evidence needs 16 kHz mono 16-bit WAV")
        return analyze_samples(np.frombuffer(w.readframes(w.getnframes()), dtype="<i2"))


def flag_segments(transcript: dict, evidence: SpeechEvidence) -> int:
    """Add a technical `possible_hallucination` flag to segments without a voice in their audio. The text is
    not changed; guardrails.py turns the flag into a required review item. Returns the number of flags."""
    flagged = 0
    for seg in transcript["segments"]:
        heard = evidence.between(seg["start"], seg["end"])
        if evidence.status == "detected" and heard >= MIN_SEGMENT_SECONDS:
            continue
        seg["warnings"].append({
            "type": "possible_hallucination", "severity": "warning", "source": "asr_engine",
            "message": "Little or no human voice was found in the audio of this segment; the text may be invented.",
            "details": {"voiced_seconds": heard, "recording_status": evidence.status,
                        "recording_voiced_seconds": evidence.seconds}})
        flagged += 1
    return flagged
