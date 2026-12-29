# Services Guide & Referral (Person 3)

> **Status:** independent module, complete and tested, **not yet wired into the
> app**. P4 integrates it following the agreed Option A. See
> [section 11](#11-integration-interface-for-p4) and
> [INTEGRATION_PROPOSAL.md](INTEGRATION_PROPOSAL.md).

## 1. Purpose and boundaries

The Services Guide helps the doctor find a medical service and its code in a
small, curated catalog, in Arabic, Hebrew or English. It has exactly **two
functions**:

* **Automatic suggestions:** the services the doctor explicitly wrote in the
  `plan` of an **approved** note.
* **Manual search:** the doctor looks a service up by name.

Agreed flow: **approved note → suggestions → doctor selection (pending) →
orchestrator confirmation.** The doctor always decides.

The module **never**:
* diagnoses, or infers a service from symptoms, diagnosis, examination or results;
* uses AI suggestions or patient statements as referral instructions;
* invents a service or a code;
* selects or confirms a referral by itself;
* writes to the database;
* logs anything.

There are no popularity-based recommendations, no rankings by previous
choices, no learning, and no tracking of doctors' selections.

### Files

| File | Purpose |
|---|---|
| `normalization.py` | `normalize(text)` for Arabic, Hebrew and English text |
| `seed_services.py` | The only writer of the catalog: schema + seed data |
| `services.db` | The SQLite catalog (committed; read-only at runtime) |
| `search_tool.py` | Search engine: `search_services`, `match_plan`, `select_service` |
| `referral_agent.py` | Public API: suggestions, selection, manual search |
| `guardrails.py` | Checks for the three agreed guardrail checkpoints |
| `scenarios/*.json` | Synthetic visits (approved notes as P2 will produce them, doctor actions, expected results) |
| `run_scenarios.py` | Runs every scenario through the whole Services Guide workflow and prints a PASS/FAIL report |
| `INTEGRATION_PROPOSAL.md` | Agreed integration decisions and P4's tasks (its schema draft is superseded by v1.2) |
| `NOTE_FOR_DUHA.md` | What changed in shared files when the referral path was wired |

## 2. Database

### Structure

Three STRICT tables (`PRAGMA user_version = 1`):

| Table | Columns | Key rules |
|---|---|---|
| `services` | `service_id` PK, `name_ar`, `name_he`, `name_en`, `category` | id `[A-Za-z0-9_-]{1,32}`; names trimmed, 1–200 chars; category `imaging` / `lab` / `specialist` / `procedure` |
| `service_keywords` | `keyword_id`, `service_id` FK, `lang`, `keyword`, `keyword_norm` | lang `ar` / `he` / `en`; `keyword_norm = normalize(keyword)`; unique per (service, lang, keyword_norm) |
| `service_codes` | `code_id`, `service_id` FK, `authority`, `issuer`, `code`, `source_name`, `source_url`, `verified_on`, `verification_status`, `recorded_on` | authority `MOH` / `CLALIT` / `HOSPITAL`; `issuer` only for HOSPITAL; `verified` needs an `https://` URL and a valid date; non-verified codes have no verification date; one (authority, issuer, code) maps to one service |

### Content

* **12 services** (10 pilot services, plus 2 knee services so the P2 demo plan resolves):
  * EEG 95812;
  * sleep EEG 95822;
  * brain MRI without contrast 70551;
  * general CT L1039;
  * bilateral neck-artery duplex 93880;
  * adult TTE 93307;
  * diagnostic colonoscopy L5378;
  * bilateral mammography 77056;
  * abdominal US 76700;
  * ECG with interpretation 93000;
  * knee MRI 73721: the general MoH code for lower-extremity joints MRI without
    contrast. The list has no knee-specific MRI code, and the official name is shown;
  * knee X-ray 73560 (up to two views, per side).
* **97 keywords** in Arabic, Hebrew and English.
* **Every code is an MoH tariff code** (`authority: "MOH"`), checked to occur
  exactly once in both editions of the MoH price list (Hebrew and English,
  effective 01/12/2026).
* **Every code is `unverified`:** the official source URL and the verification
  date are not recorded, so `source_url` and `verified_on` are `null`.
* **There are no Clalit or hospital codes.** An MoH code is never presented as
  a Clalit code.
* Hebrew and English names are shortened from the official MoH names. Arabic
  names and all keywords are team proposals that still need review.

### Regenerating

```
python -m services_guide.seed_services
```

* It rebuilds `services_guide/services.db` from `seed_services.py`: atomically,
  with foreign keys on and the integrity checked.
* Edit `seed_services.py`, never the database. A test fails when the committed
  database differs from what the script builds.
* The build fails with a clear message if the file is locked (close the app;
  OneDrive sync can also lock it).

### Replacing the pilot catalog (real code list)

The 12 services are a pilot. To replace them with the team's real code list:

1. Check every code against its official source, as was done for the pilot.
   Never mark a code `verified` without a source URL and a verification date.
2. Replace `SERVICES` in `seed_services.py`, keeping the same fields.
3. Run `python -m services_guide.seed_services`.
4. Update:
   * the pilot-specific expectations in `tests/test_services_guide.py`
     (`APPROVED_MOH_CODES`, `EXPECTED_KEYWORD_COUNT`, the service-specific
     search tests);
   * the conflict rules in `search_tool.py`, which are keyed by `service_id`;
   * `scenarios/*.json`.
5. Run `python -m services_guide.run_scenarios` and the tests. Everything must
   pass before the new catalog is used.

### Runtime access

* The catalog is opened read-only (`mode=ro`, `PRAGMA query_only`).
* It is read once into memory, and the connection is closed.
* Searching never touches the file. Importing the modules opens nothing.

## 3. Normalization

Text is normalized before matching:
* NFKC, then lower case;
* Arabic diacritics and tatweel removed;
* Hebrew niqqud and cantillation removed (maqaf kept);
* أ/إ/آ/ٱ → ا, ة → ه, ى → ي;
* Hebrew final letters → regular forms;
* whitespace collapsed.

Common one-letter or one-word prefixes (ال، بال، لل، و، ب، ل / ה، ב، ל، ו، מ، ש)
are also recognised.

## 4. Automatic suggestions

### Input

The input is a dict that follows the shared `schemas/note.schema.json`.
`load_note(path)` reads one from a UTF-8 JSON file (at most 1 MB).

* It is validated with the shared `core.validate_schemas.validate("note", …)`:
  the structure plus unique statement ids.
* `status` must be `"approved"` with an `approval` record.
* There must be a `plan` section.

Example (synthetic):

```json
{
  "schema_version": "1.0", "encounter_id": "enc_demo_01", "language": "he", "status": "approved",
  "approval": {"decided_by": "dr_demo", "decided_at": "2026-12-16T10:00:00Z"},
  "sections": [
    {"name": "assessment", "statements": [
      {"id": 1, "text": "חשד להפרעת קצב", "kind": "suggestion", "source_ids": []}]},
    {"name": "plan", "statements": [
      {"id": 10, "text": "אק\"ג ואקו לב לילד", "kind": "doctor_statement", "source_ids": [2]},
      {"id": 11, "text": "MRI של הברך", "kind": "doctor_statement", "source_ids": [3]},
      {"id": 12, "text": "קולונוסקופיה", "kind": "doctor_statement", "source_ids": [4]}]}
  ]
}
```

### How it works

* **What is read:** only `doctor_statement` items of `plan` sections. AI
  `suggestion` items, patient statements and other sections are ignored.
* **Matching:** each statement is searched on its own, with exact names and
  keywords only (no partial matching).
* **Conflicts and negations:** a conflicting detail (section 8), or a negation
  attached to the service ("לא נדרש CT", "no need for colonoscopy"), puts the
  service under `needs_review` **without codes**. A negation elsewhere
  ("ECG, not urgent") does not count.
* **Independence:** one statement's problem never removes another statement's
  suggestions.

### Usage and output

```python
from services_guide.referral_agent import load_note, suggest_referrals
suggestions = suggest_referrals(load_note("approved_note.json"))
```

```json
{
  "output_type": "referral_suggestions",
  "output_version": "p3-independent-0.1",
  "encounter_id": "enc_demo_01",
  "status": "needs_review",
  "items": [
    {"statement_id": 10, "status": "needs_review",
     "suggestions": [
       {"service_id": "svc_ecg",
        "name": {"ar": "تخطيط كهربائية القلب (ECG) مع التفسير والتقرير",
                 "he": "ECG, אלקטרוקרדיוגרם, כולל פענוח ודוח",
                 "en": "ECG (Electrocardiogram), including interpretation and report"},
        "category": "procedure",
        "suggested_codes": [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
                             "source_name": "Ministry of Health Price List for Ambulatory and Hospitalization Services, effective 01/12/2026",
                             "source_url": null, "verified_on": null}],
        "score": 0.8, "matched_term": "אק\"ג", "matched_lang": "he",
        "reason": "keyword 'אק\"ג' (he) matched the text"}],
     "needs_review": [
       {"service_id": "svc_echo_tte_adult",
        "name": {"ar": "تخطيط صدى القلب عبر الصدر (TTE)، للبالغين",
                 "he": "אקוקרדיוגרפיה חיצונית, TTE, מבוגר",
                 "en": "TTE (transthoracic echocardiography), adult"},
        "category": "imaging", "reason_code": "pediatric_echo",
        "reason": "93307 is adult TTE; child TTE has a different code (L3307).", "conflict_term": "ילד"}]},
    {"statement_id": 11, "status": "not_found", "suggestions": [], "needs_review": []},
    {"statement_id": 12, "status": "found",
     "suggestions": [{"service_id": "svc_colonoscopy_diag", "…": "…",
                      "suggested_codes": [{"authority": "MOH", "code": "L5378", "…": "…"}]}],
     "needs_review": []}
  ]
}
```

* Outputs carry `statement_id` but **not** the statement text (agreed for
  v1.1). The screen reads the text from the note.
* `suggested_codes` help the doctor choose. They are not a referral, and the
  output has no selection or confirmation field.

## 5. Manual search

```python
from services_guide.referral_agent import manual_search
manual_search("تخطيط قلب")      # or "אק\"ג", "ECG", "mammo", ...
```

| Result field | Content |
|---|---|
| `matches` | exact name/keyword matches, **with codes** |
| `candidates` | part of a word or a typo (e.g. `mammo`, `ركب`, `colonscopy`), ranked prefix > substring > fuzzy, at most 8 results with `matches`, **without codes**, `requires_doctor_selection: true` |
| `excluded` | conflicting details, without codes |

* `status`: `needs_review` > `found` > `candidates` > `not_found`.
* A generic word such as `MRI` lists every service that has it, as candidates;
  none is chosen for the doctor.
* A typed code (e.g. `73721`) matches that exact code only (`match_type: "code"`).
* `برك` (Hebrew `ברך` in Arabic letters) is a manual-search alias for the two
  knee services (`SEARCH_ALIASES`). Plan matching does not read it. Needs review.
* A negated search (`no knee`) or a conflicting detail goes to `excluded`.
* Conflict and negation words are recognised with one typo (`contrst`,
  `صبعة`), here and in the plan. `without contrast` must be typed correctly to
  count; two typos in one word are not caught.

```json
{"status": "found",
 "matches": [{"service_id": "svc_ecg", "name": {"ar": "…", "he": "…", "en": "…"}, "category": "procedure",
              "codes": [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
                         "source_name": "Ministry of Health Price List …", "source_url": null, "verified_on": null}],
              "score": 1.0, "match_type": "exact", "matched_field": "keyword", "matched_lang": "ar",
              "matched_term": "تخطيط قلب", "reason": "keyword 'تخطيط قلب' (ar) matched the text"}],
 "candidates": [], "excluded": []}
```

## 6. Doctor selection

```python
from services_guide.referral_agent import select_referral, select_manual
select_referral(note, statement_id=10, service_id="svc_ecg")    # from the plan
select_manual("mammo", "svc_mammography_bilat")                 # from manual search
```

* **From the plan:**
  * both ids are required;
  * the suggestions are **recomputed** from the note, so a caller's copy is not trusted;
  * the service must be suggested for that exact statement;
  * a `needs_review` service can never be selected.
* **From manual search:** the service must be among the query's `matches` or
  `candidates`. `excluded` services can never be selected.
* Codes are read again from the catalog and checked: known authority and
  status, `verified` only with a URL and date.

The result is always **pending**:

```json
{
  "output_type": "doctor_selection",
  "output_version": "p3-independent-0.1",
  "origin": "plan",
  "encounter_id": "enc_demo_01",
  "statement_id": 10,
  "service": {"service_id": "svc_ecg", "name": {"ar": "…", "he": "…", "en": "…"}, "category": "procedure"},
  "codes": [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
             "source_name": "Ministry of Health Price List for Ambulatory and Hospitalization Services, effective 01/12/2026",
             "source_url": null, "verified_on": null}],
  "selection_status": "selected_pending_confirmation",
  "confirmed": false
}
```

* Manual selections have `"origin": "manual_search"`, with `encounter_id` and
  `statement_id` set to `null`.
* Confirmation, `decided_by` and `decided_at` belong to the orchestrator.

## 7. Statuses and errors

| Status | Where | Meaning | Codes? |
|---|---|---|---|
| `found` | suggestion item, manual search | confirmed exact match(es) | yes (suggested only) |
| `needs_review` | suggestion item, manual search | conflicting detail or negation | **no**; cannot be selected |
| `not_found` | suggestion item, manual search | no catalog service | **no** |
| `candidates` | manual search | partial word or typo only | **no** until selected |
| `no_explicit_services` | suggestions | no plan section, or a plan without doctor statements | — |

The overall suggestion status is `needs_review` > `found` > `not_found`.

| Exception | When |
|---|---|
| `InvalidNoteError` (`.issues`: JSON pointers + messages) | unreadable / non-UTF-8 / non-JSON file, schema-invalid note, non-integer statement ids |
| `NoteNotApprovedError` | `draft` or `rejected` note |
| `SelectionError` | a selection that was not offered, needs review, or lacks explicit ids |
| `CatalogError` | `services.db` missing, unreadable or of another schema version |

No exception message, argument or chained exception contains note text or
query text.

## 8. Clinical guardrails

### Conflict rules (matching)

| Service (code) | Not matched when the text mentions |
|---|---|
| Brain MRI without contrast (70551) | contrast / ניגוד / صبغة ("without contrast" is fine) |
| General CT (L1039) | CTA, angiography, arthrography, urography, general anesthesia, virtual colonoscopy |
| Diagnostic colonoscopy (L5378) | population at risk / high risk (45378), screening, excision, stent, virtual |
| Adult TTE (93307) | child / ילד / طفل (L3307); TEE, stress, fetal echo |
| EEG (95812) / sleep EEG (95822) | extended, monitoring, 24 hours, video, telemetry; regular EEG also on "sleep" (→ 95822) |
| Abdominal US (76700) | aortic aneurysm / aorta |
| ECG (93000) / mammography (77056) / neck duplex (93880) | Holter, stress / unilateral, biopsy / unilateral |
| Knee MRI (73721) | contrast ("without contrast" is fine); MRA / angiography (73725) |
| Knee X-ray (73560) | third or additional view (73562), arthrography (73580), another modality named (MRI, CT, US) |

**These conflict and negation word lists are conservative, team-made safety
rules, not clinically validated rules.** A false alarm only costs a doctor
review. They need a clinician's review before production use.

### Checkpoint checks (`guardrails.py`)

Each check recomputes the expected output from the supplied note and the
trusted catalog and compares it with what it received. It **detects
alterations that make the output inconsistent with the supplied note and
catalog.**

| Agreed checkpoint | Function | Refuses |
|---|---|---|
| Before displaying suggestions | `check_suggestions(note, suggestions)` | unapproved/invalid note, invented or relabelled codes, codes in `not_found` / `needs_review`, unknown or non-integer statement ids, any other difference from the recomputed suggestions |
| Doctor selects | `check_selection(selection, note)` | `needs_review` or unsuggested services, codes not in the catalog, already-confirmed selections, non-integer statement ids, any other difference from the recomputed selection |
| Before final confirmation | `check_before_confirmation(selection, note)` | the same, re-checked at confirmation time |

* Each function returns sorted static reason codes (`[]` = OK).
* They never raise, and they never include text.
* **The catalog is always the trusted, read-only one** from `services.db`.
  The public functions take no `catalog` argument; catalog injection exists
  only in the private `_check_*` functions, for tests.
* Comparison is by canonical JSON, so `11.0` ≠ `11` and `true` ≠ `1`.
* The full list of reasons is in INTEGRATION_PROPOSAL.md.

**What the checks do not guarantee** (see section 10):

* **authenticity or doctor identity:** a different but *valid* object passes;
* **that the note is the approved one:** the caller supplies it;
* **immutability or integrity after validation:** changes made after a check
  returns `[]` are not seen.

These are the orchestrator's job (recommendations D1–D5 in
INTEGRATION_PROPOSAL.md).

## 9. Running the tests

```
python -m services_guide.run_scenarios               # end-to-end scenarios, readable report
python -m pytest tests/test_services_guide.py -q     # Services Guide only (includes the scenarios)
python -m pytest -q                                  # whole project
```

**The scenarios** (`scenarios/*.json`) play complete visits without the rest
of the app. Each approved note has the exact `note.schema.json` shape that
P2's documentation agent will produce.

| Scenario | What it proves |
|---|---|
| s01 | one Hebrew plan referral → colonoscopy L5378, pending selection |
| s02 | three independent referrals in one plan; a service cannot be selected for another statement |
| s03 | found + `needs_review` (child echo, CT angiography) + `not_found` (knee MRI) side by side |
| s04 | "לא נדרש CT" is negated; "ECG, not urgent" is not |
| s05 | English note: brain MRI with vs. without contrast, sleep EEG, abdominal US |
| s06 | symptoms, diagnosis, AI suggestions and patient requests produce no referral |
| s07 | a draft note is refused |
| s08 | manual search in Arabic, Hebrew and English: matches, candidates, `not_found`, `needs_review`, selections |

Each run checks guardrail checkpoints 1–3 as well.

The tests use synthetic data only. They cover:
* normalization (Arabic, niqqud, cantillation);
* schema constraints and seed data;
* the committed database matching the seed script;
* search in three languages, conflicts and negation;
* note validation and plan-only extraction;
* independent statements;
* selection rules;
* MOH/`unverified` preservation;
* the guardrail checks;
* read-only access and closed connections;
* error privacy.

## 10. Known limitations

1. **All codes are `unverified`** until the official source URL and the
   verification date are recorded.
2. **Arabic names and all keywords** are team proposals; they need review by an
   Arabic-speaking clinician.
3. **The conflict and negation lists** are conservative and not clinically
   validated. Some safe requests go to review, e.g. "do not delay ECG".
4. **The catalog is small:** 12 services. Anything else is `not_found` by
   design.
5. **No Form 17, co-payment, coverage or booking data.** These are postponed
   until reliable sources are researched.
6. **Wired in for the referral path, but only partly:**
   * `services_guide/referral.py` (`build_referral`) and `ui/referral_screen.py` exist, and the
     orchestrator passes the doctor's service and Form 17 answer to `refer()`. The result is a
     schema v1.2 referral (see `NOTE_FOR_DUHA.md`);
   * the separate selection/confirmation steps and audit events of D1-D5 are **not** implemented:
     `refer()` creates the referral in one step;
   * the v1.2 code object has no `issuer`, and the screen was tested through a stand-in for
     `streamlit`, not in a browser.
7. **Manual-search selections are checked against the catalog only.** The query
   itself is not stored or re-checked at confirmation, so any catalog service
   can appear as a manual selection.
8. **Consistency checks, not security guarantees.** The guardrails detect
   outputs that are inconsistent with the supplied note and the trusted
   catalog. They do not detect, and these tests document as outside the
   module's guarantee (`SecurityLimitationTests`):
   * a switch to another service that was also suggested for the statement;
   * the same service moved to another statement that also suggests it;
   * a manual-search selection that the doctor never made;
   * an edited note passed together with a selection that matches it;
   * any change made after a check has returned `[]`.

   No authentication, signing or tamper-proofing is claimed. Mitigations
   belong to the orchestrator (D1–D5 in INTEGRATION_PROPOSAL.md).
9. **Statement ids must be real integers.** A note whose statement ids are
   `11.0` or `true` is refused as `InvalidNoteError`, although the shared
   `note.schema.json` validator accepts `11.0` as an integer.

## 11. Integration interface for P4

Agreed: **Option A**.

| Stage | Call |
|---|---|
| 1. `build_referral(note, transcript, *, service_id=None, needs_form17=None)` | adapter in `referral.py`: resolves exactly one service (or raises a `ModuleRefusal`) and returns a v1.2 referral; `transcript` is unused |
| Checkpoint: before display | `check_suggestions(note, suggestions)` |
| 2. Doctor selects | `select_referral(note, statement_id, service_id)` or `select_manual(query, service_id)` → stored as pending |
| Checkpoint: selection | `check_selection(selection, note)` |
| 3. Orchestrator confirms | `check_before_confirmation(selection, note)`, then the orchestrator writes `confirmation` and the audit event |

* Audit events: `referral_selected` / `referral_confirmed`.
* Audit fields: `encounter_id`, `statement_id`, `service_id`, `code`,
  `authority`, `decided_by`, `decided_at`. Never note text.
* Field mapping, reason codes and P4's remaining tasks are in
  [INTEGRATION_PROPOSAL.md](INTEGRATION_PROPOSAL.md); the schema is
  `schemas/referral.schema.json` v1.2, and the changes are in [NOTE_FOR_DUHA.md](NOTE_FOR_DUHA.md).

## MoH price list search (RAG)

Manual search (`GET /api/services/search`) covers the 12 curated services **and** the MoH price list.

**Data:** `services_guide/data/moh_services_ar.csv`, committed (see [MOH_DATA.md](MOH_DATA.md)); `data/moh/` or
`RAFIQ_MOH_CSV` name another copy. Without a file, search works on the 12 services only.

```
python -m services_guide.moh_catalog   # report: rows, unique codes, empty and zero prices
python -m services_guide.moh_index     # once: download the model, build the vector cache (minutes on a CPU)
```

The application never downloads the model. Until it is loaded, search uses words only (`"semantic"` in the
response says which). `RAFIQ_RAG_SEMANTIC=0` turns the embeddings off.

**Rules**

* Price-list results are candidates: the doctor picks. A code that is not in the loaded tables is refused.
* The 12 curated services come first, under their manual names.
* A similarity below the threshold is not shown; no strong result gives an empty list and a message. Paraphrases
  in other words than the list uses may therefore find nothing ("cataract surgery", "gastroscopy").
* Contrast and negation conflicts give `needs_review`; a conflicting service is listed without its code.
* `name_ar` of the price list is an unreviewed machine translation and is labelled on the screen.
* Tariffs A/B/C are between institutions, not what the patient pays. They are shown only when Form 17 is needed.
  Nothing is computed or chosen from them.

The contrast word lists and the similarity threshold are team-made and not clinically validated.

## Suggestions from the plan

`suggest_referrals` keeps the exact matches of the 12 curated services and adds up to five price-list
**candidates** per plan statement (`plan_search.py`): the statement is cut into requests, the doctor's words are
translated with `synonyms.json`, and entries are ranked and cut (`plan_search_config.json`). Negated requests
give nothing; contrast conflicts are hidden or go to review. A candidate is never chosen automatically.
Accuracy and limits: `docs/RAG_EVALUATION.md`.
