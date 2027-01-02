#!/usr/bin/env bash
# Run the medical guardrails evaluation (transcription/evaluate_guardrails.py) on the Arabic, English and Hebrew
# evaluation sets and print a summary per language (transcription/score_guardrails.py).
#
#   transcription/run_guardrails_eval.sh <tag> [--fails]
#
# Environment (all optional):
#   PYTHON        Python with the project requirements installed      (default: python3)
#   OUT           folder for the <tag>_{ar,en,he}.json outputs         (default: $TMPDIR/rafiq_guardrails_eval)
#   EXPECTED_DIR  folder that holds the expected-findings files        (default: transcription/results)
#
# The outputs quote transcript text (warnings with their segment), so they are written OUTSIDE the repository by
# default and must not be committed. The recordings, Whisper outputs and expected-findings files are local datasets,
# not in git: see transcription/results/README.md ("Reproducing") for the files this script needs.
set -euo pipefail
cd "$(dirname "$0")/.."

[ $# -ge 1 ] || { echo "usage: $0 <tag> [--fails]" >&2; exit 64; }
TAG=$1; shift
PY=${PYTHON:-python3}
OUT=${OUT:-${TMPDIR:-/tmp}/rafiq_guardrails_eval}
EXP=${EXPECTED_DIR:-transcription/results}
export PYTHONDONTWRITEBYTECODE=1

AR_VISITS=(visit_001 visit_002 visit_003)
EN_VISITS=(visit_004 visit_007 visit_009 visit_010 visit_011)
HE_VISITS=(hebrew_synthetic/scenario_01 hebrew_synthetic/scenario_02 hebrew_synthetic/scenario_03
           hebrew_synthetic/scenario_04 hebrew_synthetic/scenario_05)

missing=()
need() { [ -e "$1" ] || missing+=("$1"); }
need "$EXP/guardrails/expected_findings.json"
need "$EXP/english/expected_findings_english.json"
need "$EXP/hebrew/expected_findings_hebrew.json"
for v in "${AR_VISITS[@]}"; do need "data/sample_audio/$v/ground_truth.txt"; need "data/sample_audio/$v/whisper_turbo.json"; done
for v in "${EN_VISITS[@]}" "${HE_VISITS[@]}"; do need "data/sample_audio/$v/ground_truth.txt"; need "data/sample_audio/$v/whisper_turbo_mps.json"; done
if [ ${#missing[@]} -gt 0 ]; then
  echo "Local evaluation data not found (not in git, see transcription/results/README.md):" >&2
  printf '  %s\n' "${missing[@]}" >&2
  exit 2
fi

mkdir -p "$OUT"
"$PY" transcription/evaluate_guardrails.py --visits "${AR_VISITS[@]}" --prediction whisper_turbo \
  --expected "$EXP/guardrails/expected_findings.json" --out "$OUT/guardrails_${TAG}_ar.json" >/dev/null
"$PY" transcription/evaluate_guardrails.py --visits "${EN_VISITS[@]}" --prediction whisper_turbo_mps \
  --expected "$EXP/english/expected_findings_english.json" --out "$OUT/guardrails_${TAG}_en.json" >/dev/null
"$PY" transcription/evaluate_guardrails.py --visits "${HE_VISITS[@]}" --prediction whisper_turbo_mps \
  --expected "$EXP/hebrew/expected_findings_hebrew.json" --out "$OUT/guardrails_${TAG}_he.json" >/dev/null
for l in ar en he; do "$PY" transcription/score_guardrails.py "$OUT/guardrails_${TAG}_${l}.json" "$@"; done
echo "outputs (not for the repository): $OUT"
