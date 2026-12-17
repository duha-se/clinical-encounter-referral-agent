"""Compare Whisper segments with sentence-like review units on the synthetic visits (real Whisper run).

    python transcription/evaluate_segmentation.py --out transcription/results/segmentation/phase3.json

Each visit is transcribed once; both versions are built from the same raw output, so recognition is
identical by construction and WER can not change. Reference boundaries are exact: each visit is the
concatenation of single-speaker clips (01.wav, 02.wav, ...), so every clip border is a true utterance border.
Some clips hold several sentences; a unit that ends inside a clip is therefore not necessarily wrong.
Existing benchmark files are never written; an existing --out file is refused.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from asr_engine import EngineConfig, WhisperEngine  # noqa: E402
from guardrails import analyze_transcript  # noqa: E402
from sentence_segmentation import build_units  # noqa: E402
from transcribe import build_transcript  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VISITS = ("visit_001", "visit_002")


def clip_borders(folder: Path) -> np.ndarray:
    """Start time of every clip after the first inside full_visit.wav.

    visit_001/002 are the clips back to back; later visits may put silence between them, recorded in
    metadata.json as full_visit.gap_seconds_between_clips (border = start of the next clip)."""
    lengths = []
    for clip in sorted(folder.glob("[01][0-9].wav")):
        data = clip.read_bytes()  # visit_001/002 have streaming headers without a length: count the bytes
        lengths.append((len(data) - data.index(b"data") - 8) // 2)
    meta = folder / "metadata.json"
    gap = json.loads(meta.read_text(encoding="utf-8")).get("full_visit", {}).get("gap_seconds_between_clips", 0) \
        if meta.exists() else 0
    return np.cumsum(lengths)[:-1] / 16000 + gap * np.arange(1, len(lengths))


def describe(t: dict, borders: np.ndarray) -> dict:
    segs = t["segments"]
    seconds = [s["end"] - s["start"] for s in segs]
    starts = np.array([s["start"] for s in segs[1:]])
    error = [float(np.abs(starts - b).min()) for b in borders]
    matched = {int(np.abs(starts - b).argmin()) for b in borders}
    warnings = [w for s in segs for w in s["warnings"] if w.get("source") == "guardrails"]
    words = [len(s["words"]) for s in segs]
    return {
        "segments": len(segs), "words": sum(words), "mean_words": round(statistics.mean(words), 2),
        "segments_up_to_3_words": sum(n <= 3 for n in words),
        "seconds": {"mean": round(statistics.mean(seconds), 2), "median": round(statistics.median(seconds), 2),
                    "min": round(min(seconds), 2), "max": round(max(seconds), 2)},
        "utterance_borders": len(borders),
        "borders_kept_within_0.3s": sum(e <= 0.3 for e in error),
        "border_error_seconds": {"mean": round(statistics.mean(error), 3), "max": round(max(error), 3)},
        "cuts_inside_an_utterance": len(starts) - len(matched),
        "ordered_without_overlap": all(a["end"] <= b["start"] + 0.01 for a, b in zip(segs, segs[1:])),
        "with_word_confidence": sum(s["confidence"]["mean_word_probability"] is not None for s in segs),
        "lowest_mean_word_probability": min(s["confidence"]["mean_word_probability"] for s in segs),
        "warnings": dict(sorted(Counter(w["type"] for w in warnings).items())),
        "warnings_required": sum(w["requires_confirmation"] for w in warnings),
        "polarity": sorted(f"{(w['details'].get('term') or w['details'].get('allergen') or {}).get('term_id')}"
                           f"={w['details']['polarity']}" for w in warnings if w["details"].get("polarity") in ("negated", "uncertain")),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True)
    p.add_argument("--device", default="auto", choices=("auto", "mps", "cpu"))
    p.add_argument("--visits", nargs="+", default=list(VISITS), help="visit folders under data/sample_audio")
    a = p.parse_args(argv)
    out = Path(a.out)
    if out.exists():
        p.error(f"output already exists: {out}")
    engine, report = WhisperEngine(EngineConfig(model="turbo", device=a.device, language="ar")), {}
    for visit in a.visits:
        folder = PROJECT_ROOT / "data" / "sample_audio" / visit
        result = engine.transcribe(folder / "full_visit.wav")
        runs = []
        for _ in range(20):
            started = time.perf_counter()
            build_units(result.raw["segments"], "ar", result.audio.duration_seconds)
            runs.append(time.perf_counter() - started)
        plain = analyze_transcript(build_transcript(result, visit, data_classification="synthetic"))
        units = analyze_transcript(build_transcript(result, visit, data_classification="synthetic", segmentation="sentence"))
        squash = lambda t: [w["text"] for s in t["segments"] for w in s["words"]]  # noqa: E731
        report[visit] = {
            "device": result.device_used, "fallbacks": [f.to_dict() for f in result.fallbacks],
            "transcribe_seconds": round(result.transcribe_seconds, 2),
            "segmentation_milliseconds_median": round(1000 * statistics.median(runs), 2),
            "recognized_words_identical": squash(plain) == squash(units),
            "recognized_text_identical": " ".join(s["text"] for s in plain["segments"]).split()
            == " ".join(s["text"] for s in units["segments"]).split() == result.raw["text"].split(),
            "whisper_segments": describe(plain, clip_borders(folder)), "review_units": describe(units, clip_borders(folder)),
            "joined": [{"text": s["text"], "because": s["source"]["joined_because"]}
                       for s in units["segments"] if s["source"]["joined_because"]],
        }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
