# English dataset (PriMock57): selection and the 10-minute limit

The project accepts recordings of **at most 10 minutes (600 s)**. Longer recordings are refused, never cut
(`transcription/recorder.py`, `AudioLimits.max_duration_s = 600.0`).

## Evaluated English set (Phase 7b)

| Visit | PriMock57 | Duration | Topic (confirmed by the clinician's note) | Critical terms |
|---|---|---|---|---|
| visit_004 | day5_consultation08 | 563.34 s (9.39 min) | respiratory | 22 |
| visit_007 | day2_consultation02 | 541.56 s (9.03 min) | musculoskeletal | 22 |
| visit_009 | day2_consultation09 | 432.24 s (7.20 min) | chronic conditions and medication history | 19 |
| visit_010 | day4_consultation05 | 582.12 s (9.70 min) | gastrointestinal | 19 |
| visit_011 | day5_consultation02 | 445.62 s (7.43 min) | medication allergies and dosages | 20 |

All five are complete consultations (no excerpts), decoded cleanly, with no clipped samples, and the mixed audio
is as long as the original TextGrids (`xmax`).

## Excluded (kept unchanged, historical)

| Visit | PriMock57 | Duration | Reason |
|---|---|---|---|
| visit_005 | day1_consultation06 | 662.52 s | longer than 600 s |
| visit_006 | day5_consultation06 | 614.64 s | longer than 600 s |
| visit_008 | day2_consultation05 | 636.30 s | longer than 600 s |

Their folders, annotations and the first Turbo CPU outputs (`transcription/results/english/visit_005|006/...`,
`data/sample_audio/visit_005|006/whisper_turbo.json`) are left as they were. They are not used in the
English evaluation of Phase 7b and were not cut to fit (no silent truncation).

## How the replacements were chosen

Chosen **before** any Whisper output existed for them, from the PriMock57 notes and transcripts only:

1. duration ≤ 600 s (complete consultation);
2. topic confirmed by the clinician's note (consultations whose note did not match the intended topic were
   skipped, e.g. day4_consultation09, day1_consultation05);
3. a body system / topic not already covered by the kept visits (day2_consultation04 was skipped: respiratory,
   like visit_004);
4. reference content useful for clinical safety checks: doses, allergies, medications, tests, referrals, and
   explicit negations; ties broken by the number of medications (day2_consultation09 over day5_consultation09);
5. different durations, with at least one close to 10 minutes (visit_010, 582 s).

Annotations (`critical_terms.json`) and guardrail expectations
(`transcription/results/english/expected_findings_english.json`) were written and frozen before ASR was run on
these visits.

## Short excerpts for the latency sweep

`excerpts/visit_010_060s|180s|300s|480s/` are prefixes of visit_010 cut at a pause between utterances
(`transcription/make_excerpts.py`), with the reference limited to the utterances that end before the cut. They are
used for latency measurements at ~1, 3, 5 and 8 minutes. They are not recordings submitted to the pipeline as
"truncated" visits.
