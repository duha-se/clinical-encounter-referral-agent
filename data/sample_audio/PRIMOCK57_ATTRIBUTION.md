# PriMock57 material in this folder (visit_004 – visit_011)

**Source:** PriMock57: A Dataset Of Primary Care Mock Consultations — https://github.com/babylonhealth/primock57
(commit `cd2ac707ad03cb4d2531f4ec6b90c659bf4357c5`), paper https://aclanthology.org/2022.acl-short.65/

**Creators:** Alex Papadopoulos Korfiatis, Francesco Moramarco, Radmila Sarac, Aleksandar Savkov (Babylon Health).

**Licence:** Creative Commons Attribution 4.0 International (CC BY 4.0) — https://creativecommons.org/licenses/by/4.0/
(full text: `PRIMOCK57_LICENSE_CC-BY-4.0.md`). The licensor does not endorse this project.

**Content:** mock consultations held by Babylon clinicians with Babylon employees acting as patients from case cards.
No real patients. Human voices.

| Visit | PriMock57 consultation | Topic |
|---|---|---|
| visit_004 | day5_consultation08 | respiratory |
| visit_005 | day1_consultation06 | chronic conditions and medication history |
| visit_006 | day5_consultation06 | gastrointestinal |
| visit_007 | day2_consultation02 | musculoskeletal |
| visit_008 | day2_consultation05 | medication allergies, dosages and negated symptoms |
| visit_009 | day2_consultation09 | chronic conditions and medication history |
| visit_010 | day4_consultation05 | gastrointestinal |
| visit_011 | day5_consultation02 | medication allergies and dosages |

visit_005 (662.52 s), visit_006 (614.64 s) and visit_008 (636.30 s) are longer than the project's 10-minute
recording limit. They are kept unchanged as historical material (their first CPU benchmark outputs included) but
are not part of the evaluated English set; visit_009 – visit_011 replace them (Phase 7b). See
`ENGLISH_DATASET_SELECTION.md`.

**Changes made** (CC BY 4.0 §3(a)(1)(B)):
1. The doctor and patient channels were mixed into one mono track on their common timeline, equivalent to the
   dataset's `scripts/mix_audio.sh` (`sox -m`). The output is `full_visit.wav`. Nothing was trimmed, denoised or enhanced.
2. `ground_truth.txt` and `reference_utterances.json` are derived from the original TextGrids, which are kept
   unchanged in `source_transcripts/`. `<UNSURE>` tags were removed (words kept); `<UNIN/>` and `<INAUDIBLE_SPEECH/>`
   were removed. Utterances are in time order without speaker labels.
3. `critical_terms.json` and `metadata.json` are this project's own annotations.

**Redistribution:** CC BY 4.0 allows sharing, including modified material, with this attribution, the licence link
and the list of changes. Publishing these files in the team repository is a team decision. Nothing has been committed.

Citation: Papadopoulos Korfiatis A., Moramarco F., Sarac R., Savkov A. *PriMock57: A Dataset Of Primary Care Mock
Consultations.* ACL 2022 (short papers).
