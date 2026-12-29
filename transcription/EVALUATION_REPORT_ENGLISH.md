# English evaluation: transcription accuracy, medical safety and latency (Person 1)

Status: measured results, 2026-12-17/18. Guardrails v0.4.0 and the medical lexicon were frozen and not changed.
Production ASR configuration was **not** changed. Nothing in this report was committed.

## 1. Data

* **Source.** PriMock57 mock primary-care consultations (CC BY 4.0, see `data/sample_audio/PRIMOCK57_ATTRIBUTION.md`).
  These are simulated consultations played by actors and clinicians, with no real patients. Audio is a 2-channel
  telephone/remote recording mixed to mono.
* **Eligible visits (≤ 600 s recording limit):** visit_004 (563 s), visit_007 (542 s), visit_009 (432 s),
  visit_010 (582 s), visit_011 (446 s), for 6,623 reference words.
  visit_005, 006 and 008 are longer than 600 s and are **excluded, not truncated** (see `ENGLISH_DATASET_SELECTION.md`).
* Four of five visits are ≥ 540 s, so latency claims rest on long recordings, not short excerpts.

## 2. Method

* `evaluate.py --language en`: raw and normalized WER/CER (Whisper EnglishTextNormalizer per comma chunk),
  S/D/I, critical-term checks (`critical_terms.json` per visit, 102 terms).
* `compare_visits.py`: **pooled** WER/CER = total errors / total reference words.
* `latency_benchmark.py` + `evaluate_latency.py`: cold and warm runs per config, per-stage timing, RTF, peak memory,
  word-timestamp agreement with the CPU FP32 beam-5 baseline, word-probability coverage, and pipeline acceptance
  (`transcript_validation`).
* Clinical phrase scan: every dose/frequency/puff phrase in each run compared with the baseline output
  (`results/english/latency/clinical_phrase_scan.txt`).
* `evaluate_guardrails.py` on the reference and on the production ASR output, with 35 clinically expected findings
  (`results/english/expected_findings_english.json`, written before the guardrail run).
* Hardware: Apple M5, 24 GB, macOS; openai-whisper 20250625, torch 2.15; MLX (`mlx-whisper` 0.4.3) only as an
  investigation, outside the project environment.

## 3. Model comparison (production decoding: beam 5, word timestamps), 5 visits

| Model | Device | Pooled WER (norm) | Pooled CER (norm) | Critical terms | Time per visit (s) | Notes |
|---|---|---|---|---|---|---|
| **Turbo** | CPU FP32 | **12.64%** | 8.36% | 93/102 | 136–200 | baseline |
| **Turbo** | MPS FP32 | **12.67%** | 8.40% | 93/102 | 79–130 | current production; text identical to CPU on 4/5 visits |
| Small | CPU | 14.34% | 9.73% | 91/102 | 96–158 | |
| Medium | CPU | 14.68% | 10.14% | 95/102 | 309–499 | many deletions (537) |
| Large-v3 | CPU | 15.40% | 10.62% | 93/102 | 458–1815 * | slower than real time |
| Large-v3 | MPS | 18.01% | 13.04% | 95/102 | 182–663 * | 235 insertions on visit_010 (hallucinated text) |

\* Large-v3 and Medium ran partly on battery (after 00:46) and possibly through system sleep, so their times are
upper bounds. They are far outside 60 s in any case, and their accuracy is not better than Turbo.

**Turbo is the most accurate model in English too**, the same ranking as in Arabic.

## 4. Latency and accuracy of decoding/runtime configurations (Turbo)

Full visits: 5 visits × (cold + warm) × 3 repetitions unless noted. Total = load + audio + ASR + validation.

| Configuration | Full-visit total (s) | Longest visit ≥ 540 s | 40 s target | 60 s max | Pooled WER | Terms | Clinical errors |
|---|---|---|---|---|---|---|---|
| CPU FP32 beam5 + word ts (baseline) | 136–200 | 191–200 | no | **no** | 12.62% | 93/102 | none |
| MPS FP32 beam5 + word ts (production) | 80–125 | 117–125 | no | **no** | 12.62% | 93/102 | none |
| MPS FP16 beam5 + word ts (582 s/480 s excerpts) | 97–106 | – | no | **no** | (excerpts) | – | – |
| MPS FP32 greedy + word ts (480 s excerpt) | 61.6 | – | no | **no** | – | – | – |
| **MPS FP16 greedy + word ts** | 33.9–52.1 | 42–52 | no (0/18 long runs) | yes on full visits; 483 s excerpt 63.4 s (battery) | 14.08% | 568/612 | **inserted dose/frequency dialogue: visit_011 in 4/6 runs, incl. "four times a day? Yes" and "three times a day? No"** |
| MPS FP16 greedy + word ts + hallucination_silence_threshold 2 | 34–74 | up to 72 | no | **no** | 15.91% | – | bursitis diagnosis lost on visit_007 6/6 |
| MLX FP16 greedy + word ts | 16.6–26.7 | 21–23 | **yes** | yes | 13.77% | 552/612 | **ibuprofen "two times a day" → "three times a day" (visit_007, 6/6)**; visit_009 rejected by validation 6/6 |
| MLX / MPS greedy without word timestamps | 15–33 (582 s) | – | yes | yes | – | – | **not acceptable: no word timestamps** |

Word probabilities were present for 100% of words in all configurations. Word timestamps agreed with the
baseline for ≥ 91.7% of words within 0.5 s (p95 ≤ 0.8 s). Word timestamps cost about 17 s (MPS) and about 8 s (MLX) on a 582 s recording.

### Medical safety finding (decisive)

The clinical phrase scan shows that **every configuration fast enough for 60 s changed or invented medication
information**:

* MLX FP16 greedy: the ibuprofen frequency is wrong in every run (deterministic).
* MPS FP16 greedy: on visit_011 it repeats the dosing question/answer exchange in 4 of 6 runs. In one run it produces
  "Do you take it four times a day? Yes" and "three times a day? No". Neither was said. The critical-term checker
  did **not** detect this, because the correct phrase is also present; only the phrase scan found it.
  This is non-deterministic: MPS runs differ from run to run.
* Beam-5 configurations (CPU and MPS FP32) produced no dose, frequency or negation change on any visit.

Under the rule "reject optimizations that introduce unacceptable medical errors", **no tested configuration
meets both the medical-accuracy requirement and the 60 s maximum on English recordings close to 10 minutes.**
The production configuration (MPS FP32 beam 5) is accurate but takes 80–125 s for 432–582 s recordings.

### Other reliability findings

* **Tail segments.** Whisper sometimes emits empty, zero-length segments at the very end of the audio. The
  transcript validator rejects these ("segments not in time order"). Seen with MLX (visit_009 6/6) and also with the
  CPU beam-5 baseline on 300 s/480 s excerpts, so it is a Whisper behaviour, not specific to one configuration.
  A proposed fix (drop zero-length empty trailing segments before validation, logged) needs approval.
* **Orchestrator timeout.** The shared orchestrator times out after 30 s; no accurate configuration fits it. This
  is reported to Duha and was not changed.

## 5. Pipeline validation (production configuration)

| Check | Result |
|---|---|
| No consent | refused (`consent_required`) |
| 601 s | refused at validation (`too_long`), nothing stored |
| 582 / 599 / 600 s | accepted; wall 121.7 / 144.4 / 146.4 s (ASR 120.7 / 143.4 / 145.5 s, everything else ≈ 1 s) |
| Truncation | none: processed samples identical to the input; original audio kept |
| Segments / timestamps | in time order; last end ≤ audio duration; 100% words with probability |
| Peak memory | 5.6 GB RSS |

## 6. Medical error analysis (production output, whisper_turbo_mps)

Critical terms missed (9/102):

| Visit | Term | ASR output | Type |
|---|---|---|---|
| 004 | salbutamol | lost | **medication omission** |
| 004 | eczema | lost | history omission |
| 004 | temperature "thirty seven" | "3…" | value |
| 009 | metformin, losartan, amlodipine | "melt form in low certain and I'm low dp" | **3 medications garbled** (guardrail flags a near-miss for "melt form in") |
| 009 | "no but … tingling" | "not but …" | negation wording |
| 010 | bowel cancer (family history) | "of cancer" | omission |
| 011 | mebeverine | "mebervine" | spelling (near-miss) |

Doses, frequencies and allergies (peanuts, penicillin, clindamycin) were transcribed correctly by the production
configuration. Large-v3 recognised "melformin" closer to the reference but adds hallucinated text.

## 7. Guardrails v0.4.0 on English (not modified)

Reference transcripts: **28 of 35** expected findings correct (visit_004 8/10, 007 3/5, 009 7/9, 010 5/6, 011 5/5).
Remaining guardrail issues (generalization gaps, **not fixed**, by design):

1. **Hedged symptom phrases.** "kind of short of breath" → dyspnea not detected.
2. **Spoken values.** "thirty seven" as an answer to a temperature question → not recognised as a value. Written-out
   frequency "two times a day" in a long turn → not flagged (detected when the ASR writes it in a short sentence).
3. **Terms missing from the lexicon.** "type two diabetes" and planned "blood tests" are not detected.
4. **Family history.** "my dad has got heart disease" is reported as the patient's affirmed condition.
5. **Uncertain denial.** "I didn't have any fever … not sure … I don't think so" → reported as affirmed fever.
6. On ASR output, low-confidence warnings dominate (65–168 per visit), which reduces their usefulness for review.

## 8. Comparison with Arabic: caveats

Arabic (3 synthetic visits, 251 reference words): Turbo pooled normalized WER 21.4%. English (5 visits, 6,623 words):
12.6%. **These numbers are not directly comparable** and the difference must not be attributed to language alone:
the Arabic set is small TTS/synthetic dialect speech with non-standard spelling (spelling variants count as errors),
while English is human-acted telephone speech, much longer, with a different normalizer. The model ranking is the
same in both (Turbo best, Large-v3 not better). The Hebrew evaluation and the Arabic latency runs (phase E) are
reported separately.

## 9. Measurement conditions

Runs were logged with power state. Some runs happened on battery or across a system sleep (20:34–21:31). Sleep
pauses `perf_counter`, but CPU/GPU clocks differ by power state. Affected sets are labelled in
`results/english/latency/latency_summary.json` (`power`, `runs_power`). A reduced AC repeat (phase D) checks the
power-affected values (see §10).

## 10. AC power repeat (phase D)

Run 2026-12-18 12:53–13:02. AC was sampled every 10 s during each run, with 58/58 samples on AC; exit code 0 and
output present for every run. Kept separately (`*_full_ac_rep1.json`, `*_ac.json`). No earlier result was overwritten.

| Config / audio | Earlier (power) | AC repeat (cold / warm) | Difference |
|---|---|---|---|
| MPS FP16 greedy, visit_010 (582 s) | 48.7–51.3 s (mixed) | 49.2 / 50.6 s | < 5% |
| MPS FP16 greedy, visit_007 (542 s) | 49.1–52.1 s (mixed) | 51.8 / 50.3 s | < 5% |
| MPS FP16 greedy, 483 s excerpt | 63.4 / 54.6 s (battery) | 57.2 (60.0 incl. load) / 54.7 s | cold run ≈ 10% faster on AC |
| MPS FP32 beam5, 483 s excerpt | 119.7 / 124.8 s (sleep/battery) | 124.8 / 119.3 s | < 5% |

Conclusion: the power state did not change any verdict. The battery cold run of MPS FP16 greedy on the 483 s
excerpt was ≈ 10% slower; on AC it stays under 60 s (60.0 s including model load). The configuration is
rejected on medical grounds anyway (§4), so no further repetitions were run. Both configurations again hit the
empty-trailing-segment validation error on the cold excerpt run.

## 11. Conclusions and proposals (not implemented)

1. Keep the production configuration (Turbo, MPS FP32, beam 5, word timestamps) for now: most accurate, no clinical
   errors, but **80–146 s for 7.5–10 min recordings: does NOT meet the 60 s maximum.**
2. Do not adopt greedy decoding (MPS FP16 or MLX): medically unsafe in our measurements.
3. To reach ≤ 60 s **after the end of recording** without reducing decoding quality, transcribe during recording
   (chunked/incremental transcription of completed 30 s windows with beam 5). Only the last chunk is then
   transcribed after the stop. This is a design proposal; it affects the shared flow and needs coordination with Duha.
4. Approve or reject the proposed fix for empty trailing segments.
5. Guardrail gaps in §7 are documented for the next guardrails revision. They were not fixed here.
