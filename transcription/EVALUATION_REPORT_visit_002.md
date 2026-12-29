# Speech-to-Text Evaluation — visit_002, and comparison with visit_001

**Project:** Rafiq – Clinical Encounter & Referral Agent · **Module:** Person 1 (Transcription)
**Date:** 2026-12-10 · **Models:** Whisper Turbo, Whisper Large-v3 (the two best from visit_001)
**Methodology, environment and normalization:** identical to [EVALUATION_REPORT.md](EVALUATION_REPORT.md).

> **Synthetic data.** visit_002 is a **simulated** Palestinian Arabic consultation generated with
> Hamsa AI TTS (13 clips, 46.85 s, 136 reference words). Its ground truth is the TTS script and is
> **pending manual audio verification** (`data/sample_audio/visit_002/metadata.json`). Two synthetic
> recordings (243 words in total) are still far too few to establish general model accuracy.

---

## 1. Setup (same as visit_001)

* `language="ar"`, `task="transcribe"`, `word_timestamps=True`, FP32, `beam_size=5`, `best_of=5`,
  default temperature fallback. Two timed repeats per run, and the output was identical in both for every run.
* CPU and MPS, each model in a fresh process (`benchmark_models.py --visit-dir data/sample_audio/visit_002`).
* **No model was downloaded again** (`download_s = cached` for all four runs).
* **MPS output was identical to CPU** (text and segments) for both models, so the accuracy below applies to both devices.
* No segment needed temperature fallback (all decoded at T = 0) in either visit.

## 2. Evaluation change made for this visit

**Requirement:** a negated finding must not be scored as correct just because the symptom word appears.

**What changed.** `evaluate.py` now supports `"polarity": "positive"` on a critical term. If every
occurrence of the matched phrase has a negation word in the 2 tokens before it (ما، وما، مش، لا،
بدون، مفيش، …), the term is scored `meaning_changed`. So "وما معي غثيان" no longer counts as nausea present.

**Where it applies.** 12 positive findings in visit_002: symptoms, penicillin allergy, diabetes,
medications, temperature, glucose and lab tests. The flags were added before any visit_002 output was
inspected; see the `changelog` in `critical_terms.json`.

**Backward compatibility.** Terms without the field behave exactly as before. visit_001 was
re-evaluated into a scratch folder and its results were **identical**, and no visit_001 file was
modified (checked by hash).

**Tests.** Three new unit tests cover this; all 14 pass. Each corrupted-transcript check (nausea,
abdominal pain, Metformin, kidney tests, dizziness and penicillin allergy each negated) is correctly
flagged `meaning_changed`.

## 3. Results — visit_002 (46.85 s audio, 136 reference words)

| Model | Device | WER raw | **WER norm** | CER raw | **CER norm** | S/D/I (norm) | Correct | Load (s) | Transcribe (s) | **RTF** | Peak RSS (GB) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Turbo | CPU | 28.68% | 27.21% | 9.56% | 9.02% | 31/2/4 | 103 | 2.99 | 30.10 | 0.642 | 5.7 |
| **Large-v3** | CPU | **21.32%** | **21.32%** | **7.81%** | **7.54%** | **26/2/1** | **108** | 5.18 | 124.23 | 2.652 | 9.0 |
| Turbo | MPS | (same as CPU) | | | | | | 2.88 | **19.34** | **0.413** | 5.2 |
| Large-v3 | MPS | (same as CPU) | | | | | | 6.64 | 43.85 | 0.936 | 6.1 |

Raw S/D/I/H: Turbo 33/2/4/101 · Large-v3 26/2/1/108. Transcribe time is run 1; the means are in the CSV.
Turbo's CPU RTF rose from 0.46 (visit_001) to 0.64 here. Both repeats agree (30.1 s, 28.9 s) and there
was no temperature fallback, so the cause is **not identified**. It may be system load; treat it as
measurement variance until repeated.

## 4. Medical meaning (separate from word matching)

### 4.1 Automatic strict check (22 terms)

| | Turbo | Large-v3 |
|---|---|---|
| exact or accepted variant | 12 | 13 |
| meaning_changed (negation lost/added, wrong number) | **0** | **0** |

The strict check fails whenever a spelling is off by one letter (e.g. البنسليم). It also misses the
correct spelling "ميلي جرام" for the dose, which I left out of the variant list by oversight; no
variants were added after seeing outputs. Hence the manual review below.

### 4.2 Manual clinical review

✅ correct · ≈ spelling differs, meaning recoverable by a human reader · ⚠ meaning lost or changed.
These are analyst judgements and need confirmation by a clinician.

| Focus item | Reference | Turbo | Large-v3 |
|---|---|---|---|
| **Negation: vomiting** | لا ما استفرغت | ≈ لأ ما استفرفته (negation kept, verb garbled) | ✅ لا ما استفرغت |
| **Negation: diarrhea** | وما عندي إسهال | ✅ ما عندي إسهال | ✅ |
| **Negation: hypertension** | بس ما عندي ضغط | ✅ | ✅ |
| **Penicillin allergy (positive)** | وعندي حساسية من البنسلين | ≈ …من البنسليم (allergy is positive and not negated; drug name off by one letter) | ≈ same |
| **Metformin** | ميتفورمين | ≈ ميت فارمين | ≈ متفرمين |
| **Dose 500 mg** | خمسمية مليغرام | ✅ 500 ميلي جرام | ✅ 500 ميلي جرام |
| **Twice daily** | مرتين باليوم | ✅ | ✅ |
| **Vitamin D, once weekly** | فيتامين دي مرة بالأسبوع | ✅ | ✅ |
| **Glucose 220** | ميتين وعشرين | ✅ | ✅ |
| **Temperature 37.5** | سبعة وثلاثين ونص | ✅ 37 ونص | ✅ 37.5 |
| **Type 2 diabetes** | سكري من النوع الثاني | ✅ | ✅ |
| Diabetes duration | من خمس سنين | ✅ من 5 سنين | ✅ من 5 سنين |
| **Blood test (CBC)** | فحص دم شامل | ✅ | ✅ |
| **Kidney function** | وظائف الكلى | ≈ وضائف الكلا | ≈ وظائف الكلا |
| Urine test | وفحص بول | ✅ | ✅ |
| Abdominal pain | بمغص قوي ببطني | ≈ …ببطمي | ≈ …ببطمي |
| Nausea | غثيان | ≈ جثيان | ≈ جثيان |
| Dizziness | ودوخة | ≈ وضوخة | ≈ وضوخة |
| Kupat Holim | كوبات حوليم | ≈ كوبات حليم | ≈ كوبات حليم |
| Hospital | عالمستشفى | ✅ على المستشفى | ✅ المستشفى |
| Referral | احتجتي تحويلة | ≈ احتجت تحويلها | ≈ احتجت تحويلها |
| **Total ⚠ (meaning lost)** | | **0** | **0** |
| **Total ≈ (needs a human to recover)** | | 9 | 8 |

**Other findings:**
* **All negations were preserved by both models.** No symptom, allergy or medication had its polarity flipped.
* **All numbers were correct in both models:** 37.5, 5 years, 500 mg, 220. The models write digits
  where the reference uses number words; WER counts this as an error, but the clinical value is correct.
* **Turbo invented a personal name.** "تفضلي اقعدي" became "تفضل **يا جودي**" ("please, Judy"). It is not clinical, but a
  made-up name in a medical record is a hallucination risk. Large-v3: "تفضلي قعدي" ✅.
* **Doctor's question "قستي السكر اليوم"** became "جسد/جست السكر" in both models, so the verb "measured" is lost. The
  glucose value itself is correct.
* "بتوخديها" became "بتفضيها" in both models. Small made the same error in visit_001.
* **Patterns shared by both models**, possibly from the TTS pronunciation; listen to check:
  غثيان→جثيان، ودوخة→وضوخة، ببطني→ببطمي، البنسلين→البنسليم، حوليم→حليم، قستي/قست→جست، and the missing
  feminine ‑ي (تعملي، احتجتي، بعطيكي), as in visit_001.

## 5. Comparison: visit_001 vs visit_002

| Model | Visit | WER norm | CER norm | Errors / ref. words | ⚠ meaning lost (manual) | RTF CPU | RTF MPS |
|---|---|---|---|---|---|---|---|
| Turbo | visit_001 | **15.89%** | **3.65%** | 17 / 107 | **0** / 16 | **0.458** | **0.288** |
| Turbo | visit_002 | 27.21% | 9.02% | 37 / 136 | **0** / 22 | **0.642** | **0.413** |
| Turbo | **pooled** | 22.22% | 6.74% | 54 / 243 | 0 / 38 | | |
| Large-v3 | visit_001 | 16.82% | 4.74% | 18 / 107 | 1 / 16 | 2.024 | 0.713 |
| Large-v3 | visit_002 | **21.32%** | **7.54%** | 29 / 136 | **0** / 22 | 2.652 | 0.936 |
| Large-v3 | **pooled** | **19.34%** | **6.35%** | **47 / 243** | 1 / 38 | | |

(Pooled = corpus-level over both visits: total errors / total words. Source: `results/visit_002/cross_visit_comparison.{json,csv}`.)

* **The winner flipped between visits.** Turbo was 1 word better on visit_001, while Large-v3 is 8 words better on
  visit_002. Pooled, Large-v3 is ahead by 7 words (2.9 WER points, 0.4 CER points).
* **Medical meaning is equivalent.** Neither model inverted a negation or changed a number in either visit.
  Large-v3 had one meaning error in visit_001 (the shortness-of-breath question); Turbo had none in either visit.
  Turbo invented one non-clinical name in visit_002.
* **Speed:** Turbo is consistently faster: **4.1×** on CPU and **2.3×** on MPS for visit_002 (4.4× and 2.5× for visit_001).
  Large-v3 on CPU is always slower than real time. On MPS it is just under real time (RTF 0.71–0.94).

## 6. Is Turbo still the better provisional choice?

**Yes, but with less confidence than after visit_001.**

* Turbo is **no longer the accuracy leader**: Large-v3 has the lower pooled WER and CER.
* On what matters most clinically (negations, medications, doses, numbers, allergies), the two
  models are **tied**. Across the 38 critical items, Turbo lost the meaning of 0 and Large-v3 of 1
  (the shortness-of-breath question in visit_001). Turbo also invented a non-clinical name in
  visit_002.
* Turbo is **2.3–4.4× faster**. On MPS it handles about 2.4–3.5 s of audio per second; Large-v3 handles about 1.1–1.4.

So Turbo still gives the better accuracy/speed balance. However, **Large-v3 on MPS is now a strong
alternative** if transcription runs as a batch after the visit and a ~2.3× longer wait is acceptable.
With only 243 synthetic words the 7-word gap is not conclusive. **Make the final choice after
visit_003+, ideally with non-TTS speech.**

## 7. Limitations and manual tasks

1. Ground truth **not verified by listening**: clip order (especially 02 vs 13), the shared error
   patterns in §4.2, and the feminine forms. It was not changed and is not marked verified.
2. Two synthetic TTS visits, two voices each; real clinical audio will differ.
3. WER penalizes digits vs number words and dialect spelling (37.5 vs سبعة وثلاثين ونص).
4. The polarity check looks only 2 tokens back, so it will not catch long-range negation or negation that comes after the finding.
5. "ميلي جرام" was missing from the visit_002 dose variants (oversight, documented, not patched after seeing outputs).
6. The Turbo CPU slowdown on visit_002 is unexplained (§3).
7. Manual clinical judgements need confirmation by a clinician.

## 8. Files (new for this step)

| Path | Content |
|---|---|
| `data/sample_audio/visit_002/whisper_{turbo,large_v3}{,_mps}.json` | Original model outputs (never edited) |
| `transcription/results/visit_002/runs/*.run.json` | Timing and environment for each run |
| `transcription/results/visit_002/evaluation_results.json`, `evaluation_summary.csv`, `medical_terms.csv` | visit_002 evaluation |
| `transcription/results/visit_002/cross_visit_comparison.{json,csv}` | visit_001 vs visit_002, plus pooled results |
| `transcription/compare_visits.py` | Reusable cross-visit comparison (pooled corpus metrics) |
| `transcription/evaluate.py` | + `polarity: positive` negation-context check (backward compatible) |
| `tests/test_evaluation.py` | + 3 polarity tests (14 total) |

Reproduce: `.venv/bin/python transcription/evaluate.py --visit-dir data/sample_audio/visit_002`, then
`.venv/bin/python transcription/compare_visits.py --visits visit_001 visit_002 --predictions whisper_turbo whisper_large_v3 --out-dir transcription/results/visit_002`.
