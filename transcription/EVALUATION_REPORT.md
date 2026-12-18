# Speech-to-Text Model Evaluation — Whisper on Palestinian Arabic (visit_001)

**Project:** Rafiq – Clinical Encounter & Referral Agent
**Module:** Person 1 — Audio, Transcription & Review Interface
**Phase:** Speech-to-text model evaluation (pretrained models only, no fine-tuning)
**Date:** 2026-12-10
**Status:** Provisional. Based on **one synthetic recording**; see [Limitations](#8-technical-limitations).

> **Important.** The recording evaluated here is a **synthetic, simulated Palestinian Arabic medical
> conversation** generated with a text-to-speech system (Hamsa AI, two voices). It contains no real
> patient data. **One 50-second recording (107 reference words) is not enough to establish the
> general accuracy of any model.** Differences of one or two words between models are within the
> noise of this sample. The results show a direction for the next step; they do not prove a model is accurate.

---

## 1. Summary

| | Result (CPU, FP32, beam 5) |
|---|---|
| Lowest WER (raw and normalized) | **Whisper Turbo**: 19.63% raw / **15.89%** normalized |
| Lowest CER (raw and normalized) | **Whisper Turbo**: 4.74% raw / **3.65%** normalized |
| Best preservation of medical information | **Whisper Turbo** (16/16 critical items preserved on manual review; Large-v3 15/16) |
| Fastest (transcription time) | **Turbo ≈ Small**: 22.7 s vs 23.6 s CPU; 14.3 s vs 15.2 s MPS |
| Slowest | Large-v3: 100.4 s CPU (RTF 2.02), slower than real time |
| **Provisional recommendation** | **Whisper Turbo (`large-v3-turbo`)** |

Turbo matched or beat Large-v3 on every accuracy measure on this recording, and it was **4.4× faster
on CPU** and 2.5× faster on MPS. The largest model was not the best choice.

---

## 2. Evaluation methodology

1. **Baseline (frozen).** The original `evaluate.py` (whitespace-only preprocessing) was run unchanged
   on the existing `whisper_small.json`. Its output was saved unchanged in
   `results/visit_001/baseline_whisper_small.json`: WER 33.64%, CER 9.12%, S=33, D=1, I=2, H=73.
   The new evaluator reproduces these numbers exactly in its *raw* columns.
2. **Same settings for all models.** We found that the existing `whisper_small.json` was reproduced
   *bit-for-bit* by `language="ar", task="transcribe", word_timestamps=True, fp16=False,
   beam_size=5, best_of=5`. These are the Whisper CLI defaults. The Python API defaults to greedy decoding,
   which produced a *different* transcript. So these settings were used for **all** models, which keeps the
   original Small output directly comparable. All other options are the openai-whisper defaults
   (temperature fallback 0.0→1.0, `condition_on_previous_text=True`).
3. **Same audio.** `data/sample_audio/visit_001/full_visit.wav` (49.61 s, 16 kHz mono PCM),
   decoded once per run with Whisper's FFmpeg loader.
4. **One model per process.** `benchmark_models.py` runs each model in a fresh process, so load time and
   peak memory are not affected by models loaded earlier.
5. **Separate timings.** Download time, model load time, audio decoding and `model.transcribe()`
   are measured separately. Download is timed only if the checkpoint was not already cached.
   Transcription ran **twice** per model: the saved output is from run 1, and both runs gave identical
   text for every model, so decoding was deterministic.
6. **Metrics.** WER and CER from JiWER 4.0.0 (`process_words`, `process_characters`), computed twice:
   *raw* (whitespace collapse only, the same as the baseline) and *normalized* (§5). CER counts spaces as
   characters, which is the JiWER default.
7. **Medical accuracy.** Automatic check of 16 clinically important phrases (§7.1), plus a manual
   clinical review of every error (§7.2).
8. **MPS** (Apple GPU) was benchmarked as a separate experiment (§6.3).

**Raw outputs were never edited or corrected.** Normalization happens only in memory during evaluation.

---

## 3. Hardware and software environment

| Item | Value |
|---|---|
| Machine | Apple M5, 10 CPU cores (4 performance + 6 efficiency), 24 GB unified memory |
| OS | macOS 27.2.1 (build 26B131), arm64 |
| Free disk before downloads | 729 GB |
| Python | 3.12.16 (existing `.venv`) |
| PyTorch | 2.15.0 (MPS available), `torch.get_num_threads() = 4` on CPU |
| openai-whisper | 20250625 |
| JiWER | 4.0.0 |
| FFmpeg | 9.1 |
| Precision | FP32 on CPU and on MPS |

Model checkpoints (`~/.cache/whisper`): small 0.48 GB, medium 1.53 GB, large-v3-turbo 1.62 GB, large-v3 3.09 GB.
Memory was enough for every model (peak RSS ≤ 9.0 GB of 24 GB).

---

## 4. Dataset

| Item | Value |
|---|---|
| Recording | `data/sample_audio/visit_001/full_visit.wav`, 11 clips (`01.wav`–`11.wav`) joined with FFmpeg |
| Duration | 49.61 s |
| Content | Synthetic doctor–patient consultation in Palestinian Arabic: cough, chest pain, shortness of breath, Amlodipine 5 mg, allergies, chest imaging referral, Form 17 (طوفس سبعتاش), Kupat Holim (صندوق المرضى) |
| Speakers | 2 TTS voices (doctor, patient), Hamsa AI |
| Reference | `ground_truth.txt`, 11 lines, 107 words, written from the TTS script |
| Real patient data | None |

### 4.1 Reference verification (requires manual listening)

The reference was written from the **TTS input script**, not by listening to the audio. TTS engines do
not always pronounce the script exactly. **No audio listening was possible in this evaluation**, so the
reference has **not** been verified against the audio and was **not changed**.

To help with manual checking, the evaluator lists reference words that **every** model got wrong
(`reference_check_candidates` in `evaluation_results.json`). These are candidates to listen to; they do not prove the reference is wrong:

| Pattern | Reference words | All models produced | Comment |
|---|---|---|---|
| Feminine suffix ‑ي missing | يعطيكي، بتحسي، تعملي، تتأكدي | يعطيك، بتحس، تعمل، تتأكد | **Highest priority to listen to.** The TTS may have spoken the masculine form. Would also affect any gender detection later in the pipeline. |
| Spelling convention | دوا (×3) | دواء / دوة | Orthographic only |
| Word split | صارلي | صار لي | Orthographic only |
| Spelling of number / unit | تلات، مليغرام | ثلاث / 3، ملي جرام / ميلي جرام | Orthographic only; the value 5 mg is always kept |
| Hebrew loanword | طوفس سبعتاش | توفيس 17، طوف 17، طوفي السبعتاش، طوف السبعة طاش | Check the TTS pronunciation of "טופס 17" |
| Dialect verb | بتوخدي | بتخدي / بتفضي / بتخضي | Check the pronunciation |

**Action:** a team member should listen to clips 01, 02, 03, 05, 09, 10 and 11, then confirm or correct the
reference **from the audio only**. Do not use the model outputs to correct it.

---

## 5. Normalization rules

Implemented in `transcription/text_normalization.py` (`NormalizationConfig`, `DEFAULT_CONFIG`).
**Exactly the same configuration is applied to the reference and to every model.**

| # | Rule | Default | Detail |
|---|---|---|---|
| 1 | Unicode normalization | NFKC | Combines letters and marks into standard forms and expands presentation forms (e.g. the لا ligature) |
| 2 | Remove diacritics | on | U+064B–U+065F, U+0670, U+0610–U+061A, Quranic marks |
| 3 | Remove Tatweel (ـ) | on | U+0640 |
| 4 | Arabic-Indic digits → ASCII | on | ٥ → 5 (same meaning) |
| 5 | Remove punctuation | on | All Unicode `P*` characters (incl. ، ؛ ؟) are replaced by a space. Decimal separators between digits are **kept** (2.5 stays 2.5). Symbols such as + are kept |
| 6 | Normalize Alef | on | أ إ آ ٱ → ا |
| 7 | Whitespace | on | Runs of spaces collapsed, ends trimmed |
| – | ى → ي | **off** | Can distinguish words; available as an option |
| – | ة → ه | **off** | Can distinguish words; available as an option |

**Never removed or rewritten:** negation words (لا، ما، مش), medication names, numbers, units and any
other word. Normalization never removes a word; this is covered by a unit test. Number words are not
converted to digits (خمسة ≠ 5 in WER), so a model is penalized for writing 5 instead of خمسة. This is
noted as a limitation, not hidden.

---

## 6. Results

### 6.1 Main comparison (CPU, FP32, beam 5, same audio)

Normalized S/D/I/H are counted against the 107 normalized reference words.

| Model | WER raw | **WER norm** | CER raw | **CER norm** | S | D | I | Correct (H) | Load (s) | Transcribe (s) | Audio (s) | **RTF** | Peak RAM (GB) | Download (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Small | 33.64% | 33.64% | 9.12% | 8.94% | 33 | 1 | 2 | 73 | 0.76 | 23.57 | 49.61 | 0.475 | 2.7 | n/a ¹ |
| Medium | 42.99% | 26.17% | 11.31% | 7.48% | 25 | 0 | 3 | 82 | 2.49 | 69.86 | 49.61 | 1.408 | 5.7 | 24.96 |
| Large-v3 | 35.51% | 16.82% | 9.31% | 4.74% | 16 | 0 | 2 | 91 | 5.21 | 100.40 | 49.61 | 2.024 | 9.0 | 51.25 |
| **Turbo** | **19.63%** | **15.89%** | **4.74%** | **3.65%** | **15** | **0** | **2** | **92** | 2.31 | **22.73** | 49.61 | **0.458** | 6.4 | 26.48 |

Raw S/D/I/H (whitespace only): Small 33/1/2/73 · Medium 43/0/3/64 · Large-v3 36/0/2/71 · Turbo 19/0/2/88.
(Values are from `evaluation_summary.csv`. Transcribe time is run 1; the mean of two runs is in the CSV.)

¹ `small.pt` was downloaded on 2026-12-09, before timing was added, so its download time is **unavailable**.
Download times depend on network speed and are not model performance. The Small row's timings come from
`whisper_small_rerun_cpu`, whose output is byte-identical to the original `whisper_small.json`.

**RTF = transcription time ÷ audio duration.** RTF < 1 means faster than real time.

**Why raw and normalized differ so much for Medium and Large-v3:** both models add punctuation
(`طيب،`, `حرارة؟`), so in raw scoring every word with punctuation attached counts as an error.
Small adds no punctuation, so its raw and normalized WER are the same. Normalized scores are the fair comparison.

### 6.2 Side experiment: greedy decoding (Small)

| Model | WER norm | CER norm | Transcribe (s) | RTF |
|---|---|---|---|---|
| Small, greedy (`beam_size=1`) | 32.71% | 10.22% | 6.26 | 0.126 |
| Small, beam 5 (main) | 33.64% | 8.94% | 23.57 | 0.475 |

Greedy decoding is 3.8× faster, with about the same WER and worse CER. It also turned *بسعل* (I am
coughing) into *بس عال* and dropped *لا دكتور*. Not part of the main comparison.

### 6.3 MPS (Apple GPU) experiment, reported separately

| Model | Load (s) | Transcribe (s) | RTF | Speed-up vs CPU | Peak RSS (GB) ² | Output vs CPU |
|---|---|---|---|---|---|---|
| Small | 1.14 | 15.21 | 0.307 | 1.55× | 1.9 | identical |
| Medium | 2.93 | 23.88 | 0.481 | 2.93× | 4.9 | identical |
| Large-v3 | 6.68 | 35.38 | 0.713 | 2.84× | 6.1 | identical |
| **Turbo** | 2.83 | **14.27** | **0.288** | 1.59× | 5.2 | identical |

* For every model, the **text, segments and word timestamps on MPS were identical to CPU**, so the
  accuracy results above apply to both devices.
* **Compatibility issue found:** with `word_timestamps=True`, openai-whisper 20250625 **crashes on MPS**
  (`TypeError: Cannot convert a MPS Tensor to float64`). The DTW alignment step calls `.double()`
  before moving the tensor to CPU. `benchmark_models.py` fixes this in its own process only:
  it moves the tensor to CPU *before* the float64 conversion. The DTW already runs on CPU, so the result is
  numerically the same. The installed package is not modified. Each MPS run record lists this patch
  under `runtime_workarounds`. Any production code that uses MPS with word timestamps will need the same fix.
* ² Peak RSS on MPS may not include all GPU allocations in unified memory. Treat it as approximate.

---

## 7. Medical transcription accuracy

### 7.1 Automatic check (strict)

`data/sample_audio/visit_001/critical_terms.json` defines 16 clinical phrases taken from the reference,
with accepted variants (other spellings and digit forms) written **from clinical knowledge, not from
model outputs**. Negations have *meaning-flip* patterns: "عندي حرارة" without "ما" is flagged as
`meaning_changed`. Matching is whole-word on normalized text. Per-model results:
`results/visit_001/medical_terms.csv`.

Changes to the term file are listed in its `changelog`. Three reference forms were corrected to the
exact wording in the ground truth (بوجع / بضيق / لموافقة, with the attached prefix). A new self-check
in `evaluate.py` now warns whenever a term does not appear in the reference. **No variants were added
after seeing model outputs.** So the automatic check is strict: for example "ميلي جرام" (a correct spelling of milligram) was not in the list.

| Automatic result (16 terms) | Small | Medium | Large-v3 | Turbo |
|---|---|---|---|---|
| exact or accepted variant | 6 | 11 | 13 | 13 |
| meaning_changed (negation lost) | 0 | 0 | 0 | 0 |

### 7.2 Manual clinical review

The automatic check cannot tell a spelling slip from a change in meaning, so every error was reviewed by hand.
✅ = correct · ≈ = spelling differs, meaning preserved · ⚠ = meaning lost or changed.
*These are analyst judgements and should be confirmed by a clinician on the team.*

| Category | Reference | Small | Medium | Large-v3 | Turbo |
|---|---|---|---|---|---|
| Negation | ما عندي حرارة | ✅ | ✅ | ✅ | ✅ |
| Negation | ما عندي حساسية | ✅ ³ | ✅ | ✅ | ✅ |
| Symptom (duration) | تلات أيام | ≈ لتلت أيام | ✅ 3 أيام | ✅ ثلاث أيام | ✅ ثلاث أيام |
| Symptom | بسعل | ✅ | ✅ | ✅ | ✅ |
| Symptom | بوجع بصدري | ≈ بواجع بصدري | ✅ | ✅ | ✅ |
| Symptom (doctor asks) | بضيق بالنفس | ⚠ بديف بالنفس | ⚠ بضيف بالنفس | ⚠ بضيف بالنفس | ✅ |
| Symptom (patient reports) | نفسي بضيق | ⚠ نفس بديجي | ⚠ نفسي بديجي | ✅ | ≈ نفسي بضيقي |
| Medication | أملوديبين | ≈ أملوديبيين ⁴ | ✅ | ✅ | ✅ |
| Dosage | خمسة مليغرام | ≈ خمسة ملي جرام | ≈ 5 ملي جرام | ≈ خمسة ميلي جرام | ≈ خمسة ميلي جرام |
| Frequency | كل يوم الصبح | ≈ الصباح | ✅ | ✅ | ✅ |
| Indication | عشان الضغط | ≈ الدغط | ⚠ اتضغط ⁵ | ✅ | ✅ |
| Medical term | التهاب الرئة | ≈ الرئى | ≈ الريئة | ✅ | ✅ |
| Referral | تصوير للصدر | ✅ | ✅ | ✅ | ✅ |
| Referral form | طوفس سبعتاش | ⚠ طوف السبعة طاش | ≈ طوف 17 | ≈ توفيس 17 | ≈ طوفي السبعتاش |
| Healthcare system | صندوق المرضى | ≈ صندوط | ✅ | ✅ | ✅ |
| Healthcare system | لموافقة مسبقة | ≈ مسبقا | ✅ | ✅ | ✅ |
| **Preserved (✅ + ≈)** | | **13/16** | **13/16** | **15/16** | **16/16** |
| **Meaning lost (⚠)** | | 3 | 3 | 1 | **0** |

³ Small turned "لا دكتور" into "لدكتور", so the explicit "No" was lost. The negation itself is still carried by "ما عندي حساسية".
⁴ Easy for a reader to recognize, but it would fail an exact lookup in a drug database.
⁵ "عشان اتضغط" can be read as "because I got stressed", so the indication (blood pressure) becomes ambiguous.

**Other clinically relevant errors outside the term list:**
* "بتوخدي أي أدوية" (do you take medications): Small → *بتفضي* ⚠ (the question loses its meaning);
  Turbo → *بتخضي* ≈ (the context "أي أدوية بشكل دايم" keeps it clear); Medium/Large-v3 → *بتخدي* ≈.
* "بدي أحولك" (I will refer you): Medium → *أحاولك* ⚠ ("I'll try you"; the referral verb is lost).
* "تفضلي اقعدي احكيلي شو مالك": Small → *تفضل الأعودي إحكي لي شمالك* (greeting garbled, not clinical).

**Hallucinations:** **none in any model.** Every insertion is a split word (صار | لي، ملي/ميلي | جرام، طوف | …).
No model added content that is not in the audio, repeated phrases, or added end-of-file text such as
subscription prompts.

**Negation:** all four models kept both negations ("ما عندي حرارة", "ما عندي حساسية"). No meaning was inverted.

**What Turbo's 17 normalized word errors consist of** (manual breakdown):
8 spelling conventions (دوا→دواء ×3; صارلي→صار لي plus تلات→ثلاث = 3; مليغرام→ميلي جرام = 2),
4 missing feminine suffixes (possible TTS/reference mismatch, §4.1),
5 real recognition errors (اقعدي→أعدي، بضيق→بضيقي، بتوخدي→بتخضي، طوفس سبعتاش→طوفي السبعتاش = 2).
So **most of the remaining WER is spelling convention, not misrecognition.** Large-v3's 18 errors break down in a similar way.

---

## 8. Technical limitations

1. **One synthetic recording, 107 words.** One word ≈ 0.93 WER points. Turbo vs Large-v3
   (15.89% vs 16.82%) is a **1-word difference** and is not statistically meaningful.
2. **TTS audio ≠ real clinical audio.** Clean audio, no overlapping speech, no background noise, no
   telephone or room acoustics, consistent voices. Real recordings will very likely give higher WER.
3. **Reference not verified against the audio** (§4.1). Some "errors" may be TTS pronunciation differences.
4. **WER penalizes valid spelling variants** (دوا/دواء، 3/ثلاث، ملي جرام/مليغرام). Dialectal Arabic
   has no standard spelling, so these were not normalized, to stay within the agreed rules.
5. **Strict automatic term matching.** Variants were fixed in advance, so correct spellings not on
   the list appear as "missing". The manual review (§7.2) corrects for this but is subjective.
6. **Timing.** Two repeats per model on a desktop that was also running other applications. CPU
   used 4 PyTorch threads. Treat differences under ~10% (e.g. Turbo vs Small speed) as a tie.
   Download times depend on the network. Small's download time is unavailable.
7. **MPS requires a runtime patch** for word timestamps in openai-whisper 20250625 (§6.3).
8. **Only openai-whisper was tested** (no faster-whisper / whisper.cpp / MLX), with default
   temperature fallback and no initial prompt or vocabulary hints.

---

## 9. Recommended model (provisional)

**Whisper Turbo (`turbo` = `large-v3-turbo`), FP32, beam 5, `language="ar"`, word timestamps on.**

Reasons, all measured on this recording:
* **Most accurate:** lowest WER and CER, both raw and normalized.
* **Best on medical content:** the only model that kept all 16 critical items (0 meaning errors),
  including the shortness-of-breath question that all other models got wrong.
* **Fast:** as fast as Small (RTF 0.46 on CPU, 0.29 on MPS), 3× faster than Medium and 4.4× faster
  than Large-v3 on CPU. Large-v3 is **slower than real time** on CPU (RTF 2.02).
* **Fits the hardware:** 1.6 GB checkpoint, about 6.4 GB peak RAM on CPU.

On this one recording Large-v3 is about equal to Turbo in accuracy, but it costs about 4× the time.
Small and Medium are not recommended: each lost the meaning of 3 clinical items.
**Use MPS** for interactive use (about 1.6× faster than CPU, identical output), with the DTW patch from §6.3.

Reconsider this recommendation once a larger and more realistic test set is available (§10).

---

## 10. Suggested next steps

1. **Listen and verify the reference** (§4.1), especially the feminine-suffix words, then re-run
   `evaluate.py`. It reproduces all results from the saved outputs in seconds.
2. **Build a larger, more varied test set:** more synthetic visits (different voices, speeds,
   male/female patients, more drugs and doses), and recordings of team members reading scripts,
   with noise and overlapping speech. Aim for at least about 30 minutes before any final decision.
3. **Have a clinician review** the ⚠/≈ classifications in §7.2.
4. **Report an orthography-tolerant WER as an extra column** (dialect spelling equivalence such as دوا/دواء, and
   number words vs digits), alongside the strict WER rather than replacing it.
5. **Test faster runtimes** for Turbo (faster-whisper/CTranslate2, MLX on Apple Silicon) and FP16 on
   MPS, and check whether accuracy stays the same.
6. **Try decoding-time vocabulary hints** (`initial_prompt` with drug names, "طوفس 17",
   "صندوق المرضى"). This does not change the model and is not fine-tuning.
7. **Add the MPS DTW fix to `transcribe.py`** when the production transcription code is written.
8. Pass word-level confidence (`probability`) to the review interface so that low-confidence words,
   such as drug names, are highlighted for the clinician.

---

## 11. Files and how to reproduce

| Path | Purpose |
|---|---|
| `transcription/text_normalization.py` | Arabic normalization rules (configurable) |
| `transcription/evaluate.py` | Reusable evaluator: any visit folder, any prediction files → JSON + CSV |
| `transcription/benchmark_models.py` | Runs one Whisper model with timing; never overwrites |
| `tests/test_evaluation.py` | 11 unit tests (normalization, metrics, term checks) |
| `data/sample_audio/visit_001/critical_terms.json` | Clinical phrase checklist for visit_001 |
| `data/sample_audio/visit_001/whisper_{small,medium,large_v3,turbo}.json` | Original CPU outputs (Small = the pre-existing file, unchanged) |
| `data/sample_audio/visit_001/whisper_*_mps.json` | MPS outputs |
| `data/sample_audio/visit_001/whisper_small_rerun_cpu.json`, `whisper_small_greedy_cpu.json` | Reproducibility check / greedy side experiment |
| `transcription/results/visit_001/baseline_whisper_small.json` | Frozen original baseline |
| `transcription/results/visit_001/runs/*.run.json` | Timing and environment for each run |
| `transcription/results/visit_001/evaluation_results.json` | Full results: metrics, alignment errors, term checks, reference-check candidates |
| `transcription/results/visit_001/evaluation_summary.csv` | One row per prediction file |
| `transcription/results/visit_001/medical_terms.csv` | One row per (prediction file, term) |

```bash
# evaluate everything in visit_001 (seconds, no model needed)
.venv/bin/python transcription/evaluate.py
# benchmark a model (refuses to overwrite existing outputs)
.venv/bin/python transcription/benchmark_models.py --model turbo [--device mps]
# another recording
.venv/bin/python transcription/evaluate.py --visit-dir data/sample_audio/visit_002
# tests
.venv/bin/python -m unittest tests.test_evaluation -v
```
