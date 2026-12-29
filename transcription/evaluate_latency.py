"""Accuracy of the latency configurations (Phase 7b), against the human references and against the baseline.

For every saved output of transcription/latency_benchmark.py (<dir>/<config>/<stem>.run<k><tag>.json):
  * raw / normalized WER and CER (English normalizer), substitutions / deletions / insertions
  * critical terms (full visits only: data/sample_audio/<visit>/critical_terms.json), meaning-changing errors
  * hallucination signals: insertions, empty or repeated segments, text after the end of speech
  * timestamps: segments in time order, words inside their segment, word starts compared with the baseline
    (median / 95th percentile absolute difference over words matched by alignment)
  * confidence: share of words with a probability
  * pipeline acceptance: build_transcript + analyze_transcript + validation (as run_pipeline does)

    python transcription/evaluate_latency.py --dir transcription/results/english/latency --baseline ow_cpu_fp32_beam5_wt
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import re
import statistics
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluate import compute_metrics, evaluate_terms, visit_language  # noqa: E402
from text_normalization import DEFAULT_CONFIG, normalize_text, normalize_whitespace  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO = PROJECT_ROOT / "data" / "sample_audio"
_RUN = re.compile(r"^(?P<stem>.+)\.run(?P<k>\d+)(?P<tag>.*)\.json$")


def reference_for(stem: str) -> tuple[str, list[dict], float, str]:
    """Reference text, critical terms, audio duration and language (metadata.json "language", default ar)."""
    folder = AUDIO / "excerpts" / stem if (AUDIO / "excerpts" / stem).exists() else AUDIO / stem
    ref = (folder / "ground_truth.txt").read_text(encoding="utf-8")
    terms_path = folder / "critical_terms.json"
    terms = json.loads(terms_path.read_text(encoding="utf-8"))["terms"] if terms_path.exists() else []
    meta_path = folder / "metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    duration = meta.get("duration_seconds") or (meta.get("audio") or {}).get("duration_seconds")
    if not duration:
        import wave
        wav = folder / ("audio.wav" if (folder / "audio.wav").exists() else "full_visit.wav")
        with wave.open(str(wav), "rb") as w:
            duration = w.getnframes() / w.getframerate()
    language = meta.get("language") or ("en" if (AUDIO / "excerpts" / stem).exists() else visit_language(folder))
    return ref, terms, float(duration), language


def words_of(raw: dict) -> list[dict]:
    return [w for s in raw["segments"] for w in s.get("words", [])]


def timestamp_check(raw: dict, duration: float) -> dict:
    segs = raw["segments"]
    order = all(a["start"] <= b["start"] + 1e-6 for a, b in zip(segs, segs[1:]))
    inside = all(s["start"] - 0.05 <= w["start"] <= w["end"] <= s["end"] + 0.05 for s in segs for w in s.get("words", []))
    words = words_of(raw)
    with_prob = sum(w.get("probability") is not None for w in words)
    return {"segments_in_time_order": order, "words_inside_segments": inside,
            "last_end_within_audio": (max((s["end"] for s in segs), default=0) <= duration + 0.5),
            "words": len(words), "words_with_probability_pct": round(100 * with_prob / len(words), 1) if words else 0.0,
            "empty_segments": sum(1 for s in segs if not s["text"].strip()),
            "repeated_consecutive_segments": sum(1 for a, b in zip(segs, segs[1:]) if a["text"].strip() and a["text"].strip() == b["text"].strip())}


def timestamp_agreement(raw: dict, base: dict, language: str = "en") -> dict | None:
    a = [(normalize_text(w["word"], language), w["start"]) for w in words_of(raw)]
    b = [(normalize_text(w["word"], language), w["start"]) for w in words_of(base)]
    a = [x for x in a if x[0]]; b = [x for x in b if x[0]]
    if not a or not b:
        return None
    sm = difflib.SequenceMatcher(None, [x[0] for x in a], [x[0] for x in b], autojunk=False)
    diffs = [abs(a[i1 + k][1] - b[j1 + k][1]) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag == "equal" for k in range(i2 - i1)]
    if not diffs:
        return None
    return {"matched_words": len(diffs), "median_abs_start_diff_s": round(statistics.median(diffs), 3),
            "p95_abs_start_diff_s": round(float(np.percentile(diffs, 95)), 3), "share_within_0_5s": round(sum(d <= 0.5 for d in diffs) / len(diffs), 3)}


def pipeline_acceptance(raw: dict, duration: float, language: str = "en") -> str:
    from latency_benchmark import post_stages
    try:
        post_stages(raw, duration, language)
        return "accepted"
    except Exception as exc:
        return f"rejected: {type(exc).__name__}: {str(exc).splitlines()[-1][:160]}"


def evaluate_file(path: Path, base_dir: Path | None) -> dict:
    m = _RUN.match(path.name)
    raw = json.loads(path.read_text(encoding="utf-8"))
    ref, terms, duration, language = reference_for(m["stem"])
    ref_n, hyp_n = normalize_text(ref, language), normalize_text(raw["text"], language)
    terms_out = evaluate_terms(terms, hyp_n, DEFAULT_CONFIG, ref_n, language) if terms else []
    row = {"config": path.parent.name, "stem": m["stem"], "run": int(m["k"]), "tag": m["tag"], "duration_s": duration,
           "language": language,
           "raw": compute_metrics(normalize_whitespace(ref), normalize_whitespace(raw["text"])),
           "normalized": compute_metrics(ref_n, hyp_n),
           "terms_total": len(terms_out), "terms_preserved": sum(t["status"] in ("exact", "variant") for t in terms_out),
           "terms_meaning_changed": [t["id"] for t in terms_out if t["status"] == "meaning_changed"],
           "terms_missing": [t["id"] for t in terms_out if t["status"] == "missing"],
           "timestamps": timestamp_check(raw, duration), "pipeline": pipeline_acceptance(raw, duration, language)}
    if base_dir is not None:
        bases = sorted(base_dir.glob(f"{m['stem']}.run0*.json"))  # first (cold) run of the baseline, any tag
        base = bases[0] if bases else None
        if base is not None and base != path:
            row["baseline_file"] = base.name
            row["timestamp_agreement_with_baseline"] = timestamp_agreement(raw, json.loads(base.read_text(encoding="utf-8")), language)
    return row


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--baseline", default="ow_cpu_fp32_beam5_wt")
    p.add_argument("--configs", nargs="*")
    p.add_argument("--out", default=None, type=Path)
    a = p.parse_args(argv)
    base_dir = a.dir / a.baseline if (a.dir / a.baseline).exists() else None
    rows = []
    for cfg in sorted(d for d in a.dir.iterdir() if d.is_dir() and (not a.configs or d.name in a.configs)):
        for f in sorted(cfg.glob("*.run*.json")):
            if _RUN.match(f.name):
                rows.append(evaluate_file(f, base_dir))
    out = a.out or a.dir / "accuracy.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    flat = [{"config": r["config"], "stem": r["stem"], "run": r["run"], "tag": r["tag"], "duration_s": r["duration_s"],
             "wer_raw": r["raw"]["wer"], "wer_norm": r["normalized"]["wer"], "cer_raw": r["raw"]["cer"], "cer_norm": r["normalized"]["cer"],
             "S": r["normalized"]["substitutions"], "D": r["normalized"]["deletions"], "I": r["normalized"]["insertions"],
             "terms": f"{r['terms_preserved']}/{r['terms_total']}", "meaning_changed": len(r["terms_meaning_changed"]),
             "empty_segments": r["timestamps"]["empty_segments"], "repeated_segments": r["timestamps"]["repeated_consecutive_segments"],
             "time_order": r["timestamps"]["segments_in_time_order"], "prob_pct": r["timestamps"]["words_with_probability_pct"],
             "ts_median_diff": (r.get("timestamp_agreement_with_baseline") or {}).get("median_abs_start_diff_s"),
             "pipeline": r["pipeline"][:40]} for r in rows]
    with open(out.with_suffix(".csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(flat[0])); w.writeheader(); w.writerows(flat)
    for r in flat:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
