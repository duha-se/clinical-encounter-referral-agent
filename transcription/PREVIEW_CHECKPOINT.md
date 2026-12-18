# Integration preview checkpoint (2026-12-18)

Local integration of Person 1's transcription branch with the team's `main` (P2 documentation agent, contract
v1.1), to preview the combined app. **Nothing here is pushed.** Branch `integration/preview` is local only.

## 1. Branches and folders

| What | State |
|---|---|
| `feature/transcription-integration` (folder `rafiq-integration/`) | `3a9b7e0` = `destination/feature/transcription-integration`. Untouched by this work. |
| `destination/main` (fetched) | `330716a` (P2 documentation agent merged, contract v1.1). Not modified. |
| `backup/merge-main-8d03d3d` (local) | the first merge `8d03d3d`, kept as a backup. |
| `integration/preview` (local, worktree `../rafiq-preview/`) | `8d03d3d` merge (still current with `330716a`) + `3cec661` consent fix + the sidebar / checkpoint commit on top. |
| Pre-merge backup of local data | `../local_data_backup_2026-12-18_premerge/` (tar of all untracked data + `sha256_manifest.txt`, 1359 files). |

Local data in the preview worktree are **copies** (not links) of the synthetic datasets from `rafiq-integration/`
(`data/sample_audio/visit_001..011`, `hebrew_synthetic`, `arabic_synthetic`, `excerpts`, `data/transcripts`,
`transcription/results`). They are untracked and never committed.

## 2. Done

### 2.1 Orchestrator.start contract v1.1 (`3cec661`)
- `review_flow.hand_off` calls `start(..., consent=True, recorded_by=...)` only with arguments from
  `consent.start_arguments(encounter, session_key=...)`: the consent record must be valid at that moment (granted,
  current notice, not withdrawn, this session); `recorded_by` is the clinician who confirmed it, re-checked against
  the label format (2-64 `[A-Za-z0-9_.@-]`, stricter than the orchestrator's 1-64). Otherwise `start()` is never called.
- Tests: direct `start()` calls updated; module-level refusals still hold when a caller claims consent; new tests
  (`test_handoff_passes_the_verified_consent_to_the_orchestrator`, `test_no_valid_consent_never_reaches_the_orchestrator`,
  `start_arguments` session check); note approval reviews suggestions first (v1.1 `suggestions_unreviewed`); screen
  tests open the transcript page explicitly (default page under `RAFIQ_DEMO=1` is the demo page).
- Full suite on the merged tree with data and `RAFIQ_REQUIRE_LOCAL_DATA=1`: 1251 passed, 1 skipped (team's own
  v1.0-only test), 1 known failure (`test_layout::test_missing_modules_fall_back_with_demo`).

### 2.2 Sidebar: always on the RIGHT, in ar / he / en (user requirement)
Root cause of "sidebar becomes very narrow and overlaps the page" (every page, every window size, worst on the audit
log): `ui/layout.page_css` (team file) put `direction: rtl` on Streamlit's layout containers (`.stApp`, sidebar).
Streamlit 1.68 then drew the sidebar on the right but still collapsed it the left-hand way (`min/max-width: 0` +
`translateX(-300px)`), i.e. 300px into the page, where its content (40px minimum) stayed visible as a squeezed
column. `ui/review_screen.py` patched this only on the transcript page, so behaviour differed per page.

Fix (global, `ui/layout.py`; `SIDEBAR_CSS`, same rules for every language):
- text direction only on content: `stSidebarContent`, `stMain`, dialogs, popovers, toasts;
- `stAppViewContainer { flex-direction: row-reverse }`: sidebar on the right, Streamlit's own sizing kept;
- open: fixed 300px (resize handle removed: it is built for a left-hand sidebar);
- collapsed: `transform: none`, `visibility: hidden` (contents hidden, not squeezed, out of the keyboard order);
- expand button on the right of the toolbar, collapse button on the sidebar's inner edge, arrows mirrored;
- `<= 768px` (Streamlit's auto-collapse width): the open sidebar is a fixed drawer from the right;
- headings and captions follow the language on every page; toasts bottom-left.
`ui/review_screen.py` no longer has sidebar/chrome rules (only its progress-bar mirror, scoped to `rv_root`).
Duha's `tests/test_layout.py::CssTests` still pass unchanged. **`ui/layout.py` is Duha's file: this change exists
only on `integration/preview` and must be proposed to her before it can go anywhere else.**

Unit tests (`tests/test_review_screen.py::ShellCssTests`): direction never on layout containers; right-hand rules
identical for ar/he/en; collapsed hidden; fixed width; drawer media query; the screen adds no sidebar rules.

Browser (`tests/ui_audit/audit_streamlit.mjs --flow navigation`): per language, 3 rounds of navigation over every
page, collapse/expand on the audit page and after a page change, same-session resizing 1920 -> 1280 -> 900 -> 700 ->
480 -> back (drawer open/close at <= 768), same-session language switching ar -> he -> en -> ar with navigation.

| Run | Result |
|---|---|
| 1920x1080 | 459/459 passed |
| 1280x720 | 459/459 passed |
| 700x800 (drawer) | running at checkpoint time, no failure so far |
| 1440x900 `--visit` (real Whisper visit -> note page in navigation) | not started at checkpoint time |
| 1440x900 `--flow sidebar` (transcript + review screens, real Whisper) | not started at checkpoint time |

Evidence: `.preview_runtime/browser_results_2026-12-18/` (untracked): `1_left_sidebar_before_fix/` (bug reproduced:
collapsed sidebar at width 0 with 12-18 visible elements over the page in ar/he), `2_left_sidebar_variant_superseded/`
(left-hand variant, rejected by the user), `3_right_sidebar_current/` (current), inspection scripts and DOM dumps.

## 3. Resume here (do not repeat section 2)

1. Start a test server (port 8766, temporary audit DB; never the tracked `data/audit.db`):
   `cd rafiq-preview && RAFIQ_DEMO=1 RAFIQ_AUDIT_DB=/tmp/<dir>/audit.db RAFIQ_AUDIO_ROOT=/tmp/<dir>/audio ../clinical-encounter-referral-agent/.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8766 --server.headless true`
2. Finish the browser runs that were not completed:
   - `node tests/ui_audit/audit_streamlit.mjs --url http://127.0.0.1:8766/ --out <out> --flow navigation --size 700x800` (only if its log in `3_right_sidebar_current/nav_700x800.log` does not end with a `passed` summary line)
   - `... --flow navigation --size 1440x900 --visit`
   - `... --flow sidebar --size 1440x900`
3. Run the full suite once more on the preview worktree:
   `RAFIQ_REQUIRE_LOCAL_DATA=1 PYTHONDONTWRITEBYTECODE=1 ../clinical-encounter-referral-agent/.venv/bin/python -m pytest -q -p no:cacheprovider`
   (expected: only the known `test_layout` failure and the team's one v1.0 skip).
4. Restart the user's preview server (port 8765) so it serves the sidebar fix:
   `RAFIQ_DEMO=1 RAFIQ_AUDIT_DB=$PWD/.preview_runtime/audit.db ... --server.port 8765`
5. Open items for decisions (not done):
   - **Speaker attribution (blocks every real note).** The P2 agent refuses to draft from Whisper transcripts:
     they carry no `speaker`, and P2 never attributes an allergy or symptom without one (`UnverifiedCriticalFact`
     on both Arabic demo visits; probe script `p2_probe.py` in the evidence folder). Options for a team decision:
     (a) the clinician assigns doctor/patient per segment in the review screen (Person 1 scope; needs a `speaker`
     field in the review schema, team contract mapping, audit and tests); (b) automatic diarization: local models
     only, no paid/external API; pyannote's gated Hugging Face models need the user's approval of their terms
     (do not accept them without it); (c) P2 accepts unlabeled segments (P2 scope, weaker safety). Do not bypass
     P2's guardrail.
   - P2 coverage: knee pain / knee imaging only; notes in he/en only.
   - The team demo page cannot create a visit in the integrated app (its scripted `start()` uses raw audio, which
     the real transcription module refuses without an approved review, by design). Team decision.
   - Streamlit keeps collapsed-sidebar inputs focusable natively; now hidden by `visibility` in `SIDEBAR_CSS`.
   - Known `test_layout::test_missing_modules_fall_back_with_demo` failure is unchanged on team `main`.
   - P3 referral module is not on `main`: the app needs `RAFIQ_DEMO=1` (referral stub only).
6. Never push `integration/preview`, never modify `main`. Anything for the real branch must be re-applied on
   `feature/transcription-integration` (Person 1 files) or proposed to Duha (`ui/layout.py`), after the user's approval.

## 4. Update: automatic speaker identification (2026-12-18, done on integration/preview)

Full report (Arabic): `transcription/SPEAKER_IDENTIFICATION_REPORT_AR.md`. Code: `transcription/diarization.py`
(SpeechBrain ECAPA, local, pinned hashes in `transcription/speaker_model.sha256`), pipeline stage `diarize`, review
(Speakers view, speaker card, approval needs verified speakers, approved fingerprint covers the role), team contract
passes only clinician-verified `speaker`. Gradio standalone UI: speaker buttons. Tests: `tests/test_diarization.py`,
`tests/test_speaker_handoff_e2e.py` (real P2 agent), browser flow `--flow speakers` (27/27).

Environment: isolated `.venv-diarization/` in this worktree (ignored by git), reusing the shared torch 2.15 read-only
via a .pth file; speechbrain 1.1.2, torchaudio 2.11.1, scipy, soundfile installed there only; model in
`.venv-diarization/models/`. Shared .venv unchanged. Run the app with it and the watcher off:
`RAFIQ_DEMO=1 RAFIQ_AUDIT_DB=... .venv-diarization/bin/python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8765 --server.headless true --server.fileWatcherType none`

Evidence (untracked): `transcription/results/diarization/` (`diarization_eval_sentence.json`, `timing_summary.json`,
`e2e_*.json`), `data/sample_audio/arabic_synthetic/e2e_knee_01/` (synthetic E2E visit + stored Whisper output).

Do not repeat: the evaluation (all groups), the E2E runs, the speed profiling (batch 1 vs 32), the fragment-merge
tuning. Still open: full 10-minute pipeline timing ON AC POWER; team decision on adding speechbrain to the shared
environment; overlap detection (pyannote 3.1 needs the user's approval: gated); feature-branch port (section 5).

## 5. Update: similar voices, overlap hint, hand-off guard (diarization 0.2.0, 2026-12-18)

- Similar voices: when one voice is found, `separate_close_voices` looks again and accepts two only under strict checks.
  Hebrew scenarios 01, 03 and 04 are now separated (word attribution 98.8-99.1%); 0 of 190 one-speaker controls were
  divided; visit_003 stays refused (its division is wrong). Synthetic single-voice Hebrew only, and the limits were
  chosen on the same data: not evidence for human Hebrew speech.
- Role cues: question words match whole words ("את" no longer matches "אתמול"). Hebrew 02 and 04: voices separated, no
  role proposed (the patient asks many questions); the clinician chooses.
- Overlap: advisory `speaker.overlap_hint`, English only, fitted by `transcription/fit_overlap_hint.py`. Leave-one-visit-
  out on PriMock57: overlapping segments drawn to attention 39 -> 61 of 221; 44 of 116 hints right. Most overlap is still
  unmarked. Tried and not used: extra 1 s windows (about +11 s per 10 minutes), a classifier trained on mixed audio.
- `ReviewFlow.hand_off` itself refuses an unapproved transcript; tested for every unresolved speaker status.
- `test_layout::test_missing_modules_fall_back_with_demo`: the test assumes the transcription module is missing. Fix for
  Duha's file proposed, NOT applied: `.preview_runtime/patches_for_duha/test_layout_missing_modules.patch`.
- Evidence (untracked): `results/diarization/diarization_eval_sentence_1797628069.json`, `overlap_hint_fit.json`.

## 6. Update: moved to feature/transcription-integration (2026-12-18, user approved, local only, not pushed)

- `feature/transcription-integration` was fast-forwarded to `prepare/feature-speakers` (includes `destination/main`
  330716a, still the latest main). Backup of the old tip: `backup/feature-before-speakers-3a9b7e0`.
- Section 5's `test_layout` patch is now applied (missing modules are simulated; both tests still check the same rule).
  This and `ui/layout.py` are Duha's files: tell Duha when the branch is pushed.
- Team setup guide: `transcription/SPEAKER_IDENTIFICATION_SETUP.md`.
- The app now runs from `rafiq-integration` with the environment and model of `rafiq-preview/.venv-diarization`
  (`RAFIQ_SPEAKER_MODEL_DIR`). Do not delete the preview worktree.
