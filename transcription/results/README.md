# Transcription evaluation results (aggregate metrics only)

This folder holds the aggregate numbers behind the transcription reports in `transcription/`
(`FINAL_ASR_EVALUATION_REPORT_AR.md`, `EVALUATION_REPORT*.md`, `SPEAKER_IDENTIFICATION_REPORT_AR.md`,
`GUARDRAILS_PHASE6.md`). It contains **metrics only**: error rates, medical-term counts, latency and timing, speaker
identification scores. It contains no audio, no transcript text, no reference text and no conversation excerpts.

Committing these metrics is a proposed change to the data policy (`docs/PROPOSAL_TRANSCRIPTION_RESULTS_POLICY.md`);
until the team agrees, `transcription/CHECKPOINT_NOTES.md` still lists `transcription/results/**` as kept locally.

All recordings are synthetic (text-to-speech) or role-played mock consultations; none is a real patient. Results on
synthetic speech do not establish accuracy on human speech or clinical accuracy.

## What is here

| Folder | Content | Produced by |
|---|---|---|
| `visit_001` – `visit_003` | Arabic synthetic visits: WER/CER and medical-term summary per model (`evaluation_summary.csv`), the frozen whitespace-only baseline, cross-visit comparison | `evaluate.py`, `compare_visits.py` |
| `phase6_reevaluation/` | The same three visits re-evaluated after the Phase 6 normalization change | `evaluate.py` |
| `arabic_long/` | Two ~10-minute Arabic synthetic visits: summary, per-visit summary, latency, audio freeze manifest (SHA-256 only) | `evaluate.py`, `latency_benchmark.py` |
| `arabic_latency/` | Latency and timing accuracy of two decoding configurations on the Arabic visits | `latency_benchmark.py`, `evaluate_latency.py` |
| `english/` | PriMock57 visits 004, 007, 009–011: per-visit summary, cross-visit comparison, latency sweep (`latency/*/latency*.json`), `latency_summary.*`, `accuracy.*`, power periods | `run_benchmarks.py`, `evaluate.py`, `compare_visits.py`, `latency_benchmark.py`, `evaluate_latency.py` |
| `hebrew/` | Five Hebrew synthetic scenarios: ASR summary, per-scenario summary, latency, audio freeze manifest (SHA-256 only) | `evaluate.py`, `latency_benchmark.py` |
| `diarization/` | Speaker identification scores (sentence segmentation), overlap-hint fit, timing summary | `evaluate_diarization.py` |
| `segmentation/` | Phase 5 segmentation check on visit_003 (counts only) | `evaluate_segmentation.py` |

Measurement conditions (device, precision, decoding, power source) are recorded in each file. Several latency runs were
measured on battery; `english/latency/power_periods.json` and the summaries say which.

## What is not here, on purpose

| Kept locally | Why |
|---|---|
| Recordings and excerpts (`data/sample_audio/**`) | Audio is not published. |
| Reference texts, scripts and Whisper outputs (`ground_truth.txt`, `reference_utterances.json`, `whisper_*.json`, `data/transcripts/`) | Conversation text. |
| Per-run raw outputs (`latency/**/visit_*.run*.json`), `evaluation_results.json`, `medical_terms.csv` | They contain the transcribed and reference text; the summaries here are derived from them. |
| Guardrail evaluation outputs (`guardrails_eval*.json`, `guardrails/*.json`) and expected-findings files (`expected_findings*.json`) | They quote the conversations (warnings with their segment, expected phrases per turn). |
| Benchmark run records (`<visit>/runs/*.run.json`) | They record local machine paths. |

The reports cite some of these files; the numbers they quote are in the summaries here.

## Sanitization applied

- 9 files in `english/latency/mlx_*` recorded the local folder of the converted MLX model in `path_or_hf_repo`. It is
  replaced by `<local MLX model folder>/turbo_fp16`; no number was changed.
- Every file was checked for credentials, e-mail addresses, personal names, machine names, absolute local paths,
  Arabic or Hebrew text and English sentences of four or more words. What remains: metric names, model and
  configuration labels, dataset-relative paths such as `data/sample_audio/visit_010/full_visit.wav`, SHA-256 hashes,
  validation error codes with segment ids, and measurement notes.

## Licences and attribution

- **English (visit_004 – visit_011):** derived from PriMock57 (Babylon Health), CC BY 4.0. Attribution, source commit
  and the changes made are in `data/sample_audio/PRIMOCK57_ATTRIBUTION.md` and `PRIMOCK57_LICENSE_CC-BY-4.0.md`. The
  licensor does not endorse this project. Only metrics derived from the recordings are included here.
- **Arabic and Hebrew:** synthetic consultations written for this project and voiced with macOS text-to-speech
  (`arabic_long_summary.json`, `hebrew_asr_summary.json` name the voices). No audio or text is included.

## Reproducing

The evaluation tools are in git; the datasets are not. On a machine that holds the local datasets (see "Local datasets
(not in git)" in `transcription/CHECKPOINT_NOTES.md`; Person 1 shares them on request), each tool's `--help` gives its
options. The guardrail evaluation runs in one step:

```bash
PYTHON=.venv/bin/python transcription/run_guardrails_eval.sh <tag> [--fails]
```

It needs, for each evaluated visit, `data/sample_audio/<visit>/ground_truth.txt` and the stored Whisper output
(`whisper_turbo.json` for visit_001–003, `whisper_turbo_mps.json` for the English and Hebrew sets), plus the three
expected-findings files (`EXPECTED_DIR`, default `transcription/results`: `guardrails/expected_findings.json`,
`english/expected_findings_english.json`, `hebrew/expected_findings_hebrew.json`). Without them it lists what is missing
and exits with code 2. Its outputs quote transcript text, so it writes them outside the repository (`OUT`, default
`$TMPDIR/rafiq_guardrails_eval`). `transcription/score_guardrails.py` summarizes one output, and
`transcription/diff_guardrails.py` compares two (for example before and after a guardrails change).
