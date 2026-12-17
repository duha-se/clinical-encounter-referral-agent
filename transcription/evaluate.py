"""Evaluate speech-to-text outputs against a reference transcript.

For every prediction file (Whisper-style JSON with a "text" field) it computes:
  * raw metrics        -- whitespace collapse only (identical to the original
                          baseline script, kept for continuity)
  * normalized metrics -- text_normalization.normalize_arabic applied to the
                          reference AND every hypothesis with the same config
  * WER, CER, substitutions, deletions, insertions, hits (both variants)
  * word-level alignment errors (normalized) -- insertions are candidate
    hallucinations
  * clinically important term checks (critical_terms.json)
  * timing metadata from benchmark_models.py run records, when available

Nothing on disk is modified except the result files in --out-dir.

Examples:
  # all whisper_*.json files of visit_001 (default)
  .venv/bin/python transcription/evaluate.py

  # explicit files / another recording
  .venv/bin/python transcription/evaluate.py --visit-dir data/sample_audio/visit_002 \
      --predictions whisper_small.json whisper_turbo.json
"""

from __future__ import annotations

import argparse
import csv
import difflib
import itertools
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import jiwer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from text_normalization import (  # noqa: E402
    DEFAULT_CONFIG,
    ENGLISH_NORMALIZER,
    NormalizationConfig,
    normalize_arabic,
    normalize_text,
    normalize_whitespace,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VISIT_DIR = PROJECT_ROOT / "data" / "sample_audio" / "visit_001"
DEFAULT_RESULTS_ROOT = PROJECT_ROOT / "transcription" / "results"

TERM_OK = ("exact", "variant")


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
@dataclass
class Prediction:
    stem: str
    path: Path
    text: str
    language: str | None
    num_segments: int


def load_reference(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_prediction(path: Path) -> Prediction:
    data = json.loads(path.read_text(encoding="utf-8"))
    return Prediction(stem=path.stem, path=path, text=data["text"],
                      language=data.get("language"),
                      num_segments=len(data.get("segments", [])))


def discover_predictions(visit_dir: Path, names: list[str] | None) -> list[Path]:
    if names:
        return [visit_dir / n for n in names]
    return sorted(visit_dir.glob("whisper_*.json"))


def load_run_records(run_dir: Path) -> dict[str, dict]:
    """Map output-file stem -> run record written by benchmark_models.py."""
    records = {}
    if run_dir.is_dir():
        for p in sorted(run_dir.glob("*.run.json")):
            rec = json.loads(p.read_text(encoding="utf-8"))
            records[Path(rec["output_file"]).stem] = rec
    return records


def find_run_record(pred: Prediction, records: dict[str, dict]) -> tuple[dict | None, str | None]:
    """Run record for this prediction.

    If the prediction has no run record of its own (e.g. a file produced
    before timing was instrumented), use a run whose output text is
    byte-identical -- that run reproduced the same decoding exactly.
    """
    if pred.stem in records:
        return records[pred.stem], None
    matches = []
    for stem, rec in records.items():
        other = PROJECT_ROOT / rec["output_file"]
        if other.is_file() and load_prediction(other).text == pred.text:
            matches.append((stem, rec))
    if not matches:
        return None, None
    # Prefer a CPU run: files without their own record are CPU baselines.
    matches.sort(key=lambda m: m[1]["environment"]["device"] != "cpu")
    stem, rec = matches[0]
    return rec, f"timing taken from reproduced run '{stem}' (identical output text)"


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def compute_metrics(reference: str, hypothesis: str) -> dict:
    words = jiwer.process_words(reference, hypothesis)
    chars = jiwer.process_characters(reference, hypothesis)
    return {
        "wer": words.wer,
        "cer": chars.cer,
        "substitutions": words.substitutions,
        "deletions": words.deletions,
        "insertions": words.insertions,
        "hits": words.hits,
        "reference_words": len(reference.split()),
        "hypothesis_words": len(hypothesis.split()),
    }


def alignment_errors(reference: str, hypothesis: str) -> list[dict]:
    """Word-level error list: substitutions, deletions and insertions."""
    out = jiwer.process_words(reference, hypothesis)
    ref, hyp = out.references[0], out.hypotheses[0]
    errors = []
    for chunk in out.alignments[0]:
        if chunk.type == "equal":
            continue
        errors.append({
            "type": chunk.type,  # substitute | delete | insert
            "ref_index": chunk.ref_start_idx,
            "reference": " ".join(ref[chunk.ref_start_idx:chunk.ref_end_idx]),
            "hypothesis": " ".join(hyp[chunk.hyp_start_idx:chunk.hyp_end_idx]),
        })
    return errors


# --------------------------------------------------------------------------- #
# Clinically important terms
# --------------------------------------------------------------------------- #
def expand_variants(term: dict) -> list[str]:
    variants = list(term.get("variants", []))
    if "parts" in term:
        variants += [" ".join(c) for c in itertools.product(*term["parts"])]
    return variants


def phrase_positions(tokens: list[str], phrase: str) -> list[int]:
    p = phrase.split()
    return [i for i in range(len(tokens) - len(p) + 1) if tokens[i:i + len(p)] == p]


def contains_phrase(tokens: list[str], phrase: str) -> bool:
    return bool(phrase_positions(tokens, phrase))


# Negation words that, directly before a positive finding, invert its meaning
# ("ما معي غثيان", "مش عندي حساسية"). Used only for terms with
# "polarity": "positive", and to find the finding words of "negation" terms (negation_lost).
# Can be overridden per term with "negation_words". "ولا" (nor) was added in Phase 6.
DEFAULT_NEGATION_WORDS = ["ما", "وما", "مش", "ومش", "مو", "لا", "ولا", "بدون", "وبدون",
                          "مفيش", "ماعندي", "ماعنديش", "مافي", "ماني", "مابحس"]
DEFAULT_NEGATION_WINDOW = 2  # tokens inspected before the matched phrase
# English (Phase 7), applied to text normalized with normalize_english ("don't" -> "do not").
ENGLISH_NEGATION_WORDS = ["no", "not", "never", "nor", "neither", "without", "none", "nothing", "denies", "denied",
                          "deny", "nope"]
# Hebrew (Hebrew phase), applied to text normalized with normalize_hebrew.
from hebrew_normalization import HEBREW_NORMALIZER, NEGATION_WORDS as HEBREW_NEGATION_WORDS  # noqa: E402
NEGATION_WORDS = {"ar": DEFAULT_NEGATION_WORDS, "en": ENGLISH_NEGATION_WORDS, "he": HEBREW_NEGATION_WORDS}


def negation_words(term: dict, language: str = "ar") -> list[str]:
    return term.get("negation_words", NEGATION_WORDS.get(language, DEFAULT_NEGATION_WORDS))


def negated_occurrences(tokens: list[str], phrase: str, term: dict,
                        norm, language: str = "ar") -> tuple[int, int]:
    """(occurrences of phrase, occurrences preceded by a negation word)."""
    neg = {norm(w) for w in negation_words(term, language)}
    window = term.get("negation_window", DEFAULT_NEGATION_WINDOW)
    pos = phrase_positions(tokens, phrase)
    negated = sum(any(t in neg for t in tokens[max(0, i - window):i]) for i in pos)
    return len(pos), negated


def closest_window(tokens: list[str], phrase: str) -> tuple[str, float]:
    """Most similar word window in the hypothesis (for human review only)."""
    n = len(phrase.split())
    best, best_score = "", 0.0
    for size in {max(1, n - 1), n, n + 1}:
        for i in range(len(tokens) - size + 1):
            cand = " ".join(tokens[i:i + size])
            score = difflib.SequenceMatcher(None, phrase, cand).ratio()
            if score > best_score:
                best, best_score = cand, score
    return best, round(best_score, 3)


def aligned_span(ref_tokens: list[str], hyp_tokens: list[str], start: int, end: int) -> tuple[int, int] | None:
    """Hypothesis tokens aligned (difflib) with reference tokens start..end-1, or None if all were deleted."""
    hits = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ref_tokens, hyp_tokens, autojunk=False).get_opcodes():
        if i2 <= start or i1 >= end or tag == "delete":
            continue
        if tag == "equal":
            hits += [j1 + k - i1 for k in range(max(i1, start), min(i2, end))]
        else:  # replace / insert: the whole replaced stretch may hold the words
            hits += list(range(j1, j2))
    return (min(hits), max(hits) + 1) if hits else None


def finding_core(term: dict, norm, language: str = "ar") -> list[str]:
    """The finding words of a negated term: its reference without the leading negation words
    ("ولا صعوبة بالتبول" -> "صعوبة بالتبول", "ما عندي سكري" -> "عندي سكري"), or term["core"]."""
    if term.get("core"):
        return norm(term["core"]).split()
    neg = {norm(w) for w in negation_words(term, language)}
    words = norm(term["reference"]).split()
    k = 0
    while k < len(words) - 1 and words[k] in neg:
        k += 1
    return words[k:] if k else []


def negation_lost(term: dict, ref_tokens: list[str], hyp_tokens: list[str], norm, language: str = "ar") -> str | None:
    """For a negated finding that was not found: is the finding there, at the aligned place, WITHOUT a negation?

    This catches any lost negation ("ولا صعوبة بالتبول" -> "وانا صعوبة بالتبول") without listing every wrong
    wording in advance. Only the aligned stretch is searched (+2 tokens at its end), so the same words elsewhere
    (e.g. in the doctor's question, even directly before the answer) are not used."""
    core = finding_core(term, norm, language)
    if not core:
        return None
    neg = {norm(w) for w in negation_words(term, language)}
    window = term.get("negation_window", DEFAULT_NEGATION_WINDOW)
    ref_form = norm(term["reference"]).split()
    for start in phrase_positions(ref_tokens, " ".join(ref_form)):
        span = aligned_span(ref_tokens, hyp_tokens, start, start + len(ref_form))
        if span is None:
            continue
        # the finding must start INSIDE the aligned stretch: the doctor's question often comes right before the
        # answer ("any chest pain? no chest pain"), so looking left of it would pick up the question's words
        lo, hi = span[0], min(len(hyp_tokens), span[1] + 2)
        for pos in phrase_positions(hyp_tokens[lo:hi], " ".join(core)):
            at = lo + pos
            if not any(t in neg for t in hyp_tokens[max(0, at - window):at]):
                return " ".join(hyp_tokens[max(0, at - window):at + len(core)])
    return None


def evaluate_terms(terms: list[dict], hypothesis_norm: str,
                   config: NormalizationConfig, reference_norm: str | None = None, language: str = "ar") -> list[dict]:
    """reference_norm (optional) enables the aligned lost-negation check for category "negation" terms."""
    tokens = hypothesis_norm.split()
    ref_tokens = reference_norm.split() if reference_norm else None
    norm = lambda s: normalize_text(s, language, config)  # noqa: E731
    results = []
    for term in terms:
        ref_form = norm(term["reference"])
        if contains_phrase(tokens, ref_form):
            status, matched = "exact", ref_form
        else:
            matched = next((v for v in map(norm, expand_variants(term))
                            if contains_phrase(tokens, v)), None)
            status = "variant" if matched else "missing"
            if not matched:
                flip = next((f for f in map(norm, term.get("meaning_flip_patterns", []))
                             if contains_phrase(tokens, f)), None)
                if flip:
                    status, matched = "meaning_changed", flip
        polarity_note = None
        if status == "missing" and ref_tokens is not None and term.get("category") == "negation":
            lost = negation_lost(term, ref_tokens, tokens, norm, language)
            if lost:
                status, matched = "meaning_changed", lost
                polarity_note = "negation lost: the finding appears at the aligned place without a negation"
        if term.get("polarity") == "positive" and status in ("exact", "variant"):
            # A positive finding counts only if at least one occurrence is not
            # negated: "ما معي غثيان" must not be scored as nausea present.
            found, negated = negated_occurrences(tokens, matched, term, norm, language)
            if negated == found:
                status = "meaning_changed"
                polarity_note = "positive finding appears only in negated form"
        closest, sim = closest_window(tokens, ref_form)
        result = {
            "id": term["id"], "category": term["category"],
            "reference": term["reference"], "status": status,
            "matched": matched, "closest_in_hypothesis": closest,
            "similarity": sim,
            "note": polarity_note,
        }
        results.append(result)
    return results


def validate_terms(terms: list[dict], reference_norm: str,
                   config: NormalizationConfig, language: str = "ar") -> list[str]:
    """Every term's 'reference' must literally occur in the reference text.

    Otherwise the check could fail even for a perfect transcript.
    """
    tokens = reference_norm.split()
    return [f"critical term '{t['id']}' ({t['reference']}) does not occur in the reference transcript"
            for t in terms
            if not contains_phrase(tokens, normalize_text(t["reference"], language, config))]


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def evaluate_prediction(pred: Prediction, reference: str, terms: list[dict],
                        config: NormalizationConfig, run_records: dict, language: str = "ar") -> dict:
    ref_raw, hyp_raw = normalize_whitespace(reference), normalize_whitespace(pred.text)
    ref_norm, hyp_norm = normalize_text(reference, language, config), normalize_text(pred.text, language, config)
    run, run_note = find_run_record(pred, run_records)
    term_results = evaluate_terms(terms, hyp_norm, config, ref_norm, language)
    statuses = [t["status"] for t in term_results]
    return {
        "prediction": pred.stem,
        "prediction_file": str(pred.path.relative_to(PROJECT_ROOT)),
        "model": run["model"] if run else None,
        "detected_language": pred.language,
        "num_segments": pred.num_segments,
        "raw": compute_metrics(ref_raw, hyp_raw),
        "normalized": compute_metrics(ref_norm, hyp_norm),
        "normalized_hypothesis": hyp_norm,
        "errors_normalized": alignment_errors(ref_norm, hyp_norm),
        "medical_terms": term_results,
        "medical_summary": {
            "total": len(statuses),
            "preserved": sum(s in TERM_OK for s in statuses),
            "exact": statuses.count("exact"),
            "variant": statuses.count("variant"),
            "missing": statuses.count("missing"),
            "meaning_changed": statuses.count("meaning_changed"),
        },
        "timing": None if run is None else {
            "device": run["environment"]["device"],
            "beam_size": run["settings"].get("beam_size"),
            "audio_duration_seconds": run["audio_duration_seconds"],
            "download_seconds": run["download_seconds"],
            "downloaded_now": run["downloaded_now"],
            "load_seconds": run["load_seconds"],
            "audio_decode_seconds": run["audio_decode_seconds"],
            "transcribe_seconds_first": run["transcribe_seconds_first"],
            "transcribe_seconds_mean": run["transcribe_seconds_mean"],
            "rtf_first": run["rtf_first"],
            "rtf_mean": run["rtf_mean"],
            "peak_rss_mb": run["peak_rss_mb"],
            "outputs_identical_across_repeats": run["outputs_identical_across_repeats"],
            "note": run_note,
        },
    }


def reference_check_candidates(reference_norm: str, results: list[dict]) -> list[dict]:
    """Reference words that EVERY evaluated model got wrong.

    These are only candidates for manual listening: a consistent disagreement
    may mean the TTS audio differs from the script, or simply that all models
    fail on the same dialect word. The reference is never changed automatically.
    """
    if not results:
        return []
    ref_tokens = reference_norm.split()
    wrong_sets, hyp_by_model = [], {}
    for r in results:
        out = jiwer.process_words(reference_norm, r["normalized_hypothesis"])
        wrong = set()
        for chunk in out.alignments[0]:
            if chunk.type in ("substitute", "delete"):
                for i in range(chunk.ref_start_idx, chunk.ref_end_idx):
                    wrong.add(i)
                    hyp = " ".join(out.hypotheses[0][chunk.hyp_start_idx:chunk.hyp_end_idx])
                    hyp_by_model.setdefault(i, {})[r["prediction"]] = hyp or "<deleted>"
        wrong_sets.append(wrong)
    common = sorted(set.intersection(*wrong_sets))
    return [{"ref_index": i, "reference_word": ref_tokens[i],
             "model_outputs": hyp_by_model[i]} for i in common]


def fmt(x, pct=False, digits=2):
    if x is None:
        return "n/a"
    return f"{x * 100:.{digits}f}%" if pct else f"{x:.{digits}f}"


def summary_row(r: dict) -> dict:
    t = r["timing"] or {}
    raw, nrm, med = r["raw"], r["normalized"], r["medical_summary"]
    return {
        "prediction": r["prediction"],
        "model": r["model"] or "unknown",
        "device": t.get("device", "unavailable"),
        "beam_size": ("unavailable" if not t else
                      t["beam_size"] if t.get("beam_size") else "1 (greedy)"),
        "wer_raw": round(raw["wer"], 4),
        "wer_normalized": round(nrm["wer"], 4),
        "cer_raw": round(raw["cer"], 4),
        "cer_normalized": round(nrm["cer"], 4),
        "substitutions_raw": raw["substitutions"],
        "deletions_raw": raw["deletions"],
        "insertions_raw": raw["insertions"],
        "hits_raw": raw["hits"],
        "substitutions_normalized": nrm["substitutions"],
        "deletions_normalized": nrm["deletions"],
        "insertions_normalized": nrm["insertions"],
        "hits_normalized": nrm["hits"],
        "reference_words": nrm["reference_words"],
        "hypothesis_words": nrm["hypothesis_words"],
        "medical_terms_preserved": med["preserved"],
        "medical_terms_total": med["total"],
        "medical_terms_meaning_changed": med["meaning_changed"],
        "audio_duration_s": t.get("audio_duration_seconds", "unavailable"),
        "download_s": ("unavailable" if not t else
                       t["download_seconds"] if t["downloaded_now"] else "cached"),
        "load_s": t.get("load_seconds", "unavailable"),
        "transcribe_s_first": t.get("transcribe_seconds_first", "unavailable"),
        "transcribe_s_mean": t.get("transcribe_seconds_mean", "unavailable"),
        "rtf_first": t.get("rtf_first", "unavailable"),
        "rtf_mean": t.get("rtf_mean", "unavailable"),
        "peak_rss_mb": t.get("peak_rss_mb", "unavailable"),
        "identical_to": ", ".join(r.get("identical_to", [])),
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def print_table(rows: list[dict]) -> None:
    head = f"{'prediction':32} {'WERraw':>7} {'WERnorm':>7} {'CERraw':>7} {'CERnorm':>7} {'S/D/I/H (norm)':>16} {'med':>6} {'RTF':>7}"
    print(head)
    print("-" * len(head))
    for r in rows:
        sdih = f"{r['substitutions_normalized']}/{r['deletions_normalized']}/{r['insertions_normalized']}/{r['hits_normalized']}"
        med = f"{r['medical_terms_preserved']}/{r['medical_terms_total']}"
        rtf = r["rtf_first"] if isinstance(r["rtf_first"], str) else f"{r['rtf_first']:.3f}"
        print(f"{r['prediction']:32} {fmt(r['wer_raw'], True):>7} {fmt(r['wer_normalized'], True):>7} "
              f"{fmt(r['cer_raw'], True):>7} {fmt(r['cer_normalized'], True):>7} {sdih:>16} {med:>6} {rtf:>7}")


def visit_language(visit_dir: Path) -> str:
    """Language of a visit from its metadata.json ("ar" if absent: visit_001 has no metadata)."""
    meta = visit_dir / "metadata.json"
    return (json.loads(meta.read_text(encoding="utf-8")).get("language") or "ar") if meta.is_file() else "ar"


def run(args: argparse.Namespace) -> dict:
    visit_dir = Path(args.visit_dir).resolve()
    out_dir = Path(args.out_dir) if args.out_dir else DEFAULT_RESULTS_ROOT / visit_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)
    config = DEFAULT_CONFIG

    reference = load_reference(visit_dir / args.reference)
    terms_path = visit_dir / args.critical_terms
    terms = json.loads(terms_path.read_text(encoding="utf-8"))["terms"] if terms_path.is_file() else []
    run_records = load_run_records(out_dir / "runs")
    language = args.language or visit_language(visit_dir)

    ref_norm = normalize_text(reference, language, config)
    term_problems = validate_terms(terms, ref_norm, config, language)
    for msg in term_problems:
        print(f"WARNING: {msg}", file=sys.stderr)

    preds = [load_prediction(p) for p in discover_predictions(visit_dir, args.predictions)]
    results = [evaluate_prediction(p, reference, terms, config, run_records, language) for p in preds]
    for r, p in zip(results, preds):
        r["identical_to"] = [q.stem for q in preds if q is not p and q.text == p.text]

    report = {
        "visit": visit_dir.name,
        "reference_file": str((visit_dir / args.reference).relative_to(PROJECT_ROOT)),
        "reference_words_raw": len(normalize_whitespace(reference).split()),
        "reference_words_normalized": len(ref_norm.split()),
        "language": language,
        "normalization_config": ({"normalizer": ENGLISH_NORMALIZER} if language == "en"
                                 else {"normalizer": HEBREW_NORMALIZER} if language == "he" else config.to_dict()),
        "critical_terms_file": str(terms_path.relative_to(PROJECT_ROOT)) if terms else None,
        "critical_term_problems": term_problems,
        "reference_normalized": ref_norm,
        "models": results,
        "reference_check_candidates": reference_check_candidates(ref_norm, results),
    }

    (out_dir / "evaluation_results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    rows = [summary_row(r) for r in results]
    write_csv(out_dir / "evaluation_summary.csv", rows)
    write_csv(out_dir / "medical_terms.csv", [
        {"prediction": r["prediction"], **t} for r in results for t in r["medical_terms"]])

    print_table(rows)
    print(f"\nResults written to {out_dir}/")
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--visit-dir", default=str(DEFAULT_VISIT_DIR))
    p.add_argument("--reference", default="ground_truth.txt")
    p.add_argument("--predictions", nargs="*", default=None,
                   help="Prediction JSON file names inside --visit-dir (default: whisper_*.json)")
    p.add_argument("--critical-terms", default="critical_terms.json")
    p.add_argument("--out-dir", default=None,
                   help="Default: transcription/results/<visit-dir name>")
    p.add_argument("--language", choices=("ar", "en", "he"), default=None,
                   help="Normalization language. Default: metadata.json 'language', else ar")
    return p.parse_args(argv)


if __name__ == "__main__":
    run(parse_args())
