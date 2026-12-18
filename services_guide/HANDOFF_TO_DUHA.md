# Services Guide: Handoff to Duha (P4)

**From:** Jana (P3, Services Guide & Referral)
**To:** Duha (P4, Orchestrator and team integration)
**Branch:** `Jana` (local only: not pushed, not merged)
**Status:** the independent module is complete for the agreed scope. **Update:** the referral path (`referral.py`, schema v1.2, the `refer()` hook and `ui/referral_screen.py`) is now wired on this branch: see [NOTE_FOR_DUHA.md](NOTE_FOR_DUHA.md). The sections below describe the handoff as it was written; where they say `referral.py` or schema v1.1 is pending, the note supersedes them. D1-D5 are still open.

Everything below was checked against the current source code and a fresh test run.

**Related documents:**
- [README.md](README.md): the full module documentation.
- [INTEGRATION_PROPOSAL.md](INTEGRATION_PROPOSAL.md): reason codes, audit mapping, the draft `referral.schema.json` v1.1, and D1–D5.

---

## A. Module overview

The Services Guide helps the doctor find the right referral service and its
code. It has **exactly two functions**:

1. **Automatic suggestions from the doctor-approved plan.** It reads only the
   `doctor_statement` items of the `plan` section of an approved note. It
   suggests only services that the doctor explicitly wrote, matched by exact
   name or keyword.
2. **Manual multilingual search.** The doctor searches the same catalog in
   Arabic, Hebrew or English, including partial typing such as "mammo".

**Boundaries:**

* **It never diagnoses** and never infers a referral from symptoms, diagnoses,
  AI suggestions or patient statements.
* **It never invents** services, codes, translations or source URLs. Anything
  outside the catalog is `not_found`.
* **It never selects or confirms by itself.** The doctor selects and the
  orchestrator confirms.
* **Postponed and not present:** Form 17, co-payment, coverage, booking.
* **Not present by design:** popularity ranking, learning, and tracking of
  doctor choices.
* **No patient data:** every note, scenario and test uses synthetic data.

---

## B. Current architecture

```
services.db ──(read-only)──> search_tool.Catalog ──> search_tool (match_plan / search_services)
                                                       │
                       normalization.normalize ────────┘
                                                       ▼
                             referral_agent (suggest / select / manual search)
                                                       │
                             guardrails (3 checkpoint checks, trusted catalog)
                                                       │
                             run_scenarios (end-to-end synthetic scenarios)
```

| Part | File | What it does |
|---|---|---|
| Catalog database | `services.db`, built by `seed_services.py` | SQLite. Exactly **three `STRICT` tables**: `services` (id, ar/he/en names, category), `service_keywords` (lang, keyword, normalized keyword), and `service_codes` (authority `MOH`/`CLALIT`/`HOSPITAL`, issuer, code, source, URL, dates, verification status). `CHECK` constraints enforce two things: `verified` requires a source URL and a verification date, and `HOSPITAL` requires an issuer. The build is atomic (temp file plus `os.replace`). |
| Runtime access | `search_tool.Catalog.load` | Opens the database read-only (`mode=ro` URI plus `PRAGMA query_only=ON`), uses parameterized queries, and closes the connection explicitly. It loads into an **immutable** in-memory catalog: frozen dataclasses, tuples, and `MappingProxyType` for names and codes. `default_catalog()` is cached. |
| Normalization | `normalization.py` | Applies NFKC, lower-case, and removes Arabic diacritics and tatweel and Hebrew niqqud. It also unifies letter variants (alef forms, ة→ه, ى→ي, Hebrew final letters) and collapses whitespace. |
| Search engine | `search_tool.py` | Token-sequence matching with Arabic and Hebrew prefix handling. Each service has conservative **conflict rules** (e.g. contrast for 70551, child for adult TTE). **Contextual negation** is applied per clause (e.g. "לא נדרש CT"). Partial typing is completed only in manual search, and only as code-less `candidates`. |
| Referral Agent | `referral_agent.py` | Validates the note: shared `note.schema.json`, approved status, and integer statement ids. A note without a plan, or without plan doctor statements, gives `no_explicit_services`. It builds the suggestions per statement and creates the **pending** doctor selections. |
| Guardrails | `guardrails.py` | Three plain functions, one per agreed checkpoint. Each recomputes the expected output and returns sorted static reason codes. They never raise and never include text. |
| Scenario runner | `run_scenarios.py` plus `scenarios/*.json` | Runs 8 synthetic end-to-end scenarios and prints a PASS/FAIL report showing ids only. The report covers the note in, the suggestions out, the doctor selections, the manual searches and the three guardrails. Run it with `python -m services_guide.run_scenarios`. |

---

## C. Available interfaces

These signatures were verified against the source. Every agent function also
takes an optional `catalog` argument, used by tests for injection. **In
production, omit it**: the default is the trusted, read-only `services.db`.

### `referral_agent.suggest_referrals(note, catalog=None) -> dict`

**Input:** a note dict that follows `note.schema.json`, with `status: "approved"` and a `plan` section.

**Output:** suggestions only; nothing is selected.

```json
{
  "output_type": "referral_suggestions",
  "output_version": "p3-independent-0.1",
  "encounter_id": "enc-…",
  "status": "found | needs_review | not_found | no_explicit_services",
  "items": [
    {
      "statement_id": 10,
      "status": "found | needs_review | not_found",
      "suggestions": [
        {"service_id": "svc_ecg", "name": {"ar": "…", "he": "…", "en": "…"},
         "category": "procedure",
         "suggested_codes": [{"authority": "MOH", "code": "93000",
                              "verification_status": "unverified", "source_name": "…",
                              "source_url": null, "verified_on": null}],
         "score": 1.0, "matched_term": "ECG", "matched_lang": "en", "reason": "…"}
      ],
      "needs_review": [
        {"service_id": "…", "name": {}, "category": "…",
         "reason_code": "pediatric_echo", "reason": "…", "conflict_term": "…"}
      ]
    }
  ]
}
```

* `items` holds one entry per `doctor_statement` of the plan.
* **No statement text is copied** (agreed for v1.1): the UI reads the text from the note by `statement_id`.
* `needs_review` entries carry **no codes**.

**Raises:**
* `InvalidNoteError`: the note is schema-invalid or has non-integer statement ids. Its `.issues` holds JSON pointers only.
* `NoteNotApprovedError`: the note is not approved.
* `CatalogError`: the database is missing, unreadable or of the wrong version.

### `referral_agent.select_referral(note, statement_id, service_id, catalog=None) -> dict`

The doctor picks a service suggested for one plan statement.

* `statement_id` must be a real `int`; `True`, `10.0` and `"10"` are refused.
* The function **recomputes** the suggestions from the note itself. It does not accept a suggestions object.

**Returns** a pending selection:

```json
{
  "output_type": "doctor_selection", "output_version": "p3-independent-0.1",
  "origin": "plan", "encounter_id": "enc-…", "statement_id": 10,
  "service": {"service_id": "svc_ecg", "name": {"ar": "…", "he": "…", "en": "…"}, "category": "procedure"},
  "codes": [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
             "source_name": "…", "source_url": null, "verified_on": null}],
  "selection_status": "selected_pending_confirmation",
  "confirmed": false
}
```

**Raises `SelectionError`** when:
* the statement is not one of the plan's doctor statements;
* the service is under `needs_review`;
* the service was not suggested for that statement;
* an id is missing or of the wrong type.

### `referral_agent.manual_search(query, catalog=None) -> dict`

**Returns:**

```json
{
  "status": "found | candidates | needs_review | not_found",
  "matches": [],
  "candidates": [],
  "excluded": []
}
```

* `matches`: exact matches, with codes.
* `candidates`: partial typing only, **without codes**, with `requires_doctor_selection`.
* `excluded`: conflicting details, without codes.

**Raises:**
* `TypeError`: the query is not a string.
* `ValueError`: the query is longer than 2000 characters.

### `referral_agent.select_manual(query, service_id, catalog=None) -> dict`

The doctor picks a service from the results of `query`, from either `matches` or `candidates`.

**Returns** the same pending-selection shape, with these differences:
* `"origin": "manual_search"`;
* `encounter_id: null` and `statement_id: null`. The orchestrator adds the encounter.

**Raises `SelectionError`** when the service is excluded or was not in the results.

### Guardrails

Each function returns a sorted list of reason codes; `[]` means no objection. **They do not accept a `catalog`**: they always use the trusted catalog.

| Checkpoint | Signature |
|---|---|
| Before display | `guardrails.check_suggestions(note, suggestions) -> list[str]` |
| Doctor selects | `guardrails.check_selection(selection, note=None) -> list[str]` (`note` required for `origin: "plan"`) |
| Before confirmation | `guardrails.check_before_confirmation(selection, note=None) -> list[str]` |

The full reason list is in INTEGRATION_PROPOSAL.md §2. Examples:
* `code_not_in_catalog`
* `selection_not_allowed`
* `selection_not_pending`
* `invalid_statement_id`
* `note_not_approved`
* `selection_differs_from_catalog`

Wrapping them in core's interface is P4's job, for example:
`[Violation("services_guide", r) for r in check_selection(ctx.referral, ctx.note)]`

---

## D. Workflow

```
Approved Note → Suggestions → Doctor Selection → Pending Selection → Orchestrator Confirmation
```

| Step | Owner | Call |
|---|---|---|
| 1. The note is approved | Orchestrator (existing) | — |
| 2. Suggestions | Services Guide | `suggest_referrals(note)`, then guardrail `check_suggestions(note, suggestions)` before display |
| 3. The doctor selects | UI → Orchestrator → Services Guide | `select_referral(note, statement_id, service_id)` or `select_manual(query, service_id)`, then `check_selection(selection, note)` |
| 4. Pending selection | Orchestrator | stores the selection (`selected_pending_confirmation`) and audits `referral_selected` |
| 5. Confirmation | **Orchestrator only** | `check_before_confirmation(selection, note)`, then writes `confirmation` (`decided_by`, `decided_at`) and audits `referral_confirmed` |

**The Services Guide never performs final confirmation.**
* Its outputs always carry `confirmed: false`.
* Any selection marked as confirmed, or carrying a `confirmation`, is refused with `selection_not_pending`.
* Several referrals per encounter are supported: one selection per chosen service.

---

## E. Security and guardrail boundaries

### What the guardrails verify

Each check recomputes, from the **supplied note** and the **trusted read-only
catalog**, what this module would output. It then compares that with the
object received, using canonical JSON so that `11.0` ≠ `11` and `true` ≠ `1`.
The checks **detect alterations that make the output inconsistent with the
supplied note and catalog**, for example:

* an invented, changed or relabelled code, such as MOH shown as CLALIT or marked `verified`;
* a code inside a `not_found` or `needs_review` item;
* a `needs_review` service, or a service that was not suggested for the statement;
* a selection marked confirmed, or carrying a `confirmation`;
* a non-integer, unknown or mismatched `statement_id` or `encounter_id`;
* an unapproved or schema-invalid note;
* any other field that differs from the recomputed result.

### What they do NOT guarantee

The checks prove **consistency, not authenticity**. They do **not** guarantee:

* **Authenticity and doctor identity.** A different but *valid* object passes:
  * another service suggested for the same statement;
  * the same service under another statement that also suggests it;
  * any catalog service presented as a manual selection.
* **That the note is the approved one.** The note comes from the caller, so an edited note passed with a matching selection passes.
* **Immutability or integrity after validation.** Changes made after a check returns `[]` are invisible to that check.

These cases are documented as **outside the module's guarantee** in
`SecurityLimitationTests`. **No authentication, signing or tamper-proofing is
claimed.**

### Why the orchestrator must own the rest

Only the orchestrator knows:
* who the doctor is;
* which note was approved;
* which action the doctor took;
* what was stored between selection and confirmation.

So authenticity, doctor identity, the trusted approved note, pending-selection
integrity and confirmation belong there.

### D1–D5 (recommendations from INTEGRATION_PROPOSAL.md §3a; not implemented)

| # | Recommendation |
|---|---|
| D1 | Pass the orchestrator's **own stored approved note** to every check. Optionally, verify a `sha256` fingerprint of it recorded at approval. |
| D2 | Accept only `(statement_id, service_id)` or `(query, service_id)` from the doctor's action, and call `select_referral` / `select_manual` **in the orchestrator**. |
| D3 | Store a `sha256` of the canonical pending selection at `referral_selected`, and compare it before confirmation. |
| D4 | Check a **deep copy**, and store or confirm that same copy (closes the time-of-check / time-of-use gap). |
| D5 | Record a manual selection as an explicit doctor action (`decided_by`, `decided_at`, origin `manual_search`), without storing the query text. |

HMAC or signing inside the Services Guide is not recommended, and doctor
authentication is out of this module's scope.

---

## F. Database and code status

These are the ten approved pilot services plus two knee services (added so the P2 demo plan resolves), checked in `services.db`:

| service_id | Service (English name in catalog) | Category | Code | Authority | Status | Keywords |
|---|---|---|---|---|---|---|
| `svc_eeg` | EEG (Electroencephalogram) | procedure | 95812 | MOH | unverified | 8 |
| `svc_eeg_sleep` | EEG (Electroencephalogram), sleep | procedure | 95822 | MOH | unverified | 5 |
| `svc_mri_brain` | Brain/brain stem MRI, without contrast material | imaging | 70551 | MOH | unverified | 9 |
| `svc_ct` | CT (Computed Tomography) | imaging | L1039 | MOH | unverified | 9 |
| `svc_duplex_neck_arteries` | Cervical arteries duplex, bilateral | imaging | 93880 | MOH | unverified | 11 |
| `svc_echo_tte_adult` | TTE (transthoracic echocardiography), adult | imaging | 93307 | MOH | unverified | 9 |
| `svc_colonoscopy_diag` | Colonoscopy, flexible, diagnostic | procedure | L5378 | MOH | unverified | 5 |
| `svc_mammography_bilat` | Mammography, bilateral | imaging | 77056 | MOH | unverified | 6 |
| `svc_us_abdomen` | Abdominal US | imaging | 76700 | MOH | unverified | 7 |
| `svc_ecg` | ECG (Electrocardiogram), including interpretation and report | procedure | 93000 | MOH | unverified | 8 |
| `svc_mri_knee` | Lower extremity joints MRI, without contrast material | imaging | 73721 | MOH | unverified | 10 |
| `svc_xray_knee` | Knee radiologic examination, up to two views, per side | imaging | 73560 | MOH | unverified | 10 |

**Codes and sources**

* **All twelve codes are MOH and `unverified`.** 73721 is not knee-specific: it is the
  general MoH code for lower-extremity joints MRI without contrast (the list has no
  knee MRI code), and the catalog shows its official name. Each code was found exactly once in
  both official MoH price-list files (Hebrew and English editions, effective
  01/12/2026). `source_url` and `verified_on` stay `NULL` until the official
  URL and verification date are recorded. The schema forbids `verified`
  without both.
* **No Clalit or hospital codes exist or are invented.** An MoH code is never
  presented as a Clalit code.

**Content that needs review**

* **Hebrew and English names** are shortened from the official MoH names.
* **Arabic names** are proposed translations; **all 97 keywords** are team
  proposals. Both need review by an Arabic-speaking clinician.

**Clinical restrictions** (conservative and not clinically validated). The
following go to `needs_review`, without codes:

* contrast for 70551;
* CTA or angiography for L1039;
* a child for adult TTE (L3307 is another code);
* screening or high-risk for L5378;
* extended or video monitoring for EEG;
* aorta for abdominal US;
* Holter or stress for ECG;
* unilateral for mammography and neck duplex.

**Replacing the pilot with the real code list.** The procedure is in README §2:
rebuild `services.db` from `seed_services.py`, then run the tests and the
scenarios. The interfaces do not change.

---

## G. Test results (fresh run, this handoff)

| Suite | Command | Result |
|---|---|---|
| Module tests | `python -m pytest tests/test_services_guide.py -q` | **209 passed, 526 subtests passed** |
| Scenarios | `python -m services_guide.run_scenarios` | **8 scenarios, 111 checks, ALL SCENARIOS PASSED** (exit 0) |
| Full project | `python -m pytest -q` | **370 passed, 3 skipped, 1 failed** |

**Full-project details**

* **3 skipped:** these tests need `streamlit`, which is not installed.
* **1 failed:** `tests/test_e2e.py::MultilingualAndHostileInputTests::test_hostile_text_is_inert_everywhere`.
  * This failure existed before the Services Guide and is **outside Jana's module**.
  * `tests/test_e2e.py:144` opens `sqlite3.connect(self.audit.path)` without closing it.
  * On Windows, the temporary-directory cleanup then fails with `PermissionError: [WinError 32]` on `audit.db`.
  * Closing that connection (e.g. `contextlib.closing`) should fix it.

**What the module tests cover**

* the schema, the seed data and the committed database;
* read-only access;
* normalization;
* matching, conflicts, negation and partial typing;
* suggestions and selections;
* error privacy (no note text in exceptions);
* the agreed scope (no Form 17 or copay, no statement text);
* all three guardrails;
* security regressions (codes, authorities, service ids, states, integer ids, type changes);
* catalog immutability;
* documented limitations;
* the scenarios.

Mutation checks confirmed that the J2–J4 hardening tests fail when each fix is reverted.

---

## H. Integration tasks for Duha

### Completed (Jana, on branch `Jana`)

- [x] Catalog database (10 pilot services + knee MRI and knee X-ray) and its builder
- [x] Normalization and the search engine (plan matching and manual search)
- [x] Referral Agent: suggestions, plan selection, manual search, manual selection
- [x] Three guardrail check functions (trusted catalog; strict integer ids)
- [x] Synthetic scenarios and a runner; 209 module tests
- [x] README, INTEGRATION_PROPOSAL (reason codes, audit mapping, draft schema v1.1, D1–D5), this handoff

### Pending (owned by Duha)

- [ ] Create the adapter `services_guide/referral.py`, with `build_referral(note, transcript)` over `suggest_referrals(note)`.
  * Note: `core/wiring.py` loads this file as soon as it exists, which is why it was not created.
  * There is a sketch in INTEGRATION_PROPOSAL §3.
- [ ] Integrate with the Orchestrator: state machine and `refer()`. `refer()` currently sets `doctor_approved` and audits `handoff_type` / `needs_form17`.
- [ ] Implement the explicit doctor-selection step (D2).
- [ ] Implement pending-selection storage and the final confirmation step (D1, D3, D4).
- [ ] Implement the audit events `referral_selected` / `referral_confirmed`, with these fields:
  * `encounter_id`, `statement_id`, `service_id`, `code`, `authority`, `decided_by`, `decided_at`;
  * no note or patient text.
- [ ] Update `schemas/referral.schema.json` to v1.1 (draft in INTEGRATION_PROPOSAL §4), and update `core/validate_schemas.py`.
- [ ] Update `tests/fixtures.py` and `core/demo_modules.py` to the v1.1 shape.
- [ ] Register the three Services Guide guardrails in `app.py` (`extra_guardrails=`), and define the checkpoint names.
- [ ] Implement `ui/referral_screen.py`:
  * suggestions, with the statement text read from the note;
  * `needs_review` items without a select button;
  * manual search;
  * the selection.

  Also add the `referral` i18n namespace.
- [ ] Fix the shared test failure (`tests/test_e2e.py:144`, unclosed SQLite connection).

---

## Integration contract (P3 module ↔ P4 orchestrator)

This contract is documented here, not implemented.

1. **No pre-built objects as proof.** The orchestrator must not accept a
   suggestions or selection object from the UI as proof of the doctor's choice.
2. **Explicit identifiers only.** From the doctor's action it receives
   `(statement_id, service_id)` or `(query, service_id)`. It then calls
   `select_referral(note, statement_id, service_id)` or
   `select_manual(query, service_id)` itself.
3. **Trusted note.** The `note` passed to every Services Guide call and check is
   the orchestrator's own stored, doctor-approved note, never one from the
   client.
4. **Pending, then confirmed independently.** The orchestrator stores the
   returned selection as pending (`referral_selected`). Later it runs
   `check_before_confirmation(selection, note)` and only then writes
   `confirmation` itself (`referral_confirmed`). The Services Guide never
   confirms.
5. **Protection between selection and confirmation.** The stored pending
   selection must be protected from change, for example with a `sha256`
   fingerprint compared at confirmation (D3). The object that is checked must
   be the one that is confirmed (D4).
6. **Guardrail results.** Any non-empty reason list blocks the step. Reason
   codes are static strings and safe to log.
7. **Audit privacy.** Audit records contain ids, codes, authority, actor and
   time only. They must never contain note text, statement text, query text or
   patient text.
8. **Catalog.** The orchestrator never supplies a catalog. Production uses the
   trusted read-only `services.db`.

---

## Final handoff summary

**Files owned by Jana** (all untracked on branch `Jana`):

* `services_guide/__init__.py`
* `services_guide/normalization.py`
* `services_guide/seed_services.py`
* `services_guide/services.db`
* `services_guide/search_tool.py`
* `services_guide/referral_agent.py`
* `services_guide/guardrails.py`
* `services_guide/run_scenarios.py`
* `services_guide/scenarios/s01`–`s08` (`*.json`)
* `services_guide/README.md`
* `services_guide/INTEGRATION_PROPOSAL.md`
* `services_guide/HANDOFF_TO_DUHA.md`
* `tests/test_services_guide.py`

**Intentionally left untouched:**

* `app.py`
* `core/` (including `core/wiring.py`, `core/demo_modules.py` and `core/validate_schemas.py`)
* `ui/`
* `schemas/`, including `referral.schema.json`
* `tests/fixtures.py`
* all other shared tests

`services_guide/referral.py` was **not** created.

**Known limitations:**

* All codes are unverified MOH codes.
* The Arabic names and keywords are unreviewed.
* The conflict and negation lists are not clinically validated.
* The catalog has 12 services only.
* There is no Form 17, copay, coverage or booking data.
* Outputs use `p3-independent-0.1` until v1.1 is published.
* The guardrails check consistency, not authenticity (section E).

**Exact next steps for Duha:**

1. Review this handoff and INTEGRATION_PROPOSAL.md.
2. Publish `referral.schema.json` v1.1. Update `validate_schemas`, `fixtures` and `demo_modules`.
3. Create `services_guide/referral.py`, together with the orchestrator selection and confirmation steps, following the contract above and D1–D5.
4. Register the three guardrails in `app.py`.
5. Build `ui/referral_screen.py` and its i18n strings.
6. Fix `tests/test_e2e.py:144`.
7. Run `python -m pytest -q` and `python -m services_guide.run_scenarios`.

**Readiness statement.** The Services Guide is **ready for integration
handoff** as an independent module:

* its interfaces are stable and documented;
* all 209 module tests and all 111 scenario checks pass;
* nothing in shared code was changed.

It is **not production-ready**:

* the codes are still unverified;
* the Arabic content and the clinical rules need review;
* the orchestrator-side protections (D1–D5) and the UI do not exist yet.
