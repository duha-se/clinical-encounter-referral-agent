"""Coherent excerpts of a PriMock57 visit for latency tests, with an exactly matching reference.

An excerpt is the first T seconds of full_visit.wav, where T is chosen at a pause that no utterance of either speaker
crosses (closest to the requested length, never inside speech). Its reference is every utterance that ends before T,
in the same order and with the same rules as ground_truth.txt. Nothing is resampled or re-encoded: the samples are the
first T*16000 samples of full_visit.wav.

    python transcription/make_excerpts.py --visit visit_010 --targets 60 180 300 480
Output: data/sample_audio/excerpts/<visit>_<T>s/{audio.wav, ground_truth.txt, metadata.json} (refuses to overwrite).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import wave
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO = PROJECT_ROOT / "data" / "sample_audio"
SR = 16000


def cut_points(utts: list[dict]) -> list[float]:
    """Times inside a pause: the middle of every gap between merged speech intervals (both speakers)."""
    spans = sorted((u["start"], u["end"]) for u in utts if u["evaluation_text"] or u["original_text"])
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [round((x[1] + y[0]) / 2, 2) for x, y in zip(merged, merged[1:]) if y[0] - x[1] >= 0.2]


def make(visit: str, target: float) -> dict:
    folder = AUDIO / visit
    utts = json.loads((folder / "reference_utterances.json").read_text(encoding="utf-8"))
    t = min(cut_points(utts), key=lambda c: abs(c - target))
    out = AUDIO / "excerpts" / f"{visit}_{int(target):03d}s"
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    with wave.open(str(folder / "full_visit.wav"), "rb") as w:
        frames = w.readframes(int(round(t * SR)))
    lines = [u["evaluation_text"] for u in utts if u["end"] <= t and u["evaluation_text"]]
    assert not any(u["start"] < t < u["end"] for u in utts), "cut inside an utterance"
    out.mkdir(parents=True)
    with wave.open(str(out / "audio.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(frames)
    (out / "ground_truth.txt").write_text("\n".join(lines), encoding="utf-8")
    meta = {"source_visit": visit, "language": "en", "requested_seconds": target, "cut_seconds": t,
            "duration_seconds": round(len(frames) / 2 / SR, 3), "lines": len(lines), "words": sum(len(x.split()) for x in lines),
            "method": "first samples of full_visit.wav up to a pause; reference = utterances ending before the cut",
            "sha256": hashlib.sha256((out / "audio.wav").read_bytes()).hexdigest(),
            "license": "PriMock57, CC BY 4.0 (see ../../PRIMOCK57_ATTRIBUTION.md); excerpt = a change to the material"}
    (out / "metadata.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    return meta


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--visit", required=True)
    p.add_argument("--targets", nargs="+", type=float, required=True)
    a = p.parse_args(argv)
    for t in a.targets:
        print(json.dumps(make(a.visit, t)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
