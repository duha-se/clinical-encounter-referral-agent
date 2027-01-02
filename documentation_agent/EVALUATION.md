# Documentation agent (Person 2): evaluation

Synthetic bootcamp prototype. Every input below is invented. Nothing here is clinical validation.

## 1. Independently verified results

Verified in separate offline runs, with a temporary audit database. No tracked files changed, including the
repository's audit database. "v1.1" is team `main` at `cfc55bdd6b1f73d717691922326ac18ea92bd9c1` with the P2
files overlaid; "v1.0" is this feature branch.

| Scope | Result |
|---|---|
| P2 tests on v1.1 (`tests/test_documentation*.py`, `tests/test_note_screen.py`) | **517 passed**, 1 skipped (v1.0-only check), 6 subtests passed |
| Full repository suite on v1.1 | **716 passed**, 1 skipped, 436 subtests passed, **1 failed**: the known shared demo-wiring assumption in `tests/test_layout.py` (`WiringTests.test_env_flag_controls_demo`, owned by Person 4; see README §5) |
| Team `main` alone (no P2) | 200 passed, 430 subtests passed |
| P2 tests on v1.0 | **506 passed**, 12 skipped (v1.1-only edit tests), 6 subtests passed |
| Audited edit through `app.py`, v1.1 | Passed in Arabic, English and Hebrew UI: the `statement_edited` event holds the doctor label, exact source ids and a SHA-256 digest, never the text |
| Shared scripted `DemoRun` on v1.1 | Reaches and completes the redraft after the left-knee correction (*Patient reports left knee pain for two weeks*, citing segment 1); then stops at `review_suggestion` (`unknown_statement`), because the script expects a canned suggestion that P2 does not generate (§5) |
| Real `app.py` conflict runs | **6 of 6 held** the draft before approval (3 synthetic conflict cases × 2 note languages, `en` and `he`) |

**Not measured:**
- Clinical accuracy, safety or usefulness with clinicians, and any real or realistic patient speech.
- Recall on phrasings outside the fixed patterns. Paraphrases are omitted or held by design, and no rate is claimed.
- Speech recognition errors, because transcripts are hand-written, not produced from audio.
- Dialect coverage beyond the listed Arabic patterns, and Hebrew with niqqud.
- Performance, latency, accessibility and load.
- A full mutation test was not run.
- An end-to-end flow from audio. Person 1's module is not merged; app tests seed a `transcribed` encounter.
- Any generated suggestion or live model drafting: neither exists in P2.

## 2. Synthetic examples

### Drafted (positive)

| Transcript (speaker, language) | Draft statement (en / he) | Cites |
|---|---|---|
| patient, ar: `عندي وجع بالركبة من أسبوعين` | Patient reports knee pain for two weeks / דיווח המטופל: כאב בברך מזה שבועיים | that segment |
| patient, ar: `عندي وجع بالركبة اليسرى من أسبوعين` | Patient reports left knee pain for two weeks / דיווח המטופל: כאב בברך השמאלית מזה שבועיים | that segment |
| patient, ar: `عندي ألم بركبتي اليمنى` | Patient reports right knee pain / דיווח המטופל: כאב בברך הימנית | that segment |
| patient, ar: `لا، ما عندي أي حساسية معروفة.` | Patient reports no known allergies / אין אלרגיות ידועות | that segment |
| doctor, ar: `بطلب تصوير رنين مغناطيسي للركبة.` | Clinician requests an MRI of the knee / הרופא מבקש בדיקת MRI של הברך | that segment |
| patient ar `ما عندي حساسية.` + doctor en `Do you have a penicillin allergy` | Patient reports no allergies (a question is not an assertion) | the patient segment |
| doctor ar knee MRI order + patient ar `شطبنا الرنين.` | MRI request kept (a patient remark is not a withdrawal) | the doctor segment |

### Held: no note is returned (negative)

| Transcript | Result |
|---|---|
| patient ar `ما عندي حساسية.` + doctor en `You have a penicillin allergy.` | `ConflictingSafetyFacts` |
| patient ar `ما عندي حساسية.` + doctor he `יש לך אלרגיה לפניצילין.` | `ConflictingSafetyFacts` |
| doctor en `You are allergic to penicillin.` with no denial | `UnverifiedCriticalFact` |
| doctor ar `بطلب صورة MRI للركبة.` + unknown or unlabeled speaker `شطبنا الرنين.` | `UnresolvedOrder` |
| doctor ar knee MRI order + doctor `ألغيت طلب الـMRI.` | `UnresolvedOrder` |
| unknown speaker ar `ما عندي حساسية` | `UnverifiedCriticalFact` |
| patient ar `عندي وجع بالركبتين` or `عندي وجع بالركبة اليمنى واليسرى` (bilateral or two sides) | `UnverifiedSymptom` |
| patient ar `ما عندي وجع بالركبة اليسرى` / `مش متأكد إذا عندي وجع بالركبة اليمنى` | `UnverifiedSymptom` |
| unknown speaker ar `عندي وجع بالركبة اليسرى من أسبوعين` | `UnverifiedSymptom` |
| patient ar `عندي وجع بالركبة اليسرى` + patient ar `عندي وجع بالركبة اليمنى` | `UnverifiedSymptom` (sides conflict) |

Holds run on the whole transcript before any candidate proposer. Error messages are fixed and never
contain transcript text.

## 3. Three-step narrated demo

**Starting point: a preseeded transcript.** Person 1's review screen is not wired yet, so the app cannot
produce a transcript from audio. The demo starts from a synthetic encounter in state `transcribed`, built from
`tests/fixtures.valid_transcript()`, and seeded the same way `NoteScreenAppSmokeTest` seeds it. Launch with
`RAFIQ_DEMO=1`, `RAFIQ_NOTE_LANGUAGE=en` (or `he`), and `RAFIQ_AUDIT_DB` pointing at a scratch file outside the repository.

| id | Speaker | Text |
|---|---|---|
| 0 | doctor | صباح الخير، شو الشكوى اليوم؟ |
| 1 | patient (corrected, confidence 0.62) | عندي وجع بالركبة من أسبوعين |
| 2 | doctor | بنحتاج صورة MRI وتحويلة لأخصائي عظام |

1. **Create the draft.** "The transcript is already reviewed. I click *Create draft*. The agent is local and
   rule-based. It makes no network call and calls no model."
   Result: one statement, *Patient reports knee pain for two weeks*, citing segment 1. "Segment 2 is a
   discussion, not an explicit order, so it is left out rather than guessed."
2. **Review the sources.** "Each statement sits beside its cited segment: id, speaker, the corrected flag and
   the verbatim Arabic text. The screen labels work in Arabic, English and Hebrew. With
   `RAFIQ_NOTE_LANGUAGE=he` the same draft reads *דיווח המטופל: כאב בברך מזה שבועיים*."
3. **Decide.** "The agent never approves. I click *Approve*, which records the decision under my doctor ID. No
   referral is created." Alternative: *Reject*, which keeps the draft read-only and offers *Create a new draft*.
   "If the doctor had said *You have a penicillin allergy* after the patient denied one, there would be no
   draft to approve. The agent holds instead."

## 4. Rubric readiness checklist

- [x] Cited drafts in English and Hebrew; every statement cites exactly one source segment.
- [x] Review, approve and reject on the screen, with ar/en/he labels, verified through Streamlit `AppTest` and the real `app.py`.
- [x] Safety holds for conflicting allergy facts and unresolved orders, verified before approval in the real app.
- [x] **Direct statement editing (contract v1.1):** one statement at a time through `edit_statement`, audited,
  labelled clinician-authored, sources kept. On v1.0 the screen stays read-only for edits.
- [ ] **Full flow from audio:** depends on Person 1's transcription and review screen.
- [ ] **Live Claude API drafting:** not implemented under the current constraints (offline, no external API, no paid usage). Only an offline, synthetic proposer seam exists.
- [ ] **Autogenerated diagnosis hints:** not implemented under the current constraints. P2 never returns suggestions.

## 5. Shared demo and wiring limitations (not P2 defects)

Documented here for Persons 1 and 4; no one was contacted. Nothing shared was changed to work around them.

- **Scripted `DemoRun` (team `main`).** With the real P2 agent, the script gets through the corrected-source
  step and the redraft: the synthetic correction `عندي وجع بالركبة اليسرى من أسبوعين` now drafts *Patient
  reports left knee pain for two weeks* citing segment 1. It then stops at `review_suggestion`
  (`unknown_statement`), because the script expects a canned suggestion, which P2 never generates. P2's own seeded `app.py` review and edit path works independently.
  Explicit left/right laterality was added as an authorized P2 change with its own tests. No suggestion is
  generated to satisfy the script, and the shared script was not changed.
- **`tests/test_layout.py::WiringTests::test_env_flag_controls_demo`** expects the demo note drafter under
  `RAFIQ_DEMO=1`, but `core/wiring.py` uses a real module whenever it exists.
- **`RAFIQ_DEMO=1` is still needed** for the missing Person 1 and Person 3 modules; the tests assert that the
  note drafter is the real P2 function.
- **Dependency scope.** `requirements.txt` allows Streamlit from 1.40; tests ran on the installed 1.68 only. The
  edit form avoids `form_submit_button(key=...)`, which 1.40 lacks; no run on 1.40 itself was made.

## Addendum: patient-reported medication allergies (`fix/p2-positive-allergy`)

Base: `origin/main` `6a57262`. Synthetic inputs only; offline; temporary audit database. The sections above
describe earlier checkouts, and their statement that positive allergies are never drafted no longer holds.

**Before the fix:** an explicit patient report in Arabic, English or Hebrew raised `UnverifiedCriticalFact`.
On the unchanged source, 102 of the 218 cases first written in `test_documentation_positive_allergy.py` failed.

**After the fix:** see README §2 for the supported phrasings and holds.

**Verified:** draft, approval gate, doctor approval and referral handoff through the real orchestrator with the
**synthetic referral callback** (`tests.fixtures.mock_referral_service`), and the low-confidence approval block.

**Not verified:** the real referral service, the backend API and the real `app.py` screens with their real
dependencies. The local environment lacks `torch`, `rapidfuzz`, `jiwer`, `fastapi` and `httpx`, and nothing was
installed. In one separate exploratory run with throwaway stand-in modules for the audio packages, the app
integration and note screen tests passed (24 passed); that is not a real-dependency result. The React
interface was not exercised.

**Not measured:** clinical accuracy or safety, real speech, recognition errors, recall on other phrasings.

### Tracked synthetic scripts (text only, each turn one segment)

`ar_long_01` (97 turns) was refused before and now drafts one history statement with the sulfa allergy and the
patient's reaction sentence. The other six are still refused with `UnverifiedCriticalFact`: `ar_long_02` and Hebrew
`scenario_01`, `02` and `05` contain allergy denials or family and non-drug remarks outside the supported patterns;
`scenario_03` adds an unnamed reaction (`קיבלתי פעם פריחה`) to the report; `scenario_04` contains a generic
antibiotic reaction, Hebrew denials, family history and clinician-recorded penicillin. Speakers labelled `parent`
were run as `unknown`. These are script texts, not audio or speech-recognition output.

### Composed knee pain and allergy, and the `سلفه` spelling

Found while testing: commit `6634cdd` accepted `السلفة` as a drug, because `سلفه` had been copied into the
vocabulary from the script's scoring variants. It is removed and now holds the draft. A check of the other names
found no further ordinary-word entry that was evident, and no name shared between two substances; that is not a
look-alike/sound-alike review. Inputs are synthetic text only.
