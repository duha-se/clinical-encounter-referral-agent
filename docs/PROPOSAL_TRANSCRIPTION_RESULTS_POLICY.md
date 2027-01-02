# Proposal: commit aggregate transcription metrics (for team review)

**Status:** proposed by Person 1, not yet agreed. `transcription/CHECKPOINT_NOTES.md` is **not** changed until the team
approves.

## The change

Today `transcription/CHECKPOINT_NOTES.md` keeps all of `transcription/results/**` out of git, because the results are
generated and some run records hold local machine paths. The consequence: the evaluation reports in `transcription/`
quote numbers nobody else can check.

Proposed: commit the **aggregate metrics** only (per-visit and cross-visit summaries, latency and timing, speaker
identification scores), sanitized, with a README (`transcription/results/README.md`) that says what they are, what is
excluded and how to reproduce them. Everything that contains conversation text or local paths stays local, as now:
audio, reference texts, Whisper outputs, per-run raw outputs, `evaluation_results.json`, `medical_terms.csv`, guardrail
evaluation outputs, expected-findings files and run records.

Nothing else in the data policy changes: audio and generated medical data (transcripts, reference texts, excerpts) are
still never committed.

## Proposed text for `transcription/CHECKPOINT_NOTES.md`

In "Not in the repository (kept locally)", replace the row

```
| Benchmark and evaluation results (`transcription/results/**`) | Generated results; some run records hold local machine paths. |
```

with

```
| Raw benchmark and evaluation outputs in `transcription/results/` (per-run outputs, `evaluation_results.json`, `medical_terms.csv`, guardrail evaluation outputs, `expected_findings*.json`, `runs/*.run.json`) | They contain transcript or reference text, or local machine paths. Only the aggregate metrics are committed, sanitized: see `transcription/results/README.md`. |
```

## What reviewers should check

- The file list and the sanitization notes in `transcription/results/README.md`.
- That no committed file contains transcript text, excerpts, personal data or local paths (the README lists the checks
  that were run).
- That the English metrics carry the PriMock57 CC BY 4.0 attribution (`data/sample_audio/PRIMOCK57_ATTRIBUTION.md`).
