"""Compare models across several evaluated visits.

Reads the evaluation_results.json written by evaluate.py for each visit and
reports, per model:
  * per-visit metrics (normalized WER/CER, S/D/I, medical terms, RTF)
  * POOLED corpus-level WER/CER over all visits = total errors / total
    reference words (or characters). This weights each visit by its length,
    unlike averaging per-visit percentages.

No transcription is run and no result is modified; the comparison is written
to --out-dir as cross_visit_comparison.{json,csv}.

Example:
  .venv/bin/python transcription/compare_visits.py \
      --visits visit_001 visit_002 \
      --predictions whisper_turbo whisper_large_v3 \
      --out-dir transcription/results/visit_002
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import jiwer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluate import DEFAULT_RESULTS_ROOT, PROJECT_ROOT, write_csv  # noqa: E402


def load_visit(results_root: Path, visit: str) -> dict:
    path = results_root / visit / "evaluation_results.json"
    return json.loads(path.read_text(encoding="utf-8"))


def pooled(references: list[str], hypotheses: list[str]) -> dict:
    words = jiwer.process_words(references, hypotheses)
    chars = jiwer.process_characters(references, hypotheses)
    return {
        "wer": words.wer, "cer": chars.cer,
        "substitutions": words.substitutions, "deletions": words.deletions,
        "insertions": words.insertions, "hits": words.hits,
        "reference_words": sum(len(r.split()) for r in references),
    }


def compare(visits: list[str], predictions: list[str], results_root: Path) -> dict:
    data = {v: load_visit(results_root, v) for v in visits}
    out = {"visits": visits, "pooled_metric_note":
           "Pooled = corpus-level over all visits (normalized text): total errors / total reference units.",
           "models": {}}
    for pred in predictions:
        per_visit, refs, hyps = {}, [], []
        for v in visits:
            model = next((m for m in data[v]["models"] if m["prediction"] == pred), None)
            if model is None:
                per_visit[v] = None
                continue
            t, med = model["timing"] or {}, model["medical_summary"]
            per_visit[v] = {
                "wer_raw": model["raw"]["wer"], "cer_raw": model["raw"]["cer"],
                "wer_normalized": model["normalized"]["wer"],
                "cer_normalized": model["normalized"]["cer"],
                **{k: model["normalized"][k] for k in
                   ("substitutions", "deletions", "insertions", "hits", "reference_words")},
                "medical_terms_preserved": med["preserved"],
                "medical_terms_total": med["total"],
                "medical_terms_meaning_changed": med["meaning_changed"],
                "device": t.get("device"),
                "audio_duration_s": t.get("audio_duration_seconds"),
                "transcribe_s_first": t.get("transcribe_seconds_first"),
                "rtf_first": t.get("rtf_first"),
            }
            refs.append(data[v]["reference_normalized"])
            hyps.append(model["normalized_hypothesis"])
        complete = all(per_visit[v] is not None for v in visits)
        out["models"][pred] = {
            "per_visit": per_visit,
            "pooled": pooled(refs, hyps) if complete else None,
            "pooled_medical_terms_preserved":
                sum(p["medical_terms_preserved"] for p in per_visit.values()) if complete else None,
            "pooled_medical_terms_total":
                sum(p["medical_terms_total"] for p in per_visit.values()) if complete else None,
        }
    return out


def rows(result: dict) -> list[dict]:
    table = []
    for pred, m in result["models"].items():
        for v, p in m["per_visit"].items():
            if p:
                table.append({"prediction": pred, "visit": v, **{k: (round(x, 4) if isinstance(x, float) else x)
                                                                  for k, x in p.items()}})
        if m["pooled"]:
            pl = m["pooled"]
            table.append({"prediction": pred, "visit": "POOLED",
                          "wer_normalized": round(pl["wer"], 4), "cer_normalized": round(pl["cer"], 4),
                          "substitutions": pl["substitutions"], "deletions": pl["deletions"],
                          "insertions": pl["insertions"], "hits": pl["hits"],
                          "reference_words": pl["reference_words"],
                          "medical_terms_preserved": m["pooled_medical_terms_preserved"],
                          "medical_terms_total": m["pooled_medical_terms_total"]})
    keys = list(dict.fromkeys(k for r in table for k in r))
    return [{k: r.get(k, "") for k in keys} for r in table]


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--visits", nargs="+", required=True)
    p.add_argument("--predictions", nargs="+", required=True,
                   help="Prediction stems, e.g. whisper_turbo whisper_large_v3")
    p.add_argument("--results-root", default=str(DEFAULT_RESULTS_ROOT))
    p.add_argument("--out-dir", required=True)
    a = p.parse_args(argv)
    result = compare(a.visits, a.predictions, Path(a.results_root))
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "cross_visit_comparison.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    table = rows(result)
    write_csv(out / "cross_visit_comparison.csv", table)
    for r in table:
        print(f"{r['prediction']:22} {r['visit']:9} WERn={r['wer_normalized']:<7} CERn={r['cer_normalized']:<7} "
              f"S/D/I={r['substitutions']}/{r['deletions']}/{r['insertions']} words={r['reference_words']} "
              f"med={r['medical_terms_preserved']}/{r['medical_terms_total']} RTF={r.get('rtf_first', '')}")
    print(f"\nWritten to {out}/")


if __name__ == "__main__":
    main()
