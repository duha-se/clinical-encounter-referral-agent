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

These tests read `data/sample_audio/visit_001…003` (Arabic recordings and annotations) or stored results, and
fail or error on a fresh clone without that data: `test_app`, `test_audio_intake`, `test_clinical_context`,
`test_consent`, `test_guardrails`, `test_pipeline`, `test_recorder`, `test_review`, `test_review_flow`,
`test_review_guardrail_refresh`, `test_review_screen`, `test_sentence_segmentation`, `test_team_contract`,
`test_transcription`, `test_evaluation`. Tests that build their own audio (for example `test_duration_limit`,
`test_negation_scope`) do not need it. The data can be shared separately with the team on request.

## Integration limitations (shared files not in this checkpoint)

- **`i18n/ar.json`, `i18n/en.json`, `i18n/he.json`:** the transcript screen's strings (the `review` namespace,
  about 230 lines per language, additions only) are a change to shared team files. They are not committed until
  Duha approves them. Until then the team app's transcript page (`ui/review_screen.py`, wired by `ui/layout.py`)
  shows raw keys or the generic error text. These tests also need them:
  - `test_review_screen`
  - `test_recorder` (upload strings)
  - `test_duration_limit::DurationLimitTests::test_clear_message_in_three_languages` (10-minute message)
- **`.gitignore`:** the proposed additions are not committed. They ignore encounter folders, review drafts, `*.pt`
  model weights and extra virtual environments.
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
