# Documentation agent (Person 2)

Drafts a short medical note from a corrected encounter transcript (mainly Arabic; see *Supported behaviour*), for a doctor to review.
This is a **synthetic bootcamp prototype**. It is not clinically validated, not ready for clinical
use, and must never receive real patient data.

The agent is deterministic and rule-based. It runs locally, makes no network calls and does not
call any language model. It is a **narrow prototype**: it drafts only a few fixed statement types and
is not complete. A doctor must review every draft against the full transcript.

It holds (refuses) the whole draft only for the specific conditions listed under *Refusals*. Content
outside the supported patterns that does not trigger one of those conditions is **silently omitted**.
A draft can therefore be partial: it contains the supported statements and leaves the rest of the
encounter out.

## 1. Interface

| | |
|---|---|
| Entry point | `documentation_agent.draft_note.draft_note(transcript: dict) -> dict` (the contract in `core/wiring.py`) |
| Input | A transcript that passes `schemas/transcript.schema.json`. The function never modifies it. |
| Output | A **new** note that passes `schemas/note.schema.json` and `core.validate_schemas.check_consistency`, with `status: "draft"` and no `approval` field. |
| Note language | `RAFIQ_NOTE_LANGUAGE` environment variable: `en` (default) or `he`. Any other value raises `ValueError`. |
| Note contract | `schema_version` is the `const` declared by the active `schemas/note.schema.json`, read by `documentation_agent/schema_version.py`. Only exactly `1.0` or `1.1` is accepted; anything else, or a missing schema, fails closed with `ValueError`. P2 adds no other v1.1 field: it never returns `edited`, `references`, `review_status` or suggestions. |
| Screen | `ui/note_screen.py` → `render(ctx: ScreenContext)`, loaded through the existing `note` route in `ui/layout.py`. |

### Output shape

Sections appear in this order, and only when they have content:

| Section | Statement | `kind` | `source_ids` |
|---|---|---|---|
| `chief_complaint` | Knee pain, optionally with an explicit side (left/right) and a duration | `patient_statement` | the patient segment |
| `history` | Allergy denial ("no allergies" / "no known allergies") | `patient_statement` | the patient segment |
| `plan` | Knee MRI or knee X-ray requested by the clinician | `doctor_statement` | the doctor segment |

Statement wording is a fixed table in `render.py` (for example `Patient reports knee pain for two weeks`,
`Patient reports left knee pain for two weeks`, `דיווח המטופל: כאב בברך השמאלית מזה שבועיים`).
Statement ids are numbered from 1 across the whole note. Each statement cites exactly one segment.

### Refusals

When one of these conditions is detected, `draft_note` raises the exception and returns no note at all.
Anything else that is unsupported is omitted, not refused. Messages are fixed and never contain transcript text. The orchestrator records only the exception type and reports `module_failed`.

| Exception | Raised when |
|---|---|
| `NoSupportedStatements` | No supported statement was found. |
| `UnverifiedCriticalFact` | An allergy mention in a non-doctor segment cannot be verified (unknown or missing speaker, or an unsupported phrasing or language), a clinician allergy assertion matching an Arabic, English or Hebrew pattern has no patient denial, or something else is said about a reported drug allergy (see *Holds after a report*). |
| `ConflictingSafetyFacts` | A patient allergy denial coexists with a supported allergy report, another positive or qualified patient allergy statement, or a clinician allergy assertion (Arabic, English or Hebrew). |
| `UnverifiedSymptom` | Knee pain is mentioned but cannot be attributed and verified (including negated, uncertain, bilateral or two-sided clauses), two different durations are given, or left and right are stated in different segments. |
| `UnresolvedOrder` | An imaging request cannot be verified, or the same exam is also withdrawn (in any order) by the doctor or by an unknown or unlabeled speaker. |
| `ValueError` | The transcript is invalid, the note language is unsupported, or the draft breaks the note contract. |

### Internal proposer seam (offline, private)

`draft_note(transcript)` calls the private `_draft(transcript, _propose)`. `_propose` is the shipped
deterministic candidate source (the local recognizers). There is no public hook, no environment flag and no
second pipeline; tests inject other proposers by calling `_draft` directly.

On that single path:
1. The transcript-level holds (allergy conflicts, clinician assertions, knee-pain verification and durations,
   order verification and same-modality withdrawals) run first, without consulting the proposer. A proposer
   that omits evidence cannot bypass a hold.
2. The proposer receives a deep copy of the transcript and must return claim objects of the exact types
   `AllergyDenial`, `AllergyReport`, `KneePain` or `ClinicianOrder`. Subclasses, dicts and strings are rejected.
3. Each candidate must match the claim re-derived from its cited segment: segment id (a plain `int`),
   speaker, language, span and every field. The re-derived claim is rendered, never the candidate itself,
   and wording comes only from the fixed table, so proposer free text never reaches the note.
4. Any mismatch or duplicate raises `UnverifiedProposal("candidate claim could not be verified")`. A proposer
   that raises or returns a non-iterable raises `UnverifiedProposal("candidate proposal failed")`, with the
   original exception neither chained nor exposed.

A proposer may propose fewer claims than the recognizers find, and those statements are then omitted, **except
reported allergies**: every supported patient report in the transcript must be among the verified claims, or the
draft is refused (`UnverifiedProposal`). The whole path works on a private copy of the transcript, so changing
the input during proposal has no effect.

## 2. Supported behaviour (implemented)

All recognition is on whole segments (Arabic unless stated), after normalization (diacritics and tatweel removed;
alef, ta marbuta and alef maqsura forms folded). The rules match whole clauses only, never a substring.

- **Allergy denial (patient, Arabic).** First-person, unqualified, for example
  `ما عندي حساسية`, `لا، ما عندي أي حساسية معروفة.` Questions, modifiers ("to X") and extra clauses are not denials.
- **Medication allergy report (patient; Arabic, English, Hebrew).** First person, affirmed, naming one to ten
  drugs from the closed list in `medications.py`, for example `عندي حساسية من البنسلين`,
  `آه، عندي حساسية من السلفا.`, `I am allergic to penicillin and aspirin.`, `I have a penicillin allergy`,
  `כן, יש לי אלרגיה לסולפה.`. It becomes a `patient_statement` in `history`, citing its segment:
  `Patient-reported medication allergy (not clinically verified): …` or
  `דיווח המטופל (לא אומת קלינית): אלרגיה לתרופה: …`. Drug names are copied exactly as spoken (never translated or
  corrected). No severity, reaction, diagnosis or advice is recorded. An unlisted drug, a food or other non-drug,
  or any extra word (doubt, negation, past tense, severity, relative, question, second clause) holds
  the draft. The one exception is the Arabic reaction sentence below.
- **No spelling correction.** `السلفة` is not read as `السلفا`: as a claim, alone or composed, it holds the whole
  draft, and after a sulfa report it still counts as a remark about that drug. Only listed names are accepted; a
  mishearing that happens to be another listed drug cannot be detected.
- **Reaction (patient, Arabic only).** `مرة أخدت [دوا فيه] X وطلع/صار معي طفح [بكل جسمي]`, where X is a reported
  drug, either right after the report in the same segment or as the patient's very next segment. The sentence is
  quoted unchanged (`…; reaction in the patient's own words: …`) and both segments are cited. Nothing about
  severity is derived.
- **Knee pain and allergy in one segment (patient, Arabic).** Exactly one knee-pain clause and one allergy clause,
  either order, each accepted on its own by the rules above, and the second one restating `عندي` (or `أنا عندي`,
  `لدي`) after `و`, `،` or `.`, for example `عندي وجع بالركبة اليسرى من أسبوعين وعندي حساسية من السلفا`. Two
  statements are drafted, both citing the segment; a proposer must return both. Anything more (a third clause, a
  reaction, a greeting), `وحساسية من …` without `عندي`, `بس`, an unlisted or misheard drug name, negation, doubt or
  a relative holds the draft. A reaction in the next segment is not attached to a composed segment, so it holds.
  No other combination of claims is composed.
- **Holds after a report.** Any other segment that mentions allergy or names a reported drug holds the draft,
  whoever said it. So does a patient or unknown speaker naming any listed drug together with a rash word, and
  doubt (`مش متأكد`, `maybe`, `אני לא בטוח`…) right after the report or during the doctor's follow-ups about
  allergies or drugs. A doctor segment passes only if every sentence is one of:
  a listed plain question (`عندك حساسية من أي دوا؟`, `وغير X؟`, `Do you have any allergies?`, `אלרגיות לתרופות?`),
  the acknowledgment `[تمام،] بسجلها|سجلتها بالملف: حساسية من X` for a drug the patient has already reported,
  a filler (`منيح`, `تمام`, `طيب`), or a question that mentions neither allergy nor a reported drug.
- **Acknowledgment without a report.** `بسجلها/سجلتها بالملف … حساسية` with no earlier matching patient report
  holds the draft (`UnverifiedCriticalFact`, or `ConflictingSafetyFacts` with a denial). It is never evidence.
- **A different drug.** A patient saying another drug was tolerated (`البنسلين أخدته قبل وما صار معي إشي`) is
  neither recorded nor read as a blanket denial.
- **Knee pain (patient, Arabic).** `عندي وجع/ألم بالركبة|بركبتي|في ركبتي`, optionally one side directly after
  the knee (left: `اليسرى`, `اليسار`, `الشمال`; right: `اليمنى`, `اليمين`), then optionally `من يومين|أسبوعين|شهر`.
  Example: `عندي وجع بالركبة اليسرى من أسبوعين`. Side is never guessed: with no side token the statement has no
  side. Two sides in one clause, "the knees"/both, a negated, uncertain or questioned clause, or an unknown or
  missing speaker is held (`UnverifiedSymptom`). Left in one segment and right in another is held rather than
  resolved. An unsided report and a sided report in different segments each stay a separate statement citing
  their own segment. Side is re-derived from the whole source segment, so a forged side fails verification.
- **Imaging request (doctor, Arabic).** `بطلب / رح أطلب / سأطلب / بدي أطلب` + a knee MRI or knee X-ray phrase.
- **Withdrawal hold (Arabic; doctor, unknown or unlabeled speaker).** A withdrawal of the same modality holds
  the draft (`UnresolvedOrder`), for example `ألغيت طلب الـMRI.`, `شطبنا الرنين.`, `خلص، ما في داعي للـMRI.`
  A withdrawal whose speaker is unknown or missing is never trusted as a cancellation; it only holds. A
  withdrawal that names another site or another modality does not hold a knee order, and a withdrawal
  attributed to the patient is ignored. A withdrawal never creates, cancels or executes an order.
- **Clinician allergy assertion (doctor, Arabic, English or Hebrew).** `عندك حساسية من البنسلين.`,
  `You have a penicillin allergy.`, `You are allergic to penicillin.`, `יש לך אלרגיה לפניצילין.` and
  `אתה אלרגי לפניצילין.` are never recorded as an allergy and never produce a claim. They hold the draft:
  `UnverifiedCriticalFact` on its own, `ConflictingSafetyFacts` with a patient denial. Questions (`؟`/`?`,
  an opener such as `هل` / `Do you` / `האם`, or "any"/"something" wording), negation, uncertainty
  (`might`, `possible`, `אולי`…) and family references do not hold the draft. English and Hebrew
  matching is a whole-clause pattern with at most one allergen word.
- **Verification.** Every symptom and order is re-derived from its full source segment, with the speaker
  and language checked, before it may enter the draft.

### Not supported (by design, for now)

- Any symptom other than knee pain, any exam other than knee MRI/X-ray, medications, assessments and suggestions.
- Non-drug allergies, drugs outside `medications.py`, other phrasings (for example `بتحسس من …`,
  `יש לי רגישות ל…`), severity, and reactions in any other wording or language (including Hebrew
  `קיבלתי פעם פריחה`). In the same segment as a report they cause a refusal. In a separate segment that names no
  drug, a reaction remark in other words can be omitted.
- Acknowledgments in other wording or in Hebrew or English are not recognized as acknowledgments.
- Contradictions that name neither allergy nor the same drug (for example `I took it last week`), and related
  drugs (a report of penicillin followed by amoxicillin is not linked). The doctor must read the full transcript.
- A doctor remark about an allergy after a **denial** keeps the earlier behaviour: only the assertion patterns
  hold it.
- Hebrew or English source segments, apart from allergy reports. In a segment from the patient, an unknown speaker or no speaker
  label, a Hebrew or English mention of an allergy or of knee pain causes a refusal. **Doctor segments
  are different:** only the narrow English/Hebrew assertion patterns above hold the draft. Any other
  English or Hebrew doctor allergy phrasing (for example `You have a known penicillin allergy.`, with
  two modifier words, or Hebrew with niqqud) is not recognized and is ignored. A Hebrew or English
  knee-pain mention by the doctor is ignored too. Other non-Arabic content is omitted.
- Colloquial phrasings outside the fixed patterns (for example `بلاش الرنين`, `المريض عنده حساسية`).
  In a non-doctor segment, an allergy mention or a knee-pain mention in such a phrasing causes a refusal.
  An Arabic doctor allergy phrasing that does not match the assertion pattern (for example
  `المريض عنده حساسية`) is **omitted** and does not hold the draft. Other unrecognized sentences, including
  unrecognized withdrawals, are omitted and do not hold the draft.
- Arabic note output. The note schema allows only `en` and `he`.

## 3. Boundaries: sources and clinician approval

- **Sources.** Every drafted statement cites the segment it came from. The screen shows each statement next
  to its cited segment(s): segment id, speaker (`Patient`, `Doctor` or `Unknown speaker`), whether the
  segment is marked corrected, and the segment text verbatim.
- **The agent never approves.** It returns only `status: "draft"`. Approval and rejection happen only in
  `Orchestrator.decide_note`, after an explicit click on the screen, under the sidebar label `ctx.doctor_id`.
  The orchestrator's guardrails still apply; for example, approval is blocked while a cited segment has low
  confidence and is not marked corrected.
- **No referral or order execution.** Neither the agent nor the screen calls `refer` or creates a referral.
  Imaging requests are text in the plan section only.
- **Editing (contract v1.1 only).** While a draft awaits review, the doctor can reword one patient or doctor
  statement at a time: choose it, edit it in a form, and press its own **Save edit** button. The save goes through
  the audited `Orchestrator.edit_statement` under `ctx.doctor_id`; the audit event records the statement id, the
  cited source ids and a SHA-256 digest of the text, never the text. The edited wording is labelled
  clinician-authored, and the cited transcript source stays shown verbatim beside it. An edit never approves, never
  changes the transcript and never creates a referral. Suggestions are never offered for editing. The form appears
  only when the orchestrator has `edit_statement` **and** the active note schema declares v1.1; on a v1.0 checkout
  the screen stays read-only for edits and shows the original hint. A source correction still goes through
  `Orchestrator.correct_segment` (not called by this screen), which discards the draft.

### Screen behaviour (`ui/note_screen.py`)

| Encounter state | Screen |
|---|---|
| No encounter | Shared `common.no_encounter` message. |
| `created` / no transcript | Message only. No actions. |
| `transcribed` | Explicit **Create draft** button. |
| `note_drafted` | Statements with their sources, the edit form (v1.1 only), then **Approve** / **Reject**. |
| `note_rejected` | The rejected draft, read-only, and **Create a new draft**. |
| `note_approved`, `referral_ready`, `completed` | Read-only note. No buttons. |

- Each step runs on a copy of the encounter. The session encounter is replaced only when the step succeeds.
- A blocked step shows the shared localized reason (`blocked_message`) and changes nothing.
- An unexpected exception shows only the shared generic error, never its message.
- If Approve and Reject are both received in one run, or **Save edit** together with either, the screen calls
  nothing and shows `invalid_decision`. **Save edit** with unchanged text writes no audit event and changes nothing.
- Unsaved edit text is discarded after any successful step, so it never reappears after reject and redraft.
  The form does not submit on Enter.
- Note and transcript text is rendered with `st.text` only, never Markdown or HTML.
- UI labels are ar/en/he. Review-only labels that have no shared catalog key live in `LABELS` in the screen
  file, not in the shared catalogs.

## 4. Running the tests

Use the existing virtual environment, with no cache or bytecode files:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -p no:cacheprovider -q \
  tests/test_documentation*.py tests/test_note_screen.py
```

| File | Covers |
|---|---|
| `tests/test_documentation_rules.py`, `_agent.py`, `_claims.py`, `_orders.py` | Recognizers, verification and refusals of the component |
| `tests/test_documentation_positive_allergy.py` | Allergy reports in ar/en/he, exact sources, holds, adversarial proposer (omission, forged drug, span, speaker, mutation), orchestrator review and referral with a synthetic referral callback |
| `tests/test_documentation_scripted_allergy.py` | The tracked script `ar_long_01` in full (whole turns and sentence-split), its altered variants, acknowledgments, forged reactions, approval gate |
| `tests/test_documentation_composite.py` | Knee pain and allergy in one segment: both claims and sources, holds, proposer omission and forgery, low confidence |
| `tests/test_documentation_evaluation.py` | Hand-written synthetic encounters with exact expected notes (en and he) and expected refusals |
| `tests/test_documentation_proposer.py` | The private proposer seam: genuine, forged and absent candidates, holds, failures |
| `tests/test_documentation_laterality.py` | Left/right knee pain (41 tests): the team's correction text, side tokens and original offsets, exact EN/HE wording, holds for unknown speaker, negation, uncertainty, bilateral, two-sided and cross-segment conflicts, forged sides, and the shared demo transcript corrected, redrafted and approved through the orchestrator |
| `tests/test_documentation_conflict_regression.py` | EN/HE doctor allergy assertions and unattributed withdrawals: holds, negative controls, holds before any proposer |
| `tests/test_note_screen.py` | The screen through Streamlit `AppTest`, plus one smoke test of the real `app.py`. Works on v1.0 and v1.1 |
| `tests/test_documentation_app_integration.py` | The real `app.py` from a seeded `transcribed` encounter: draft, reject, redraft, approve; approval guardrail; contradictory transcripts held |
| `tests/test_documentation_note_edit.py` | Version allowlist, edit gating, and (v1.1 only) audited edits, blank and unchanged saves, ambiguous input, unsaved text after redraft, suggestions not editable |

Screen tests use a temporary audit database and audio folder, never the tracked `data/audit.db`.

**Full suite and demo:** `AuditLog` defaults to `data/audit.db`. Before running the full suite or
`streamlit run app.py`, point `RAFIQ_AUDIT_DB` at a scratch file outside the repository (for example a
temporary directory). Never write to the tracked database.

### Real `app.py` smoke test

`NoteScreenAppSmokeTest` runs the real `app.py` with `RAFIQ_DEMO=1`, `RAFIQ_NOTE_LANGUAGE=en`, a scratch
audit DB and a temporary audio root. It checks that the real P2 `draft_note` is wired in. It then creates
a draft with the button, checks the citation and the verbatim source text, approves the draft and checks
that no referral was created.

Person 1's transcript review screen (`ui/review_screen.py`) does not exist yet, so the app cannot produce
a transcript through the UI. The test therefore **seeds a synthetic `transcribed` encounter**, built from
`tests/fixtures.valid_transcript()`, directly into session state. When the review screen is wired, the test
should start from that screen instead.

## 5. Known issues and gaps

- **Shared demo assumption in `tests/test_layout.py`.** `WiringTests.test_env_flag_controls_demo` expects
  the demo note drafter under `RAFIQ_DEMO=1`. `core/wiring.py` falls back to the demo only when a module is
  missing, and this module now exists, so that test fails on this branch. The test belongs to Person 4.
  Raise it in the pull request; do not edit it here.
- **Editing needs contract v1.1.** Real on team `main` v1.1 (`edit_statement`). On a v1.0 checkout the screen
  offers no edit and the v1.1-only tests skip.
- **Audio flow not merged.** Person 1's transcription and review screen are not on this branch; the app-level
  tests start from a seeded synthetic `transcribed` encounter.
- **No suggestion review on this screen.** P2 never generates suggestions. Under v1.1, a draft from another
  drafter that contains a pending suggestion cannot be approved here, because this screen has no accept/reject
  control for suggestions.
- **Transcript correction UI not wired.** It depends on Person 1's review screen.
- **No live language-model drafting.** Integration with the Claude API is future work. Only the offline
  proposer seam above exists, exercised by synthetic tests; there is no transport, response parsing or model
  call. Nothing in this package calls an external service today, and no API key is used.
- **Narrow coverage.** See *Not supported* above. Widening it needs new synthetic regression tests first.
- **Assertion and withdrawal holds are pattern-based.** They catch the listed phrasings only. A paraphrased
  assertion or withdrawal outside the patterns is omitted, not held. See `EVALUATION.md` for measured scope.

## 6. Path to a pull request

Work stays on `feature/p2-note-agent`. Do not commit to `main`. Before opening a pull request:

1. Run the focused tests above, then the full suite (`python3 -m pytest`, as in `docs/TEAM_INTEGRATION.md`)
   with `RAFIQ_AUDIT_DB` set to a scratch file, on the latest team `main` (v1.1). Note the known `test_layout`
   failure from section 5.
2. Check `git status`: only `documentation_agent/` (including `EVALUATION.md` and `schema_version.py`), `ui/note_screen.py` and the `tests/test_documentation*.py`
   and `tests/test_note_screen.py` files should be new. Never add `.env`, `data/audit.db` or other generated files.
3. Open the pull request against `main` only after Shahd confirms the readiness gate and approves publication;
   no early pull request and no merge before then. Ask for one review. Point reviewers at `ui/note_screen.py` (edit
   gating, ambiguous input, clinician-authored label), `documentation_agent/schema_version.py` (exact version
   allowlist) and the shared limitations in `EVALUATION.md` §5.
4. Do not merge until the team confirms the shared assumptions: the `test_layout` demo-wiring test (Person 4),
   the scripted `DemoRun` expectation of a canned suggestion, and the Streamlit version range in
   `requirements.txt`. These are shared files; P2 does not change them.
