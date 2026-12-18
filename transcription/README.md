# Transcription module (Person 1)

Audio in, reviewed transcript out. Whisper Turbo (default) or Large-v3, on Apple Silicon MPS with automatic CPU
fallback; medical guardrail warnings; a clinician review and approval workflow; and the hand-off file for the
documentation agent. **Synthetic data only. Educational prototype: there is no clinician authentication.**

How this module plugs into the team orchestrator, and what still needs a team decision: [`INTEGRATION.md`](INTEGRATION.md).

## Files

| Path | What it does |
|---|---|
| `transcribe.py` | Whisper result -> full transcript; CLI; **`transcribe(encounter_id, audio_path)`**, the team entry point: returns only a clinician-approved, re-verified transcript (`handoff.py`) |
| `review_flow.py`, `jobs.py` | Workflow behind the Streamlit transcript screen: background Whisper job, decisions, team audit log, hand-off to `Orchestrator.start` |
| `handoff.py`, `team_guardrails.py` | Approval verification used by `transcribe()`; optional orchestrator guardrail (not registered) |
| `sentence_segmentation.py` | Sentence-like review units built from Whisper's words, with their source, times and reasons. Default for new encounters; `RAFIQ_SEGMENTATION=whisper` keeps Whisper's segments |
| `evaluate_segmentation.py` | Real Whisper run on both visits: Whisper segments vs review units |
| `team_contract.py` | Maps the full transcript onto the team contract (`schemas/transcript.schema.json`, version 1.0) |
| `asr_engine.py` | `WhisperEngine`: model choice, MPS/CPU selection and fallback, model cache, language detection (ar/he/en) |
| `recorder.py` | Validates uploaded or recorded audio by content (ffprobe), converts it to 16 kHz mono WAV (FFmpeg), keeps the original read-only |
| `consent.py` | The clinician's record of the (simulated) patient's consent; required before recording, upload, Whisper, review, approval and hand-off |
| `speech_evidence.py` | Measures human voice in the samples; finds text that Whisper invented for noise or silence |
| `encounter.py` | One private folder per encounter under `data/encounters/` (git-ignored) |
| `pipeline.py` | validate -> preprocess -> transcribe -> guardrails -> validate -> prepare review; one Whisper run at a time |
| `guardrails.py`, `medical_lexicon.json` | Medical warnings (allergies, medications, doses, negation, numbers, …). They never change the text |
| `review/` | Review session, corrections, warning decisions, approval rules, exports |
| `transcript_validation.py` | Validates the full transcript (`schemas/transcript_review.schema.json`) plus rules a schema cannot express |
| `text_normalization.py`, `evaluate.py`, `benchmark_models.py`, `compare_visits.py` | Evaluation and benchmarking (WER/CER, critical medical terms) |
| `EVALUATION_REPORT*.md`, `results/` | Benchmark reports and stored results for visit_001 and visit_002 |

The screen is `ui/review_screen.py`; its strings are under `review` in `i18n/*.json`. The previous Gradio app
(`ui/transcription_app.py`, `controller.py`, `views.py`, `transcription_i18n.py`, `media.py`) is kept as a temporary backup.

## Setup

1. **Python 3.12** (tested with 3.12.16). From the project root:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. **FFmpeg** (provides `ffmpeg` and `ffprobe`): `brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Debian/Ubuntu.
3. **Whisper models.** The engine never downloads a model on its own; a missing model raises `ModelLoadError`.
   Download once, deliberately (stored in `~/.cache/whisper`, never in the repository):
   ```bash
   python -c "import whisper; whisper.load_model('turbo')"      # ~1.6 GB, the default
   python -c "import whisper; whisper.load_model('large-v3')"   # ~3.1 GB, optional alternative
   ```
4. **Device.** `device=auto` uses Apple Silicon MPS when available and falls back to CPU if loading or
   transcription fails there; every fallback is recorded in the transcript (`asr.fallbacks`). Other machines use the CPU
   (slower). Precision is always FP32. On MPS, Whisper's word-timestamp step is patched to run its last step on the CPU
   (`benchmark_models.enable_mps_word_timestamps`), which is why `openai-whisper` is pinned.
5. **Speaker identification (optional).** SpeechBrain ECAPA, in a separate environment:
   [`SPEAKER_IDENTIFICATION_SETUP.md`](SPEAKER_IDENTIFICATION_SETUP.md). Without it the clinician chooses each speaker.

## Run

The team app (Streamlit). The transcript page is this module's screen (`ui/review_screen.py`):

```bash
RAFIQ_DEMO=1 streamlit run app.py      # Person 2/3 modules stay on the demo stubs
```

Record, upload or pick a demo recording, then review each segment, approve the transcript, and continue to
"Medical note" in the sidebar. Encounters are stored in `$RAFIQ_AUDIO_ROOT/encounters/` (default
`data/sample_audio/encounters/`, git-ignored). The audit log is `$RAFIQ_AUDIT_DB` (default `data/audit.db`).

Command line (raw transcription, no review; never handed to the orchestrator):

```bash
python transcription/transcribe.py --audio data/sample_audio/visit_002/full_visit.wav \
    --encounter-id visit_002_cli --data-classification synthetic --consent-confirmed --guardrails --out /tmp/visit_002.json
```

Previous standalone Gradio app (temporary backup, not part of the team app): `python ui/transcription_app.py`.

## Patient consent (local, prototype)

- The recorder and the uploader appear only after the clinician confirms the notice (Arabic, Hebrew, English; never pre-ticked).
  The confirmation creates the encounter and writes `consent.json` next to its audio: encounter, time, recorder label, notice
  version and language, source, SHA-256 of the recording, status and history. Audit events: `consent_recorded`,
  `consent_superseded`, `consent_withdrawn` (codes only).
- It is the clinician's statement. It is **not** a signature, a verified identity or a legally sufficient medical consent.
- One consent = one encounter, one browser session, one source, one recording. Discarding the recording, changing the source or
  starting a new encounter needs a new confirmation. `consent.require()` re-reads the file in every backend step.
- Withdrawal stops processing, review, approval and hand-off. A Whisper call that is already running can not be interrupted; its
  result is discarded. A transcript that was already handed over stays with the orchestrator. Nothing is deleted: retention is a
  team decision.
- `WhisperEngine` itself and the evaluation scripts (public synthetic files) do not ask for consent; their output can not enter
  review or hand-off.

## Audio intake

Formats: WAV, MP3, M4A, WebM, OGG, FLAC, recognized by content. Up to 200 MB and **10 minutes (600 s)** of **decoded** audio; longer recordings are refused with a clear message, never shortened. The original is
kept unchanged and read-only; Whisper, playback and timestamps use `audio_16k.wav` (16 kHz, mono, 16-bit PCM). No noise reduction,
silence removal or gain.

| Damage | Detected by | Not detectable |
|---|---|---|
| WAV cut or wrong sizes | header size against the file | streaming WAV (no size) that was cut; changed samples |
| MP3 | stated length, decoder errors | cut MP3 without a length header |
| M4A, FLAC | stated length, decoder errors | |
| WebM | stated length; "ended prematurely" for live recordings | |
| OGG | missing end-of-stream mark, decoder errors | |

Where the length can not be checked the review screen says so.

**Non-speech.** Whisper turns noise into fluent text ("اشتركوا في القناة") with word probabilities above 0.9, so its scores do not
help. Steady noise, tones and near-silence are refused before Whisper. Segments without a measured voice become a required item:
the clinician confirms the words or marks the segment as not speech, which leaves it out of the hand-off. Whispered speech has no
pitch and is flagged too; it is never rejected.

## Segmentation, times and confidence

- **Modes.** `sentence` (default for new encounters) or `whisper` (fallback: one review segment per Whisper segment), set with
  `RAFIQ_SEGMENTATION`. In sentence mode, pieces of one sentence are joined and
  segments with several sentences are split, only where wording, punctuation or a pause between words shows it. Without
  evidence Whisper's boundary stays. The mode applies to new transcriptions; existing transcripts and their ids never change.
- **Evidence.** Words, `asr.raw_text` and the original segments (`segmentation.whisper_segments`) are kept, every unit names
  its Whisper words (`segments[].source`), and validation fails if a word is lost, repeated or reordered. A unit is not a
  speaker turn.
- **Times.** First and last word of the unit. Without usable word times: the original segment bounds, and the segment is not
  split. Unusable word times are kept in `unusable_words` and used for nothing.
- **Confidence.** `mean_word_probability` = arithmetic mean of Whisper's word probabilities, `min_word_probability` = the lowest;
  both `null` if any word has none. They are decoder scores, not calibrated probabilities that the text is correct. The window
  signals (`avg_logprob`, `no_speech_prob`, `compression_ratio`, `temperature`) can not be recomputed for a unit, so a joined
  unit carries the worst value of its sources. Confidence describes `original_text`: an edit never changes it, and the team
  contract omits it for edited text and when Whisper gave none.

## Tests

```bash
python -m pytest                                    # everything, including real Whisper runs (~1-2 min on M-series)
RAFIQ_SKIP_INTEGRATION=1 python -m pytest           # skip the real Whisper tests
```

Real Whisper tests are skipped automatically when the Turbo model is not in `~/.cache/whisper`.

Browser checks of the team app (Node 22 or newer, Google Chrome; real Whisper):

```bash
RAFIQ_DEMO=1 RAFIQ_AUDIT_DB=/tmp/rafiq_ui/audit.db RAFIQ_AUDIO_ROOT=/tmp/rafiq_ui/audio \
  streamlit run app.py --server.headless true --server.port 8517 &
node tests/ui_audit/audit_streamlit.mjs --url http://127.0.0.1:8517/ --out /tmp/rafiq_ui/shots --flow demo --size 1280x720
# flows: consent, micerror, demo, edit (add --audio-root /tmp/rafiq_ui/audio), upload, mic (simulated microphone), lang, isolation; --chrome <path> if Chrome is elsewhere
```

## Demo data

The "Demo recording" list is built from `data/sample_audio` each time (`sample_recordings.py`): every folder with a
`full_visit.wav` of at most 600 s whose origin is stated (computer-generated voices, or a role-played consultation).
Clips of single turns, excerpts, duplicates, damaged files and recordings that do not say what they are stay out.
To add one, put it in its own folder with a `metadata.json` (`language`, `data_type` or `audio_status`, `topic`,
`audio.sha256`); translated titles are optional (`sample_recordings.json`). The folders are local and ignored by git.

`data/sample_audio/visit_001/` and `visit_002/` are synthetic Arabic doctor-patient conversations (text-to-speech,
no real patient). Each has the clips, the merged `full_visit.wav`, `ground_truth.txt`, `critical_terms.json` and stored
Whisper outputs. The visit_002 ground truth is still **pending manual audio verification** (see its `metadata.json`).
`data/transcripts/visit_002/` holds the stored transcript and its guardrail warnings, used by the tests.

## Safety rules (enforced in Python, not only in the UI)

- The ASR text is never changed automatically; `original_text` is kept, and an edit sets `corrected = true`.
- Negation, uncertainty and questions have a scope (`guardrails.negation_scope`): "ما عندي ضغط وباخد وارفارين" negates
  hypertension only. When the wording allows two readings the polarity is `uncertain` with a reason, and the clinician decides.
- Confirming a warning confirms the wording. The hand-off exports polarity only under `confirmed_findings[].inferred` with
  `clinically_verified: false`.
- Warnings are never resolved automatically. Mandatory and critical warnings block approval until the reviewer decides.
- The medical guardrails follow the **current** text. After every saved edit, accepted suggestion or reset they run again
  on that segment and its neighbours (`guardrails.refresh_after_edit`): new findings are added as open, findings that are
  no longer true leave the active warnings (a full copy stays in `review_log` as `warning_superseded`), and a decision is
  kept only if the clause it is about did not change. An edit never resolves a warning. A failed edit changes nothing.
- Whisper's words, timestamps, probabilities and confidence never change. A warning on typed words has no word timestamps
  (`details.token_basis = "edited_text"`, segment bounds, empty `word_indices`) and no ASR confidence.
- "Verified without changes" is recorded as `text_status: confirmed_as_transcribed`; `corrected` stays `false`.
- An approval is bound to its content (`approval.checks.content_sha256`). A text with medical content that was never
  analyzed cannot be approved or handed off.
- Approval needs a reviewer label and an explicit attestation. The approved transcript is re-validated before export.
- Uploaded files are checked by content, not by extension; FFmpeg runs with argument lists, timeouts and a
  file-only protocol whitelist. Audio is served only to the session that owns it.
