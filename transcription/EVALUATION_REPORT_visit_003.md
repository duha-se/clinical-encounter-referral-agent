# Speech-to-Text Evaluation — visit_003, and comparison across the three Arabic visits

**Project:** Rafiq – Clinical Encounter & Referral Agent · **Module:** Person 1 (Transcription)
**Date:** 2026-12-17 · **Models:** Whisper Small, Medium, Large-v3, Large-v3-Turbo
**Methodology, environment and normalization:** identical to [EVALUATION_REPORT.md](EVALUATION_REPORT.md) and
[EVALUATION_REPORT_visit_002.md](EVALUATION_REPORT_visit_002.md).

> **PROVISIONAL.** visit_003 is a **simulated** Palestinian Arabic consultation (lower back pain, male doctor and
> male patient, 18 turns, 92.87 s, 200 reference words). Its reference is the intended script and is **not yet
> verified by listening** (`data/sample_audio/visit_003/metadata.json`). How the audio was produced (human or TTS) is
> not documented. Three synthetic recordings (443 words) are far too few to choose a final ASR engine.

---

## 1. Setup

* `language="ar"`, `task="transcribe"`, `word_timestamps=True`, FP32, `beam_size=5`, `best_of=5`, default temperature
  fallback; two timed repeats per run; each model in a fresh process
  (`benchmark_models.py --visit-dir data/sample_audio/visit_003`). Same settings as visit_001/002.
* CPU: all four models. MPS: Turbo and Large-v3. **No checkpoint was downloaded** (all cached).
* **MPS output = CPU output** (text and every segment) for Turbo and Large-v3. The only CPU work inside MPS runs is
  the documented word-timing DTW step (`runtime_workarounds`). No other CPU fallback.
* Both repeats gave identical output in every run. No segment needed temperature fallback.
* One difference to visit_001/002: `full_visit.wav` has **0.3 s of silence between turns** (pauses ≈ 0.5 s);
  visit_001/002 have none.

## 2. Results — visit_003 (provisional)

| Model | Device | WER raw | **WER norm** | CER raw | **CER norm** | S/D/I (norm) | Medical terms (strict) | Load s | Transcribe s | **RTF** |
|---|---|---|---|---|---|---|---|---|---|---|
| Small | CPU | 36.5% | 33.5% | 12.3% | 11.5% | 51/11/5 | 15/33 | 0.77 | 36.2 | 0.39 |
| Medium | CPU | 39.0% | 23.5% | 11.2% | 7.0% | 44/1/2 | 19/33 | 2.40 | 131.8 | 1.42 |
| Large-v3 | CPU | 39.0% | **19.5%** | 9.6% | **5.0%** | 34/3/2 | 22/33 | 6.07 | 191.9 | 2.07 |
| Large-v3 | MPS | (same output) | 19.5% | | 5.0% | | 22/33 | 6.89 | 69.6 | 0.75 |
| Turbo | CPU | **24.5%** | 20.5% | **6.7%** | 5.7% | 34/4/3 | **24/33** | 2.42 | 41.9 | 0.45 |
| Turbo | MPS | (same output) | 20.5% | | 5.7% | | 24/33 | 2.91 | 26.3 | **0.28** |

Raw WER is high for Large-v3 and Medium because they add punctuation; normalized WER removes it.
**`meaning_changed` = 0 for every model** in the strict automatic check. The check is strict: a recognizable
spelling that is not in the pre-defined variants (for example `الإبوبروفين`) counts as `missing`. Variants were
written before any model ran and were **not** extended from model outputs.

## 3. Medical meaning (manual clinical reading, Turbo and Large-v3)

`results/visit_003/medical_error_analysis.json`, 26 findings:

| | Preserved | Degraded but readable | Lost | **Meaning risk** |
|---|---|---|---|---|
| Turbo | 16 | 8 | 1 (خدر → خضر) | 1 |
| Large-v3 | 14 | 9 | 2 (خدر → خضر; **ضغط → ضفت**: hypertension no longer readable) | 1 |

* **Meaning risk (both, also Medium):** "ولا صعوبة بالتبول" → **"وأنا صعوبة بالتبول"**. The negation is lost, so the
  text can be read as the patient *having* difficulty urinating. The strict check only says `missing`. Must be
  checked by listening: three models hear the same thing.
* **Allergies:** all models keep "عندي حساسية من الإبوبروفين بس ما عندي حساسية من البنسلين" in the right order:
  ibuprofen affirmed, penicillin denied, **not swapped**.
* **Diabetes / hypertension:** "ما عندي سكري بس عندي ضغط" is correct in Turbo. Large-v3 writes "ضفت".
* **Doses:** amlodipine 5 mg once daily and paracetamol 500 mg are correct in Turbo and Large-v3. The drug names are
  split or misspelled (أملو ديبين، براسيتامول/باراستامول). "مرتين مبارح" → "مرتين بارح".
* **Referral:** the condition "بنقرر إذا بتحتاج" is kept by all models, so no model states the referral as issued.
  The word "للعلاج" is garbled ("للعناج").
* **Hallucinations:** none with invented clinical content (2–5 insertions per model, all fragments).
* **Errors made by every model:** خدر→خضر، التخت→التفت، ع إجري→ع جري، "آه" at the start of turn 6 missing,
  "صارلي خمس تيام"→"صار لي خمسة أيام". These are reference-verification candidates
  (`reference_check_candidates` in `evaluation_results.json`), not automatic reference corrections.

## 4. Current Person 1 pipeline on visit_003 (Turbo, MPS, app defaults)

* **Consent:** refused without a consent record (`consent_required`, stage `validate`) before anything was stored.
  With simulated consent: validate → preprocess → transcribe → guardrails → validate_transcript → prepare, 29.9 s, no
  fallback, auto language detection = `ar`.
* **Speech evidence:** `detected`, 24.0 s voiced. 0 segments flagged as possible non-speech.
* **Schema and runtime validation:** passed. No absolute paths in the transcript. The review opens
  (`pending_review`). **Nothing was approved.**
* **Sentence segmentation:** 19 units, the same as Whisper's 19 segments (no joins were needed), and identical
  recognized words. All 17 turn borders fall inside the pause (≤ 0.48 s), so **no unit mixes doctor and patient**.
  One unit is the patient's "أه؟", split from turn 12. Segmentation takes 5.8 ms.
* **Confidence:** mean word probability per unit 0.91–0.998, except "أه؟" (0.61, flagged `low_confidence`).
* **Guardrails:** 28 warnings, 13 requiring confirmation, 6 open critical.
  * Correct: ibuprofen allergy affirmed and penicillin allergy **negated** (both required); "ما عندي حرارة" negated;
    "لا ما عندي تنميل" negation flagged; amlodipine and paracetamol as near-miss medications (required); 5 mg,
    "مرة باليوم", 500 mg as critical values.
  * **Bug A (Person 1, not fixed, needs approval):** "ما عندي سكري بس عندي ضغط من 3 سنين" produces **no** diabetes
    negation and **no** hypertension term. Instead it gives "Blood pressure reading. Confirm both values." with
    systolic = 3. Cause: any number within 5 tokens after a vital keyword (ضغط، سكري) is read as a measurement, and
    the condition words are then skipped (`detect_critical_values` / `skip` in `guardrails.analyze`). A duration
    ("من 3 سنين") is not distinguished from a reading. The sentence still requires confirmation, but with the wrong
    message, and two findings are missing. Hypertension is not *negated*; it is not detected.
  * **Bug B (Person 1, not fixed):** "قبل ما يبلش الوجع" ("before the pain started") is read as a negation of pain
    (required warning). "قبل ما" is a temporal conjunction.
  * Not covered by the lexicon: تنميل، خدر، صعوبة بالتبول، ضعف — no term warnings. "وأنا صعوبة بالتبول" gets no
    warning at all.
  * The doctor's questions ("زي السكري أو ضغط الدم", "عندك حرارة") are shown as `affirmed` info terms. Speaker
    attribution is still open (Person 2).
  * The conditional referral is `not_assessed`: the guardrails do not mark it as conditional.

## 5. Comparison across the three Arabic visits

Turbo and Large-v3 (`results/visit_003/cross_visit_comparison.{json,csv}`; the visit_002 comparison is unchanged):

| Model | visit_001 WER/CER | visit_002 WER/CER | visit_003 WER/CER | **Pooled WER/CER (443 words)** | Medical (strict) |
|---|---|---|---|---|---|
| Turbo | 15.9% / 3.7% | 27.2% / 9.0% | 20.5% / 5.7% | **21.4% / 6.3%** | 49/71 |
| Large-v3 | 16.8% / 4.7% | 21.3% / 7.5% | 19.5% / 5.0% | **19.4% / 5.7%** | 48/71 |

Small and Medium (visit_001 and visit_003 only): Small 33.6% → 33.5% WER; Medium 26.2% → 23.5%.

* Large-v3 has a slightly lower pooled WER (−2.0 points). Turbo keeps as many or more terms in 2 of 3 visits, is
  ~4.6× faster on CPU (RTF 0.45 vs 2.07) and ~2.6× faster on MPS. In visit_003 Turbo is better on the clinically
  important hypertension sentence; in visit_002 Large-v3 was better.
* **No final engine is recommended** from three synthetic Arabic recordings with unverified references. Hebrew and
  English are not measured. Turbo remains the provisional default for the prototype because of speed, with
  Large-v3 as the accuracy option.

## 6. Limitations and manual tasks

1. Reference not verified by listening (list in `metadata.json` → `ground_truth.verify_by_listening`).
2. Clips 05 and 13 may have cut or unusual endings (05: last word fading at the end; 13: a short sound in the last
   60 ms).
3. Provenance (human or TTS) and usage permission unknown.
4. Bugs A and B above; lexicon gaps for neurological and urinary symptoms.
5. Three recordings, one dialect, simulated speakers.

## 7. Files (new)

* `data/sample_audio/visit_003/`: `01.wav`–`18.wav`, `full_visit.wav`, `files.txt`, `ground_truth.txt`,
  `script_intended.txt`, `critical_terms.json`, `metadata.json`, and the raw model outputs `whisper_small.json`,
  `whisper_medium.json`, `whisper_large_v3.json`, `whisper_large_v3_mps.json`, `whisper_turbo.json`,
  `whisper_turbo_mps.json`.
* `transcription/results/visit_003/`: `runs/*.run.json` (6), `evaluation_results.json`, `evaluation_summary.csv`,
  `medical_terms.csv`, `cross_visit_comparison.{json,csv}`, `medical_error_analysis.json`.
* `transcription/results/segmentation/phase5_visit_003_turbo.json`.
