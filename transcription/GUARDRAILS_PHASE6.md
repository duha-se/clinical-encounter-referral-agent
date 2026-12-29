# Medical guardrails — Phase 6 changes (guardrails 0.4.0, lexicon 0.3.0)

**Date:** 2026-12-17 · **Owner:** Person 1 · **Trigger:** problems found in the visit_003 evaluation
([EVALUATION_REPORT_visit_003.md](EVALUATION_REPORT_visit_003.md), unchanged).
The output format, warning types, schema and interfaces are unchanged. Only new keys were added inside `details`.

## 1. Changes

| # | Problem | Root cause | Change |
|---|---|---|---|
| 1 | "ما عندي سكري بس عندي ضغط من 3 سنين" → "Blood pressure reading, systolic 3"; the diabetes denial and the hypertension disappeared | Any number ≤ 5 tokens after a vital keyword was a measurement; every token in that window was then dropped from term detection | `number_role()`: a number followed by a time unit is a **duration**; after "كل/every" it is an **interval** (frequency); after "الساعة" it is a **clock time**. The keyword must be in the number's own clause (no "بس"/clause end between). Only the keyword itself is suppressed ("ضغطي 140") |
| 2 | "كل 6 ساعات" next to a drug was reported as a dose without unit; "أملوديبين من 5 سنين" as a dose | same | intervals become `critical_value` / `frequency: interval`; durations produce no value warning |
| 3 | "قبل ما يبلش الوجع" (before the pain started) → pain negated | "ما" was always a negation cue | `cue_role()`: after قبل، كل، زي، متل، حسب، طول، أول، يوم، قد… "ما" is a conjunction; after "بعد" it is ambiguous (after / not yet) → `uncertain` |
| 4 | "ما عندي حرارة وأنا صعوبة بالتبول" (ASR for "ولا صعوبة") → reported as affirmed | the misrecognition removes the negation | a finding directly after a negation look-alike (`negation_soundalikes`: وانا، والا، ولى، وله · he לו · en know), in a statement that already has a negation, gets polarity `uncertain` (requires confirmation) with an explanatory `scope_note`. The text is never changed |
| 5 | تنميل، خدر، صعوبة بالتبول، ضعف not detected | missing from the lexicon | 4 symptom entries with Palestinian forms and he/en equivalents |
| 6 | the evaluator scored "ولا صعوبة" → "وأنا صعوبة" as `missing`, not as a meaning change | only pre-listed `meaning_flip_patterns` were recognised; "ولا" was missing from its negation words | `evaluate.negation_lost()`: for a `negation` term that was not found, the reference phrase is aligned with the output (difflib). If the finding words are at the aligned place without a negation, the status is `meaning_changed`. Only `missing` can change. Words elsewhere (the doctor's question) are not used. "ولا" was added to the negation words |

New tool: `transcription/evaluate_guardrails.py` runs the guardrails on the stored Whisper outputs and on the
reference text of all visits (no Whisper run), checks `results/guardrails/expected_findings.json`, and compares two
runs. Results: `results/guardrails/{before_phase6_v0.3.0, after_phase6_v0.4.0, comparison_phase6}.json`;
re-scored ASR evaluations in `results/phase6_reevaluation/` (historical results untouched).

## 2. Before / after

* visit_001, visit_002: **every warning identical** (ASR and reference). Expectations 5/5 and 13/13 before and after.
* visit_003 reference: expectations **8/15 → 15/15**. ASR output: false "systolic 3" and false "pain negated" removed;
  diabetes (negated), hypertension (affirmed), tingling (negated) and the uncertain urinary finding added.
* Evaluator: WER/CER identical everywhere; visit_001/002 term scores identical; visit_003 `neg_urinary_difficulty`
  `missing` → `meaning_changed` for Turbo, Large-v3 and Medium.

## 3. Known limits

* "خدر" misrecognized as "خضر" is still not caught: words under 5 letters are never fuzzy-matched (by design, to
  avoid false suggestions).
* "بعد ما …" makes every finding in that clause `uncertain`, even when it clearly means "after": more review, never less.
* The look-alike rule needs the look-alike word directly before the finding and an earlier negation; other ASR
  distortions of a negation are not detected.
* A duration is not reported at all; a low-confidence duration digit is now `info` instead of required.
* Time units cover common forms; unusual ones ("عشر تيام", dual forms are not numbers) behave as before.

## 4. Doctor's questions vs patient findings (investigated, NOT changed: needs Person 2)

**Today.** A finding in a question (question mark, question word, or second-person marker such as عندك، بتحس)
gets `statement_type: question | possible_question`, severity `info` and no confirmation. In visit_003 every doctor
turn with a finding is marked this way (6/6 on the reference). The exception is a question without a marker whose verb
is also first person ("حملت إشي تقيل…"). The export to the documentation agent keeps `statement_type` under
`confirmed_findings[].inferred` (`clinically_verified: false`). But `polarity` still says `affirmed` inside a question,
which a consumer could read as "the patient has it".

**Options:**
1. *(no contract change)* Person 2 treats every `statement_type` other than `statement` as "asked, not a finding".
   Recommended first step.
2. Report `polarity: "not_assessed"` for findings in questions. This changes the meaning of an existing field for
   consumers, so it needs Person 2's agreement.
3. Speaker per segment: the clinician marks doctor/patient in the review screen (or diarization later). This needs a
   new `speaker` field in the transcript and in the documentation input, i.e. a contract change with Person 2 and
   Person 4. Heuristics such as alternating turns are not reliable.
4. Question–answer linking: today a negative answer ("لا") after a question raises a warning. Positive answers
   ("آه") are not linked to the asked findings. This could be added inside the guardrails once options 1–3 are agreed.
