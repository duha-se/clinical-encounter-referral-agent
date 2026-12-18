# Security audit: Person 1 transcription module

Date: 2026-12-18. Scope: `transcription/` (consent, encounter, recorder, pipeline, jobs, asr_engine, transcribe,
guardrails, review/*, review_flow, handoff), `ui/review_screen.py`, `ui/views.py`, `ui/media.py`,
`ui/transcription_app.py`. Method: code review and local, authorized tests with synthetic data only
(`tests/test_security_audit.py`, 31 tests). No network, no external service, no real patient data. Shared modules
(Duha's app shell, orchestrator, audit log, shared schemas) were read but not changed; issues there are listed in §4.

Severity is for this prototype on a single clinic machine: **High** = patient data exposure or a wrong clinical
record without user error; **Medium** = exposure that needs local access or abuse; **Low** = defence in depth.

## 1. Summary

| # | Area | Finding | Severity | Status |
|---|---|---|---|---|
| F1 | XSS / Markdown injection | Suggestion line in the Streamlit review screen showed transcript text as Markdown without escaping (`![x](https://…)` would load an external image = tracking beacon; links) | Medium | **Fixed** (`md()` escaping) |
| F2 | Transcript-based prompt injection | Hand-off to the Documentation Agent (an LLM) did not say that the transcript is untrusted data | Medium | **Fixed (Person 1 side)**: `content_security` notice and a list of instruction-like segments in the hand-off, contract 0.3.0-provisional. The agent must still treat it as data (Person 2). |
| F3 | Resource exhaustion | Unlimited queued transcription jobs: Whisper is serialised, but every waiting job has already stored its recording (≤ 200 MB) and runs FFmpeg | Medium | **Fixed**: `jobs.MAX_ACTIVE_JOBS = 3`, refusal "busy" (3 languages), temp file cleanup kept, audit event |
| F4 | Disk exhaustion | No free-space check before storing an upload | Medium | **Fixed**: `recorder.check_disk_space` refuses (`disk_full`) before anything is written |
| F5 | Cross-session data leakage | Full processed recordings > 10 MB (≈ > 5 min) were played through `st.audio`, which publishes them under `/media/<hash>`, reachable from any session that knows the address | Low | **Fixed**: embed limit 32 MB; every processed recording (≤ 19.2 MB at 600 s) stays inside the page. Originals > 32 MB in the pre-transcription preview still use `st.audio`. |
| F6 | File writes | `exists()` check then write (race; a planted symlink could be followed) in review export and `save_transcript` | Low | **Fixed**: exclusive create (`O_EXCL`), symlinks refused before `resolve()` (also dangling ones) |
| F7 | Supply chain | A changed Whisper checkpoint makes `whisper.load_model` re-download it from the internet (breaks "never download implicitly") | Low | **Fixed**: `asr_engine.verify_checkpoint` checks the published SHA-256 first and refuses; 0.56 s once per process (measured, turbo 1.62 GB) |
| F8 | Sensitive data in metadata | The upload's original file name (`display_name`, ≤ 200 chars) is stored in `metadata.json`; a file name can contain a patient name | Low | Open (documented); it never becomes a path. Proposal: store only the extension or a hash. |
| F9 | Retention / deletion | Recordings and transcripts are never deleted, also after consent withdrawal | Policy | Open: needs a team decision (retention period, who may delete, audit of deletion) |
| F10 | Dependencies | No vulnerability database was queried (pip-audit not installed; installing it in the shared venv and querying OSV/PyPI needs approval) | — | Open: offline review only (§3.9) |

No High finding. Everything else that was tested held (§3).

## 2. Fixes (files)

| Fix | Files | Tests |
|---|---|---|
| F1 | `ui/review_screen.py` (suggestion line) | `test_suggestion_line_escapes_transcript_text`, `test_markdown_escape_neutralises_payloads` |
| F2 | `transcription/review/export.py` (`CONTENT_SECURITY_NOTICE`, `INSTRUCTION_LIKE`, `instruction_like_segments`) | `test_handoff_marks_speech_as_untrusted_data`, `test_negation_scope::test_written_file_is_the_same` |
| F3 | `transcription/jobs.py`, `transcription/review_flow.py`, `i18n/*.json` (`review.msg.busy`) | `test_active_jobs_are_limited` |
| F4 | `transcription/recorder.py`, `i18n/*.json` (`review.err.disk_full`) | `test_full_disk_refuses_before_writing` |
| F5 | `ui/review_screen.py` (`EMBED_LIMIT`) | `test_full_processed_recording_is_embedded_not_published` |
| F6 | `transcription/review/export.py`, `transcription/transcribe.py` | `test_export_never_follows_a_planted_symlink` |
| F7 | `transcription/asr_engine.py` | `test_changed_checkpoint_is_refused_without_download` |

The instruction-like scan is deliberately narrow. Ordinary clinical sentences ("you are now on 10 mg",
"new instructions for the inhaler") are not listed, and a test checks this. The text is never changed or removed.

## 3. Areas tested and existing controls confirmed

1. **Consent bypass**:
   - Ingestion without consent writes nothing.
   - A consent file copied from another encounter is rejected (encounter id inside).
   - Another browser session's consent is rejected (session hash).
   - One consent covers one recording (SHA-256 binding), withdrawal blocks further steps, and a symlinked consent
     file is ignored.
   - Limit: the consent record is a local file without a signature. Anyone with write access to the encounters
     folder can forge it (local trust model).
2. **Malicious or malformed audio**:
   - An HLS playlist pointing at `file:///etc/passwd` and an `ffconcat` script are refused (format allow-list
     decided from the content by ffprobe), and nothing is stored.
   - Text or HTML disguised as `.wav`/`.m4a`/`.ogg` is refused.
   - A WAV header claiming more data than present is refused as `incomplete`.
   - Oversize (`too_large`) is refused before conversion. Overlong (`too_long`) is refused also with a lying
     header; conversion is bounded by `-t 601`.
   - FFmpeg and ffprobe get an argument list (no shell), absolute paths, `-protocol_whitelist file`, a timeout,
     and bounded output.
3. **File type, size, duration**: content-based detection; 200 MB; 600 s (unchanged); 0.5 s minimum; digital
   silence refused.
4. **Path traversal**: encounter ids are validated by a strict pattern before any path is built (`..`, absolute
   paths, NUL, upper-case hex and URL-encoded forms are refused). The upload name is never used as a path (staged
   as `incoming` in a private temp dir).
5. **Unauthorized access / cross-session**:
   - Encounter folders are `0700`, originals `0400`, and the encounters folder has its own `.gitignore`.
   - Gradio media are served by 192-bit capability tokens bound to one file, re-checked against allowed roots.
     The Gradio backup binds to 127.0.0.1.
   - Streamlit workspaces are per session; audio is embedded (F5).
   - There is no user authentication: prototype. Anyone who can open the app on the machine can use it (§4).
6. **Logs and temp files**:
   - Engine logs carry exception text only, never transcripts.
   - Audit events carry codes and settings, not transcript text.
   - Staged uploads live in a `0700` temp dir with a generated name and are removed on discard, on job end, or on
     session end (weakref finalizer; also kept after the new "busy" refusal). FFmpeg output goes to unnamed
     temporary files.
7. **XSS**: Gradio views escape every interpolated value (`esc()`, existing tests with `<script>`); the Streamlit
   screen escapes Markdown (`md()`), and F1 was the one gap found.
8. **Prompt injection**: F2. Guardrails and review never execute transcript content. The text reaches an LLM only
   through the hand-off.
9. **Dependencies (offline review)**:
   - Versions: openai-whisper 20250625 (pinned), torch 2.15, streamlit 1.68, gradio 6.33, fastapi 0.167,
     starlette 1.10, jsonschema 4.26, numpy 2.5.5, pillow 13.0, requests 2.34.2, urllib3 2.8, FFmpeg 9.1.
   - Whisper loads checkpoints with `torch.load(weights_only=True)`, which mitigates pickle code execution; F7
     adds the hash check.
   - FFmpeg parses untrusted media and is the largest attack surface: keep it updated; sandboxing it (separate
     low-privilege process / container) is the next step if real uploads are accepted.
   - A real vulnerability scan (`pip-audit` against OSV) needs approval: it means installing a tool in the shared
     environment and a network query.
10. **Retention and deletion**: F9; nothing is deleted automatically, and withdrawal keeps the files (by design so
    far, `consent.py`).

## 4. Shared-module issues (not changed; for Duha / the team)

| Issue | Where | Recommendation |
|---|---|---|
| Streamlit listens on all network interfaces by default (no `.streamlit/config.toml`) | app shell (`app.py`, project config) | Add `server.address = "127.0.0.1"` (and keep XSRF protection on) unless remote access is intended and authenticated |
| No clinician authentication; the reviewer id is typed | app shell / team | Real login before any non-synthetic use |
| Hand-off consumer must treat text as data | Person 2 (Documentation Agent) | Put transcript text only in a data/quoted section of the prompt; honour `content_security` |
| Retention policy | team | Define retention, deletion rights and an audited delete tool |
| `transcript.schema.json` (team contract) has no field for removed segments or experiencer | shared schema | Optional additions, if Person 2 needs them |

## 5. Re-test

- Full suite (scratch copy): **693 passed**, 1 known failure unrelated to Person 1
  (`tests/test_layout.py::WiringTests::test_missing_modules_fall_back_with_demo`), 808 subtests passed.
- Before the push (2026-12-18): with the local data and `RAFIQ_REQUIRE_LOCAL_DATA=1` (no skipping allowed) 695 passed,
  0 skipped, 808 subtests, same single known failure; clean checkout without data: 542 passed, 163 skipped
  (absent local datasets), same single known failure.
- Protected files: unchanged (SHA-256 compared with the copy taken before the changes); the only schema changed is
  Person 1's own `transcript_review.schema.json` (optional `asr.removed_segments`).
