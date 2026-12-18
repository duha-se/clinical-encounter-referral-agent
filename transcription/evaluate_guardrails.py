"""Run the medical guardrails on the stored synthetic visits, without running Whisper again.

Two inputs per visit:
  asr        the stored raw Whisper output (data/sample_audio/<visit>/<prediction>.json), turned into a transcript
             exactly as the pipeline does it (build_transcript, sentence segmentation by default)
  reference  ground_truth.txt, one segment per line (one turn). Recognition errors are absent here, so every
             wrong warning in this mode is a guardrail error, not an ASR error.

For every warning it records the segment, type, text, polarity, term and whether confirmation is required; and,
in reference mode, whether the clinically expected polarity of each finding listed in
transcription/results/guardrails/expected_findings.json is reported.

    python transcription/evaluate_guardrails.py --out transcription/results/guardrails/<name>.json
    python transcription/evaluate_guardrails.py --compare before.json after.json

Nothing is written except --out (refused if it exists). The stored outputs are read, never modified.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from asr_engine import ASRResult, AudioInfo, LanguageDecision  # noqa: E402
from guardrails import GUARDRAILS_VERSION, analyze_transcript  # noqa: E402
from transcribe import build_transcript  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO = PROJECT_ROOT / "data" / "sample_audio"
VISITS = ("visit_001", "visit_002", "visit_003")
DECODING = {"task": "transcribe", "beam_size": 5, "best_of": 5, "word_timestamps": True,
            "condition_on_previous_text": True, "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)}


def visit_language(visit: str) -> str:
    meta = AUDIO / visit / "metadata.json"
    return (json.loads(meta.read_text(encoding="utf-8")).get("language") or "ar") if meta.exists() else "ar"


def asr_transcript(visit: str, prediction: str, segmentation: str) -> dict:
    folder = AUDIO / visit
    raw = json.loads((folder / f"{prediction}.json").read_text(encoding="utf-8"))
    duration = max(s["end"] for s in raw["segments"])
    result = ASRResult(
        raw=raw, audio=AudioInfo(path=folder / "full_visit.wav", samples=np.zeros(0, dtype=np.float32),
                                 sha256="0" * 64, duration_seconds=duration),
        language=LanguageDecision(mode="explicit", code=visit_language(visit)),
        model="large-v3" if "large_v3" in prediction else "turbo", device_requested="cpu",
        device_used="cpu", decode_options=dict(DECODING), fallbacks=[], runtime_workarounds=[],
        model_cache_hit=True, load_seconds=0.0, transcribe_seconds=0.0)
    return build_transcript(result, f"{visit}_{prediction}".replace("/", "_"), data_classification="synthetic",
                            created_at="2026-12-17T00:00:00+00:00", segmentation=segmentation)


def reference_transcript(visit: str) -> dict:
    lang = visit_language(visit)
    lines = [ln.strip() for ln in (AUDIO / visit / "ground_truth.txt").read_text(encoding="utf-8").splitlines()
             if ln.strip()]
    t, segs = 0.0, []
    for i, line in enumerate(lines):
        tokens = line.split()
        words = [{"text": w, "start": round(t + k * 0.4, 3), "end": round(t + (k + 1) * 0.4, 3),
                  "probability": 0.99} for k, w in enumerate(tokens)]
        segs.append({"id": f"seg_{i:04d}", "start": round(t, 3), "end": round(t + len(tokens) * 0.4, 3),
                     "text": line, "lang": lang, "lang_source": "explicit", "corrected": False,
                     "original_text": line,
                     "confidence": {"avg_logprob": -0.1, "no_speech_prob": 0.0, "compression_ratio": 1.2,
                                    "temperature": 0.0, "mean_word_probability": 0.99, "min_word_probability": 0.99},
                     "words": words, "warnings": []})
        t += len(tokens) * 0.4 + 0.5
    return {
        "schema_version": "0.1.0", "encounter_id": f"{visit}_reference".replace("/", "_"), "created_at": "2026-12-17T00:00:00+00:00",
        "data_classification": "synthetic", "review_status": "pending_review",
        "language": {"mode": "explicit", "code": lang, "scope": "recording", "detection_probabilities": None,
                     "detected_outside_supported": None},
        "audio": {"file": "reference.wav", "sha256": "0" * 64, "duration_seconds": round(t + 1, 3),
                  "sample_rate_hz": 16000},
        "asr": {"engine": "openai-whisper", "engine_version": "reference-text", "model": "turbo",
                "device_requested": "cpu", "device_used": "cpu", "precision": "fp32", "decoding": {"task": "transcribe"},
                "fallbacks": [], "runtime_workarounds": [], "raw_text": " " + " ".join(lines)},
        "segments": segs}


def describe(t: dict) -> dict:
    rows = []
    for s in t["segments"]:
        for w in s["warnings"]:
            if w.get("source") != "guardrails":
                continue
            d = w.get("details") or {}
            term = d.get("term") or d.get("allergen") or {}
            rows.append({"segment": s["id"], "segment_text": s["text"], "type": w["type"], "severity": w["severity"],
                         # a finding attributed to another person (guardrails >= 0.5.0) is not the patient's
                         # affirmed finding; it is reported as "other_person" whatever its polarity
                         "text": w["text"], "polarity": "present" if w["type"] == "critical_value" else (
                             "other_person" if d.get("experiencer") == "other_person" else d.get("polarity")),
                         "term_id": f"value:{d.get('category')}" if w["type"] == "critical_value" else term.get("term_id"),
                         "category": d.get("category"), "statement": d.get("statement_type"),
                         "requires_confirmation": bool(w.get("requires_confirmation")),
                         "message": w.get("message")})
    return {"summary": t["guardrails"]["summary"], "warnings": rows}


EXPECTED = PROJECT_ROOT / "transcription" / "results" / "guardrails" / "expected_findings.json"


def expectation_check(visit: str, t: dict, rows: list[dict], expected: Path = EXPECTED) -> list[dict]:
    """Clinically expected polarity per reference turn (expected_findings*.json, written from the reference text).
    expected "question": the term is reported with statement_type question / possible_question."""
    if not expected.exists():
        return []
    spec = json.loads(expected.read_text(encoding="utf-8")).get(visit, [])
    ids = [s["id"] for s in t["segments"]]
    out = []
    for e in spec:
        seg = ids[e["turn"] - 1]
        tid, want = e["term_id"], e["expected"]
        match = (lambda r: str(r["term_id"]).startswith("value:")) if tid == "value:any" else (lambda r: r["term_id"] == tid)
        seen = sorted({str(r["polarity"]) for r in rows if r["segment"] == seg and match(r)})
        if want == "question":
            seen = sorted({str(r["statement"]) for r in rows if r["segment"] == seg and match(r)})
            ok = bool(seen) and all(x in ("question", "possible_question") for x in seen)
        elif want == "absent":
            ok = not seen
        elif want == "present":
            ok = bool(seen)
        elif want.startswith("not:"):
            ok = want[4:] not in seen
        else:
            ok = want in seen
        out.append({**e, "reported": seen, "ok": ok})
    return out


def run(visits, prediction: str, segmentation: str, expected: Path = EXPECTED) -> dict:
    report = {"guardrails_version": GUARDRAILS_VERSION, "prediction": prediction, "segmentation": segmentation,
              "visits": {}}
    for visit in visits:
        entry = {}
        for mode, transcript in (("asr", asr_transcript(visit, prediction, segmentation)),
                                 ("reference", reference_transcript(visit))):
            analyzed = analyze_transcript(transcript)
            d = describe(analyzed)
            d["expectations"] = expectation_check(visit, analyzed, d["warnings"], expected) if mode == "reference" else []
            entry[mode] = d
        report["visits"][visit] = entry
    return report


def _key(r: dict) -> tuple:
    return (r["segment_text"], r["type"], r["text"], r["polarity"], r["term_id"], r["requires_confirmation"])


def compare(before: dict, after: dict) -> dict:
    out = {"before_version": before["guardrails_version"], "after_version": after["guardrails_version"], "visits": {}}
    for visit, modes in after["visits"].items():
        out["visits"][visit] = {}
        for mode, d in modes.items():
            old = before["visits"].get(visit, {}).get(mode, {"warnings": [], "summary": {}})
            a, b = {_key(r) for r in old["warnings"]}, {_key(r) for r in d["warnings"]}
            out["visits"][visit][mode] = {
                "summary_before": old.get("summary"), "summary_after": d["summary"],
                "removed": [dict(zip(("segment_text", "type", "text", "polarity", "term_id", "required"), k))
                            for k in sorted(a - b, key=str)],
                "added": [dict(zip(("segment_text", "type", "text", "polarity", "term_id", "required"), k))
                          for k in sorted(b - a, key=str)],
                "unchanged": len(a & b)}
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out")
    p.add_argument("--visits", nargs="+", default=list(VISITS))
    p.add_argument("--prediction", default="whisper_turbo")
    p.add_argument("--segmentation", default="sentence", choices=("sentence", "whisper"))
    p.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    p.add_argument("--expected", type=Path, default=EXPECTED, help="expected findings file (default: Arabic visits)")
    a = p.parse_args(argv)
    if a.compare:
        result = compare(*(json.loads(Path(f).read_text(encoding="utf-8")) for f in a.compare))
    else:
        result = run(a.visits, a.prediction, a.segmentation, a.expected)
    if a.out:
        out = Path(a.out)
        if out.exists():
            p.error(f"output already exists: {out}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1)[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
