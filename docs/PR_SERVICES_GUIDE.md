# Services Guide on main: MoH price-list search for the referral screen

Branch: `feature/services-guide-on-main`, from `main` (7b852bd).

A doctor can search the 12 curated services and the Ministry of Health price list, pick a code, answer the Form 17
question and see the tariffs. **This PR does not create referrals yet, and the doctor's choice is not saved.** That
needs one decision (below).

## Commits

1. `transcription: guard Unix-only import resource for Windows` (cherry-pick of 3db706d). On Windows, 16 test files
   of `main` could not be imported without it.
2. `services_guide: bring referral agent and MoH RAG onto main` (copied by path from `feature/rag-codes`, 2770bf5).
3. `api: services search endpoint over MoH catalog`.
4. `frontend: service code search, Form 17 tariffs in ReferralPanel`.
5. This document.

The second API layer of `feature/rag-codes` is dropped, not merged.

## What is added

- `services_guide/`: curated catalog (`services.db`), MoH price-list loader, word and semantic search, plan
  suggestions, guardrails, scenarios. `referral.py` is **not** included.
- `GET /api/services/search?q=` (2 to 200 characters) and `GET /api/services/{id}`, in `api/services_search.py`.
  - Auth: the existing `doctor` dependency of `api/main.py` (session cookie and clinical access). No CSRF header,
    because both are GET.
  - `tariffs=true` adds `price_A`, `price_B`, `price_C`; `null` means the file has no value.
  - Only codes from the curated catalog or the loaded file are returned.
- Referral panel: search as you type, three names per result, "machine translation" mark, Form 17 yes/no with no
  default, the three tariffs labelled "tariffs between institutions, not what the patient pays", no copay
  calculation. Arabic, Hebrew and English.

The curated codes are all marked `unverified` in `services.db`, and all 2,319 Arabic names in the current file are
`machine_unreviewed`. The screen marks the machine names; it does not show the code verification status.

## Lines changed in existing files

| File | Change |
| --- | --- |
| `api/main.py` | `from api.services_search import create_router as services_router` |
| `api/main.py` | `app.include_router(services_router(doctor))  # service search (services_guide)` and one blank line, before the audit route |
| `requirements.txt` | added `httpx>=0.27`, `transformers>=4.51,<6` and one comment line |
| `transcription/benchmark_models.py`, `latency_benchmark.py` | the `import resource` guard (commit 1) |
| `frontend/src/app/visit/ReferralPanel.tsx` | search, selection, Form 17, tariffs |
| `frontend/src/app/text.ts` | 20 new keys in each of the three languages |

`api/visits.py`, `api/security.py`, `api/store.py`, `schemas/` and `core/` are unchanged.

## Open decision 1: creating the referral (Duha and Dema)

`services_guide/referral.py` (`build_referral`) is left out because `main` cannot load it:

- it imports `ModuleRefusal` from `core.orchestrator`, which `main` does not have. The API imports the module at
  startup, so adding the file alone would stop the server.
- it writes `referral.schema.json` **v1.2**; `main` has v1.1. v1.1 cannot say "unknown": `copay.exempt` must be
  true or false, and a location needs at least one language. Fitting v1.1 would mean inventing both.

So `referral_available()` is still `False` and the screen keeps showing that the referral module is missing.

Proposed change, all present on `feature/rag-codes` except the last two points:

1. `schemas/referral.schema.json` v1.1 to v1.2: optional `verification_status` on a code, location `languages` may
   be empty, `copay.exempt` may be `null`, optional `next_step`. Update `core/demo_modules.py`.
2. `core/orchestrator.py`: `ModuleRefusal`, and `refer(enc, decided_by=None, *, service_id=None, needs_form17=None)`.
   Copying that branch's `core/` files needs a check against `main`'s tests first.
3. `services_guide/referral.py`, `ui/referral_screen.py`, the `referral.machine_name` i18n key and the tests removed
   from the three test files (see below).
4. `POST /api/visits/{id}/referral` takes an optional body `{"service_id": str, "needs_form17": bool}`, and
   `Visits.refer` passes it to `orch.refer` with the doctor's username. A request without a body behaves as today
   up to the module, which then refuses because the Form 17 answer is missing.
5. The panel sends the selection with "Prepare referral" and drops the "not saved" line.

## Open decision 2: the price-list CSV and git

`services_guide/data/` is ignored. Without the file the server searches the 12 curated services only. Whether the
Ministry's file may be committed (terms of use, updates) is not decided.

## How to run

```
pip install -r requirements.txt
# put the price list at services_guide/data/moh_services_ar.csv (or data/moh/, or set RAFIQ_MOH_CSV)
python -m services_guide.moh_catalog   # report on the file
python -m services_guide.moh_index     # once: downloads multilingual-e5-small, builds the cache (about 5 minutes on a CPU)
cd frontend && npm install && npm run build && cd ..
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

- Keep `--no-access-log`: the search text is part of the URL.
- If the CSV is there but the cache is not, the server logs it, answers with word search, and the first search
  starts building the vectors in the background, which uses the CPU for minutes.
- `RAFIQ_RAG_SEMANTIC=0` turns the embeddings off.

## Tests (Windows)

| | `main` + the guard | this branch |
| --- | --- | --- |
| pytest | 1134 passed, 10 failed, 220 skipped | 1539 passed, the same 10 failed, 220 skipped |
| vitest | 34 passed, 8 failed | 38 passed, the same 8 failed |
| typecheck and build | not run | pass |
| `tests/e2e_react/auth_e2e.mjs --lang ar` | not run | 35/35 |

- The 10 pytest failures are in `test_consent`, `test_e2e`, `test_sample_recordings` and `test_security_audit`:
  Windows symlink rights (WinError 1314), file modes, and an open `audit.db` (WinError 32).
- The 8 vitest failures are in `RafiqApp.test.tsx` and are there on `main`. Two of them were tried alone and passed,
  so state probably leaks between tests of that file (not investigated).
- 56 test functions that need `referral.py`, schema v1.2 or the dropped API were taken out: 47 from
  `test_services_guide.py` (everything from the v1.2 schema section to the end of the file, plus one test), 7 from
  `test_rag_codes.py` and 2 from `test_rag_plan.py`. They come back with decision 1.
- `services_guide/README.md` and the hand-off notes in that folder still describe `referral.py`.

## Not tested

- `tests/e2e_react/e2e.mjs` and most of `tests/test_api.py`: they need recordings that are not in git, so the API
  tests of visits are skipped on this machine.
- The new panel in a real browser with the real backend (it was tested with a replaced `fetch` only).
- Hebrew wording and the machine-translated names were not reviewed by a speaker of the language or a clinician.
- Semantic search thresholds are calibrated on this price list, not clinically validated.
