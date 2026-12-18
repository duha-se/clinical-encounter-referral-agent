# Hebrew medical transcription evaluation: preparation and plan

Status (2026-12-17): **preparation only.** No Hebrew audio exists, no Whisper model has been run on Hebrew,
nothing in the guardrails or lexicon was changed. The English Phase 7b experiments were running at the time and were
not touched.

## 1. Dataset search

Searched for legally usable Hebrew doctor-patient conversations with reference transcripts.

| Candidate | What it is | Licence / access | Fit |
|---|---|---|---|
| [verbit/hebrew_medical_audio](https://huggingface.co/datasets/verbit/hebrew_medical_audio) | ~1,000 recordings of invented clinical **summaries** read by 41 speakers (monologues, not dialogues) | CC BY-NC 4.0; gated (the user must accept the terms and share contact details on Hugging Face) | Partial: medical vocabulary in Hebrew speech, but no doctor-patient turn-taking, no negated answers. Possible supplementary test, only if the project lead accepts the terms and the project is non-commercial. |
| [ivrit.ai](https://huggingface.co/datasets/ivrit-ai/audio-base) ([paper](https://arxiv.org/abs/2307.08720)) | ~3,300 h of Hebrew podcasts / online audio | custom licence based on CC BY 4.0 with added restrictions (AI training purpose, no voice cloning) | Not clinical. |
| [HebDB](https://arxiv.org/abs/2407.07566) | spontaneous speech (testimonies, podcasts) | CC BY 4.0 | Not clinical. |
| HUJI Corpus of Spoken Hebrew | conversations between friends and family | open audio | Not clinical. |
| [Hebrew dataset catalogue](https://github.com/danielrosehill/Hebrew-Datasets) | catalogue | – | No clinical dialogue corpus listed. |
| Commercial vendors (e.g. Shaip) | consented medical audio | paid | Excluded (no paid data). |

**Conclusion:** no suitable, legally usable Hebrew doctor-patient conversation corpus with reference transcripts was
found. Five synthetic scenarios were written instead (section 2).

## 2. Synthetic scenarios (text only)

`data/sample_audio/hebrew_synthetic/scenario_01 … scenario_05`, generated and validated by
`transcription/prepare_hebrew_scenarios.py` (refuses to overwrite). **Synthetic, not recordings, not real patients.**

| Scenario | Topic | Turns | Words | Estimated duration* | Critical terms |
|---|---|---|---|---|---|
| 01 | hypertension follow-up, amlodipine 5 → 10 mg | 76 | 624 | 4.8–6.6 min | 18 |
| 02 | child aged 3, otitis media, weight-based amoxicillin (parent speaks) | 69 | 594 | 4.6–6.3 min | 22 |
| 03 | type 2 diabetes, HbA1c 8.2, foot tingling, empagliflozin added, sulfa allergy | 67 | 561 | 4.3–5.9 min | 19 |
| 04 | allergic reaction to amoxicillin-clavulanate, penicillin allergy recorded | 66 | 535 | 4.1–5.6 min | 21 |
| 05 | new atrial fibrillation, apixaban, stop aspirin, bisoprolol | 79 | 687 | 5.3–7.2 min | 21 |

\* word count at 95–130 words per minute; the real duration is only known after recording (pauses between turns add
time). The topics avoid repeating the Arabic (low back pain) and English sets where possible.

Each critical term has: turn index, speaker, clinical status (affirmed / denied / past history / family history /
planned), variants (digit forms), polarity, and meaning-flip patterns. Built-in traps found to matter in the English
and Arabic work: denied symptoms in answers to questions, allergies of a **family member** (02: the father; 04: the
sister) that must not be attributed to the patient, a **stop** instruction (05: aspirin), laterality, near-miss numbers
(118 vs 108, 39.4 vs 38.4, 14 vs 40 kg), dose frequency (twice vs once a day).

**Before recording:** review of the scripts by a native Hebrew speaker and by a clinician (doses are illustrative test
content, not medical advice).

**Audio: needs the project lead's approval.** Options:
1. **Human readers (recommended):** two Hebrew speakers per scenario read the script, one turn per file, as for the
   Arabic visit_003 (proven workflow: per-turn WAVs, `files.txt`, concatenated `full_visit.wav`), with written consent.
   Afterwards the reference is corrected against what was actually said.
2. Synthetic speech (TTS): only with explicit approval; less natural (no hesitations, no overlapping speech), so the
   results would be optimistic.

## 3. Hebrew normalization for WER / CER (requirements; not implemented yet)

`text_normalization.py` has Arabic and English normalizers only; `evaluate.py --language` accepts `ar|en`. A Hebrew
normalizer must handle:

1. **Niqqud and cantillation** (U+0591–U+05C7): remove.
2. **Geresh / gershayim** (׳ ״ and ASCII ' "): remove inside words (מ״ג → מג, אק״ג → אקג), consistently with
   `guardrails.norm`. Keep word boundaries.
3. **Maqaf** (־) and hyphen: replace with a space.
4. **Punctuation:** remove (including Hebrew-specific ״ quotes used as quotation marks).
5. **Number words → digits**, the largest source of false errors (as in English): gender forms (שלוש/שלושה,
   שתיים/שניים, שתי/שני), construct forms (שלושת, שבעת), teens (ארבעה עשר / ארבע עשרה), tens with ו (תשעים ושש),
   hundreds (מאה, מאתיים, שמונה מאות), thousands (אלף, אלפיים), decimals with נקודה (שמונה נקודה שתיים → 8.2),
   halves (שתיים וחצי → 2.5), and prefixed numbers (למאה, מחמישה, בחמישה). Apply per clause, as for English, so lists
   such as "פעמיים, שלוש" are not merged.
6. **Units:** מג ↔ מיליגרם, מל ↔ מיליליטר, קג ↔ קילו / קילוגרם (after gershayim removal).
7. **Fillers:** remove אה, אמ, אממ, הממ (as the English normalizer removes "um", "uh").
8. **Prefix letters** (ו ה ב ל מ ש כ): keep attached in WER (standard orthography, as Whisper writes it); report CER as
   well, which is less sensitive to prefix differences. Critical-term matching should accept a single prefix letter.
9. **Spelling variants** (full vs defective spelling, e.g. אימא/אמא, תוכנית/תכנית) and **drug names in Latin script
   or brand names** (Jardiance / ג׳רדיאנס, Eliquis / אליקוויס): not in the generic normalizer; handled as variants in
   `critical_terms.json` and reported separately so WER is not inflated silently.
10. **Final letters** (ך ם ן ף ץ): keep (Whisper writes them correctly; folding would hide real errors).

Tests to add with the normalizer: each rule above, the comma-merge case, and "Arabic and English unchanged".

## 4. Evaluation plan (based on the English Phase 7b findings)

Findings carried over from English (see `transcription/results/english/latency/`, Phase 7b report):
- The latency bottleneck is the ASR decoding itself; model load, sentence segmentation and guardrails are seconds or
  milliseconds. Latency grows with the number of decoded tokens.
- **Hebrew needs about 3.0 Whisper tokens per word** (measured with the Whisper tokenizer on these scripts), against
  1.37 for the English references. At similar speaking rates, Hebrew is likely to need more decoder steps per second
  of audio than English, so English latency results **must not be assumed** to hold for Hebrew. They must be measured.
- MLX greedy was the fastest runtime but introduced a dose-frequency error in English ("three times a day" for "two
  times a day") and output rejected by the transcript validation. `hallucination_silence_threshold=2` did not fix the
  tail problem and made some runs slower. Empty, zero-length segments at the end of the audio make the project's
  validation reject the transcript, also with the baseline; this is language-independent and needs a decision before
  the Hebrew runs.
- Results on MPS are not deterministic run-to-run; MLX was deterministic.

Plan (no redundant benchmarks):
1. **Before any ASR run:** record (after approval), correct the references against the audio, freeze the critical
   terms and the guardrail expectations (`expected_findings_hebrew.json`), implement and test the Hebrew normalizer.
2. **Models / configurations (accuracy):** Turbo CPU FP32 beam 5 (the evaluated baseline), Turbo MPS FP32 beam 5 (the
   current pipeline default), Large-v3 MPS (accuracy reference; Whisper's Hebrew is weaker than its English), and the
   fastest configuration still acceptable after the English evaluation. One run each per recording.
   **Skip** Small and Medium (not candidates for the pipeline), the no-word-timestamp variants (the pipeline needs
   word timestamps; their overhead is already measured), and `hallucination_silence_threshold` (no benefit in English).
3. **Latency:** no separate duration sweep; measure on the five Hebrew recordings themselves (cold + warm), with
   3 fresh-process repetitions only for the fastest acceptable configuration on the longest recording. Same power
   conditions for all runs (logged), machine kept awake.
4. **Accuracy:** raw and normalized WER/CER (pooled: total errors / total words), critical terms, meaning-changing
   errors, negations, family-member attribution, numbers, hallucinations at the end of audio, timestamps, confidence.
5. **Guardrails:** reference mode and ASR mode separately, against the frozen expectations; guardrails and lexicon
   frozen during the baseline (as for English).
6. **Optional, needs approval:** a Hebrew fine-tuned Whisper model (e.g. from ivrit.ai) is a new model download and
   would change the ASR engine; only as a separate, approved experiment.
7. **Not part of this plan:** any guardrail or lexicon change before the baseline review.
