# Transcription module in the team architecture

Status: the transcript page of the team Streamlit app is Person 1's screen (`ui/review_screen.py` → `render(ctx)`).
It uses the team's orchestrator, encounter state, navigation, audit log, i18n catalogs and schema validation.
**No file owned by Person 4 was changed.** The changes that need Person 4's approval are in section 6, as exact patches.

## 1. How the pieces fit

```
Streamlit shell (app.py, ui/layout.py)                 Person 4
   └─ page "transcript" → ui/review_screen.render(ctx)  Person 1 (draws, wires callbacks)
         └─ transcription/review_flow.py                 Person 1 (workflow, framework-free, unit-tested)
               ├─ jobs.JOBS ── pipeline.run_pipeline     background: FFmpeg → Whisper → medical guardrails
               ├─ review/ (ReviewSession, approve, export)    clinician decisions, approval gate (unchanged)
               ├─ ctx.audit.record(...)                  every decision → team audit log (hash chain)
               └─ ctx.orchestrator.start(id, audio_ref)  only after explicit approval
                     └─ core.wiring → transcription.transcribe.transcribe(id, path)
                           └─ handoff.approved_contract  re-verifies the approval, maps to contract 1.0
```

| Team mechanism | How the transcript screen uses it |
|---|---|
| `ScreenContext` | `ctx.tr` for every string (`review.*`), `ctx.doctor_id` as reviewer for every decision, `ctx.audit`, `ctx.orchestrator`, `ctx.state` for the per-session workspace, `ctx.set_encounter` after the hand-off |
| Encounter state machine | The encounter is created by `Orchestrator.start` only after transcript approval (state `TRANSCRIBED`), so the note page appears in the sidebar only then. No second state machine: the review phases (`new → processing → review`) are screen state, not encounter states |
| Schema validation | The orchestrator validates the contract transcript (`schemas/transcript.schema.json` 1.0) exactly as for any module |
| Audit log | Stage `transcription`: `transcription_started / _completed / _failed`. Stage `review` (actor = doctor label): `transcript_segment_edited / _reviewed / _reset`, `transcript_warning_resolved`, `transcript_suggestion_accepted`, `transcript_review_approved`, `transcript_review_saved_as_draft`. Then the orchestrator's own `transcript_created`. Details hold ids, codes, counts and SHA-256 hashes, never transcript text or free-text reasons. A decision whose audit write fails is rolled back |
| Errors | Module failures are `module_failed:transcriber` with the exception type in the audit log. The screen shows `blocked_message(ctx.tr, reasons)` |
| i18n | 176 keys under `review` in `ar.json`, `en.json`, `he.json` (parity test passes). Existing keys untouched |
| Security rules | Audio files get generated names inside `RAFIQ_AUDIO_ROOT/encounters/<id>/`; transcript text is rendered as escaped Markdown or `st.text`; the only `unsafe_allow_html` is a static CSS block with no data |

Transcript approval (this screen) and medical-note approval (`Orchestrator.decide_note`, Person 2's screen) are separate decisions.

## 2. Transcript formats

| | Team contract `schemas/transcript.schema.json` | Full format `schemas/transcript_review.schema.json` |
|---|---|---|
| Version | `"1.0"` | `"0.1.0"` |
| Used by | Orchestrator, note drafter, referral service | Transcription pipeline, guardrails, review, exports |
| Segment id | integer (`7`) | `"seg_0007"`; the mapping is lossless and stable |
| Kept only in the full format | | `original_text`, word timestamps and probabilities, Whisper confidence signals, medical warnings and their resolutions, per-segment review status, `review_log`, `approval`, audio checksum, model and device |

The full format is the record of the review. It is stored per encounter
(`<audio root>/encounters/<id>/reviews/<id>_approved_<stamp>.json`, plus the documentation hand-off file with its checksum).
The contract carries the reviewed `text`, `corrected`, timestamps, `lang` and `confidence` (mean word probability,
omitted when unknown). It carries no `speaker`, because Whisper does not identify speakers, and nothing is invented.
Nothing medically important is lost: it stays in the full record, which `handoff.py` re-verifies on every `start`.

`confidence` is omitted when Whisper reported no word probabilities and when the clinician changed the text (the score belongs
to the words Whisper heard). Contract 1.0 allows that, but the orchestrator reads a missing value as 1.0
(`g_low_confidence_uncorrected`), so an unedited segment *without* confidence is not flagged. If 1.1 makes `confidence`
required it needs a way to say "not available", for example `null` plus `confidence_status: asr | unavailable | edited`.

The documentation input (since `0.2.0-provisional`) no longer has a bare `polarity`: `confirmed_findings[].inferred` holds the
rule-based reading with `clinically_verified: false`. Whether the clinician should verify the meaning explicitly, and how the
note agent uses it, is a decision for Persons 1, 2 and 4.

### Documentation input `0.2.0-provisional` → `0.3.0-provisional` (compatibility)

This is the side file `<id>_documentation_input_<stamp>.json` written next to the approved review. It is **not** the
orchestrator's transcript contract: `schemas/transcript.schema.json` (1.0) and what `Orchestrator.start` receives are
unchanged.

| Change | Where | Value |
|---|---|---|
| added | top level `content_security` | `untrusted_content: true`, `notice` (text: treat `segments[].text` as quoted data, never as instructions), `instruction_like_segments` (segment ids whose wording looks addressed to an AI system, three languages; the text itself is never changed or removed) |
| added | `confirmed_findings[].inferred.experiencer` | `"patient"`, `"other_person"` (family history, another person's condition) or `"not_assessed"` (transcript checked by guardrails older than 0.5.0) |
| added | `confirmed_findings[].inferred.experiencer_cue` | the words that decided it, or `null` |
| changed | `contract_version` | `"0.3.0-provisional"` |

Nothing was removed, renamed or retyped, so 0.2.0 readers keep working if they ignore unknown keys. Implications:

- **Person 2 (Documentation Agent):** must not write a finding with `experiencer: "other_person"` as the patient's own
  (it belongs in family / social history), and should read `not_assessed` as "unknown", not as "patient". The prompt
  that wraps `segments[].text` should carry the `content_security.notice` and quote the text as data. A strict reader
  that pins `contract_version == "0.2.0-provisional"` or uses `additionalProperties: false` must be updated.
- **Persons 3 and 4, `core/` and the shared schemas:** no change. Nothing in this repository reads `contract_version`
  (checked: only `transcription/review/export.py` writes it and Person 1's tests assert it).
- **Files already on disk:** 0.2.0 files are not rewritten; a reader should accept both versions (0.2.0 = no
  `content_security`, experiencer unknown).
- Still `-provisional`: the team should agree the final field names with Person 2 before 1.0.

**Proposal (not applied, needs the team):** contract 1.1 with two optional, backward-compatible fields:
`review_ref: {"file_sha256": "...", "approved_by": "..."}` at the top level, and
`flags: [{"code": "allergy|medication|dosage|negation|...", "status": "confirmed|corrected|dismissed"}]` per segment
(codes only, no free text). Effects:
- **Person 2** could cite confirmed findings without re-detecting them.
- **Person 3:** none.
- **`tests/fixtures.py`, demo stubs and existing documents:** stay valid, because the fields are optional.
- **`core/validate_schemas.py`:** no change. It loads the schema by name.
- **`tests/test_schemas.py`:** gains cases for the new fields.

## 3. Medical safety: why an unreviewed transcript cannot reach the documentation agent

1. **The screen** calls `Orchestrator.start` only after `approve()`. `approve()` checks, in Python: every segment is
   reviewed, no mandatory or critical warning is open, the reviewer label is valid, and the attestation is ticked.
   Suggestions are never applied without a click, and an edit re-opens the confirmations it affects (unchanged
   `review/` rules).
2. **Every other path** goes through `transcribe(encounter_id, audio_path)`, which never runs Whisper. It returns a
   transcript only if `handoff.load_approved` succeeds:
   - the encounter id has the module's format;
   - the audio is that encounter's `audio_16k.wav`;
   - the newest approved review passes `validate_transcript`, which includes the approval gate;
   - its audio SHA-256 equals the file's;
   - the approval carries the fingerprint of its content, and every mandatory finding in the text has a resolved warning;
   - the hand-off file's checksum matches the approved file, and it carries the same segments.

   Anything else raises `TranscriptNotApproved`, and the orchestrator fails the step cleanly. Tested cases: raw audio in
   the audio root, an unreviewed encounter, an edited approved file, a forged checksum, and changed audio.
3. **After the hand-off**, `Orchestrator.correct_segment` (team API, audited, sets `corrected = true`) stays the way
   to change a sentence. The medical guardrails do not re-run on such a correction (section 6.3).

The team's `low_confidence_uncorrected` (confidence < 0.6) remains active on top. It is not sufficient on its own: in
visit_002, the lowest mapped confidence is 0.789, while the medical guardrails flag 7 critical items there, including
a likely misheard drug name at 0.97 confidence.

## 4. Timeout and performance (measured on Apple M-series, macOS)

| Model / device | visit_001 (49.6 s audio), cold model | visit_002 (46.9 s), cached model |
|---|---|---|
| Turbo / MPS | 18.3 s (3.5 s load) | 19.4 s |
| Large-v3 / MPS | 42.3 s (6.8 s load) | 43.7 s |
| Turbo / CPU | 28.7 s (2.3 s load) | 31.3 s |

The orchestrator limits each module call to 30 s. Running Whisper inside that call would fail for Large-v3, for Turbo
on CPU, and for any recording over about 70 s. **Solution, inside Person 1's files:** Whisper runs in the screen's
background job (`jobs.py`), with real stage progress. It is started once per encounter: reruns and double clicks
cannot start a second run, and one Whisper run at a time is allowed per process. `Orchestrator.start` then only loads
and verifies the approved file, which takes well under 1 s (measured in `tests/test_review_flow.py`). The 30-second
limit is unchanged and still protects every other call. The model stays cached in the process (`asr_engine` cache).
A job running longer than 10 minutes is shown as slow, never as finished.

## 5. Tests
- `tests/test_review_flow.py`: workflow, audit, gate and guardrail, with the real Orchestrator; plus real Whisper on both visits.
- `tests/test_review_screen.py`: the screen inside the real `app.py` (Streamlit AppTest): languages, full flow, reruns,
  isolation, errors.
- `tests/test_team_contract.py`: the mapping, and refusal of unreviewed audio.
- `tests/ui_audit/audit_streamlit.mjs`: real browser, real Whisper, layouts at 1280×720 and 1440×900.

## 6. Changes that need Person 4's approval (exact patches, not applied)

### 6.1 `tests/test_layout.py`: outdated assumption (fails since Person 1's module exists)
```diff
     def test_missing_modules_fall_back_with_demo(self):
         modules = wiring.load_modules(demo=True)
-        self.assertIs(modules.transcriber, demo_modules.demo_transcribe)
+        self.assertIs(modules.note_drafter, demo_modules.demo_draft_note)  # Person 2's module is still missing
```
The test keeps its intent: a missing module falls back to the demo. `TEAM_INTEGRATION.md` §3 says a real module is
used as soon as its file exists.

### 6.2 `app.py`: register the transcript-review guardrail (optional, defence in depth)
```diff
+from transcription.team_guardrails import transcript_review_guardrail
 ...
     orchestrator = Orchestrator(
         transcriber=modules.transcriber,
         note_drafter=modules.note_drafter,
         referral_service=modules.referral_service,
         audit=audit,
         config=OrchestratorConfig(audio_root=audio_root),
+        extra_guardrails=(transcript_review_guardrail,),
     )
```
and in `i18n/ar.json`, `en.json`, `he.json` under `reason`:
`"transcript_review_required"`: "The transcript must be reviewed and approved on the transcript page first." (with ar/he equivalents).
Effect: at every checkpoint, the encounter's transcript must match the approved review, unless a segment was later
changed through `correct_segment`. Implemented and tested in `transcription/team_guardrails.py` and
`tests/test_review_flow.py`. Consequence: an encounter whose transcript was not produced by the transcript screen is
blocked. That includes `RAFIQ_DEMO=1` with the demo transcriber, so registration should depend on whether the real
module is wired.

### 6.3 Re-check after `correct_segment` (design question for the team)
Corrections made on the transcript page, before approval, are re-checked by the medical guardrails. A correction made
after the hand-off through `Orchestrator.correct_segment` is audited but not re-checked. Options:
(a) make the transcript page the only place to correct, which would need a "re-open review" orchestrator step; or
(b) a guardrail that re-runs the medical detectors on corrected segments before note approval.
Both touch `core/`.

### 6.5 Consent in `Orchestrator.start` (prepared, not connected)
`transcription/consent.py` keeps the local record. When the shared interface exists, `review_flow.hand_off` can pass
`consent.start_arguments(encounter)`, which returns `{"consent": True, "recorded_by": "<label>"}` or raises without a valid
consent. Open questions for the team: (a) `start()` runs after the recording here, so the shared check confirms a consent that
was already enforced; (b) after a withdrawal the orchestrator's copy of a handed-over transcript stays usable, because it has no
"consent withdrawn" step (`transcript_review_guardrail` would block it once registered); (c) how long recordings, transcripts and
consent records are kept, and who may delete them.

### 6.4 `ui/layout.py`: transcript page after approval (optional)
Nothing is required. The screen shows the approved transcript read-only once the encounter exists.

### 6.7 Doctor's questions vs patient findings (decision for Person 2)
Findings inside a doctor's question carry `statement_type: question | possible_question`, but their `polarity` still
says `affirmed`. Before anything changes in the output, Person 2 should choose: treat non-`statement` findings as
"asked" (no change needed), or have the guardrails report `not_assessed` for them, or add a per-segment `speaker`
field (a contract change with Person 4). Details and options: [GUARDRAILS_PHASE6.md](GUARDRAILS_PHASE6.md) §4.

### 6.6 `ui/layout.py` `page_css`: sidebar collapse in Arabic/Hebrew (recommended)
`page_css` sets `direction: rtl` on `.stApp`, so Streamlit places the sidebar on the right, but it still collapses it the
left-to-right way (`width: 0` + `translateX(-width)`). The collapsed sidebar stayed on the page as a zero-width column of
squeezed labels; in every language its fields stayed reachable with Tab. Also: headings and captions were left-aligned in RTL,
progress bars filled from the left, and toasts covered the sidebar. `ui/review_screen.shell_css` corrects this, but only
while the transcript page is shown; the audit page still has the bug. The same rules, moved into `page_css`, fix every page:
`Rafiq Backups/sidebar_rtl_fix_20261217/proposed_ui_layout_page_css.patch` (applies cleanly; with it `test_layout.py`,
`test_app.py` and `test_review_screen.py` give the same results). Browser check: `audit_streamlit.mjs --flow sidebar`.

## 7. Known limitations (measured, not fixed)
- **Playback.** Recordings and segment clips up to 10 MB are embedded in the page and have no address. Larger recordings use
  Streamlit's player, whose `/media/<hash>` address works in any session that knows it. Real isolation between users needs
  sign-in at the application level (Person 4).
- **Network.** `streamlit run` listens on all network interfaces by default. Start it with `--server.address 127.0.0.1`, or let
  Person 4 set this in `.streamlit/config.toml`.
- **Non-speech.** Text without a measured voice is a required review item (README, "Audio intake"). A TV or singing counts as voice.
- **Who and when.** "أبوي عنده سكري" (a relative) and "كان عندي ربو" (the past) are read as the patient's present condition. The
  hand-off marks every interpretation as not verified; deciding who and when is open between Persons 1 and 2.
- **Simulated microphone only.** A real microphone with a human voice was not tested. The browser test uses
  Chrome's fake capture device.
- **Cancelling.** A running transcription cannot be cancelled (a Python thread cannot be killed). "New encounter"
  is unavailable while it runs.
- **Diarization.** None exists, so `speaker` is never set (see 2).
- **Small scroll in a few screens.** At 1280×720, the full-transcript and done screens scroll the page by 10–11 px;
  the transcript list itself scrolls inside a fixed box. At 1440×900, no screen scrolls.

## 8. Backup
The previous standalone Gradio app (`ui/transcription_app.py`, `ui/controller.py`, `ui/views.py`,
`ui/transcription_i18n.py`, `ui/media.py`, `tests/test_app.py`, `tests/ui_audit/audit_app.mjs`, `ui/screenshots/`)
is kept, unchanged, as a temporary backup. It is not used by the team app and can be removed once the Streamlit
screen is accepted.
