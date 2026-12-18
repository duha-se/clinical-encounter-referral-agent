# Person 1 checkpoint: what is in this branch and what is not

This checkpoint contains the transcription module (consent, recording intake with the 10-minute limit, Whisper
pipeline, sentence segmentation, medical guardrails v0.4.0, review flow and screens), its tests, the evaluation
tools and documentation. Work still in progress and all data are kept out on purpose.

## Not in the repository (kept locally)

| Material | Why it is excluded |
|---|---|
| Audio recordings (`data/sample_audio/visit_*/**/*.wav`, excerpts) | Audio is not published. The Arabic recordings have no documented publication consent / licence. |
| Visit annotations and generated data (`ground_truth.txt`, `critical_terms.json`, `metadata.json`, Whisper outputs `whisper_*.json`, `data/transcripts/`) | Generated medical data is not published. |
| Benchmark and evaluation results (`transcription/results/**`) | Generated results; some run records hold local machine paths. |
| English dataset work (PriMock57, Phase 7/7b: `prepare_primock.py`, `run_benchmarks.py`, `make_excerpts.py`, `latency_benchmark.py`, `evaluate_latency.py`, `tests/test_english_evaluation.py`) | Experiments still running. PriMock57 is CC BY 4.0 (redistribution allowed with attribution), but the data is not committed. |
| Hebrew work (synthetic scenarios, TTS generation, plans, `tests/test_hebrew_evaluation.py`) | In progress. `hebrew_normalization.py` IS included because `evaluate.py` / `text_normalization.py` import it. |
| UI screenshots, model weights, virtual environments, local tool folders | Not source code. |

## Tests that need the local data

See "Local datasets" at the end of this file. Since the 2026-12-18 update these tests SKIP, with the reason, when
their dataset is absent (fresh clone) instead of failing on a missing file; they still FAIL when a dataset is only
partly present, and `RAFIQ_REQUIRE_LOCAL_DATA=1` makes every such skip a failure.

## Integration limitations and shared files

- **`i18n/ar.json`, `i18n/en.json`, `i18n/he.json`** (shared team files): the transcript screen's strings, the
  `review` namespace, are committed separately (2026-12-18, own commit, so the team can review or revert it alone).
  Additions only: all 49 existing keys per language are unchanged, 220 `review.*` keys are added, and the three
  languages have the same keys. Without them the transcript page shows raw keys, and `test_review_screen`,
  `test_recorder` (upload strings) and `test_duration_limit` (10-minute message) fail.
- **`.gitignore`** (shared, same separate commit): adds a Person 1 block only (encounter folders, review drafts,
  `*.pt` model weights, extra virtual environments). Checked: it ignores no tracked file and none of the committed
  files. It does not ignore `data/sample_audio/visit_*`: local data stays untracked and must not be added with
  `git add .`.
- **`schemas/transcript_review.schema.json`:** a NEW schema for the review transcript format, needed at run time
  by `transcript_validation.py` (the pipeline cannot validate a transcript without it). It does not change the
  team schemas (`schemas/transcript.schema.json` etc.); the team contract adapter is `team_contract.py`. It needs
  the team's acknowledgement.
- **`requirements.txt`:** additions only (openai-whisper, torch, numpy, rapidfuzz, jiwer, gradio, fastapi, uvicorn).
  FFmpeg is a system dependency.
- Known failing team test: `tests/test_layout.py::WiringTests::test_missing_modules_fall_back_with_demo` expects a
  demo fallback for a module that now exists (`ui/review_screen.py`). That test is Duha's and was not changed.
- The shared orchestrator timeout is 30 s. Whisper transcription of a recording close to 10 minutes takes longer
  (see the Phase 7b report), so long recordings need the module's own background job path, not the 30 s call.

## Update: evaluation round, guardrails 0.5.0 and security audit (2026-12-18)

Added code and documents: English/Hebrew/Arabic evaluation tools (`latency_benchmark.py`, `evaluate_latency.py`,
`summarize_latency.py`, `run_benchmarks.py`, `make_excerpts.py`, `prepare_primock.py`, `prepare_hebrew_scenarios.py`,
`synthesize_hebrew_tts.py`, `prepare_arabic_long_scenarios.py`, `synthesize_arabic_tts.py`), reports
(`EVALUATION_REPORT_ENGLISH.md`, `FINAL_ASR_EVALUATION_REPORT_AR.md`, `SECURITY_AUDIT_REPORT.md`,
`HEBREW_EVALUATION_PLAN.md`, `HEBREW_SCRIPT_REVIEW.md`), guardrails 0.5.0 / lexicon 0.4.0, trailing empty segment
removal (`asr.removed_segments`), security fixes, and the tests `test_trailing_segments.py`, `test_guardrails_v05.py`,
`test_security_audit.py` (these three need no local data).

Still NOT in the repository: PriMock57 audio and transcripts (visit_004-011, excerpts), the synthetic Hebrew and Arabic
scenario folders and their TTS audio (`data/sample_audio/hebrew_synthetic/`, `arabic_synthetic/`; the scripts and
annotations are reproducible with `prepare_hebrew_scenarios.py` / `prepare_arabic_long_scenarios.py`, the audio with
the `synthesize_*_tts.py` scripts on macOS), and all benchmark results (`transcription/results/`).

Tests that need this local data skip in a clone without it (see "Local datasets" below). The normalizer tests in both
evaluation files need no data.

Hand-off contract to the Documentation Agent is now `0.3.0-provisional` (adds `content_security` and
`inferred.experiencer`). The i18n keys used by the review screen (`review.*`, including the new `msg.busy`,
`err.disk_full`, `w/e.repeat`, `w/e.no_time`) are in `i18n/{ar,en,he}.json`, a shared file: see the commit plan.

## Local datasets (not in git) and how to reproduce them

Audio and generated medical data are never committed. Tests that read them call `tests/local_data.py::require(name)`:

| Behaviour | When |
|---|---|
| **skip**, with the reason and this section as the pointer | the dataset is absent: none of its folders exists (fresh clone) |
| **fail** | the dataset is partly present (some folders exist, others do not), or a file inside a present dataset is missing or wrong |
| **fail instead of skip** | `RAFIQ_REQUIRE_LOCAL_DATA=1` is set: use it on a machine that holds the data, so a skip can never hide a failure |

Verified on 2026-12-18: clean checkout (HEAD + this update, no data): 542 passed, 163 skipped (162 for a local
dataset, 1 for a local result file), 1 failed (`tests/test_layout.py::WiringTests::test_missing_modules_fall_back_with_demo`,
known, shared module). With the data and `RAFIQ_REQUIRE_LOCAL_DATA=1`: 695 passed, 0 skipped, 808 subtests, the same
single known failure.

| Dataset (`require` name) | Folders | How to obtain it |
|---|---|---|
| `arabic_visits` | `data/sample_audio/visit_001`, `visit_002`, `visit_003` | Synthetic Arabic visits recorded for the project (audio, `ground_truth.txt`, `critical_terms.json`, stored `whisper_*.json`). Not reproducible from a script and not published (no publication consent for the audio). Person 1 shares a copy on request; place it at these paths unchanged (the tests check the stored hashes). |
| `arabic_transcripts` | `data/transcripts/visit_002` | `transcript.json` and `transcript_with_warnings.json` of visit_002 (Phase 1). Shared together with `arabic_visits`. |
| `english_visits` | `data/sample_audio/visit_004` ... `visit_011` | PriMock57 (CC BY 4.0, https://github.com/babylonhealth/primock57, commit `cd2ac707ad03cb4d2531f4ec6b90c659bf4357c5`; audio via Git LFS). For each visit: `python transcription/prepare_primock.py --repo <clone> --audio <folder with the two .wav> --consultation <id> --visit <visit> --topic <topic> --commit cd2ac707ad03cb4d2531f4ec6b90c659bf4357c5`, with the consultation ids in `data/sample_audio/ENGLISH_DATASET_SELECTION.md`. `critical_terms.json` is the project's hand-written annotation and is not produced by the script: Person 1 shares it on request. Attribution: `data/sample_audio/PRIMOCK57_ATTRIBUTION.md`. |
| `hebrew_scenarios` | `data/sample_audio/hebrew_synthetic/scenario_01` ... `05` | `python transcription/prepare_hebrew_scenarios.py` (text only, no audio, refuses to overwrite). Verified: `script.json` and `ground_truth.txt` are byte-identical to the evaluated copies; `critical_terms.json` and `metadata.json` differ only in the creation date and, for metadata, the audio fields added by TTS. Audio (optional, macOS only): `python transcription/synthesize_hebrew_tts.py --scenario <name>`. |
| (no tests) Arabic long scenarios | `data/sample_audio/arabic_synthetic/ar_long_01`, `ar_long_02` | `python transcription/prepare_arabic_long_scenarios.py`, then `python transcription/synthesize_arabic_tts.py` (macOS `say`, voice Majed). Synthetic speech only. |

Results under `transcription/results/` are local too; the two tests that compare against a stored result
(`ArabicEvaluationUnchangedTests`, `StoredVisitRegressionTests.test_visit_001_and_002_warnings_unchanged`) skip when
that file is absent.
