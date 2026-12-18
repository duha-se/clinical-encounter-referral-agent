# Speaker identification: installation and configuration

Automatic speaker identification (`transcription/diarization.py`) is **optional**. Without it the app, the tests and the
hand-off all work: the review shows "Automatic speaker identification is not available" and the clinician chooses the
speaker of each part. Nothing here is in the shared `requirements.txt`; adding it there is a team decision.

With or without it, the rule is the same: the machine only proposes. The transcript cannot be approved, and the
orchestrator is not called, until the clinician has confirmed the speaker of every spoken part.

## What is needed

| Item | Version | Note |
|---|---|---|
| Python | 3.12 | tested with 3.12.16 on Apple Silicon (macOS) |
| torch | 2.15.0 | the version already used for Whisper; no upgrade |
| speechbrain, torchaudio, scipy, soundfile | 1.1.2, 2.11.1, 1.18.1, 0.14.0 | `transcription/requirements-speaker-identification.txt` |
| Model `speechbrain/spkrec-ecapa-voxceleb` | pinned by SHA-256 | Apache-2.0, about 85 MB, not gated: no account or token |

Not tested: Linux, Windows, and installing these packages directly into the shared `.venv`.

## Install (separate environment, shared `.venv` unchanged)

From the project root, with the normal `.venv` already set up:

```bash
python3.12 -m venv .venv-diarization          # ignored by git (.venv-*/)
# reuse torch, Whisper, Streamlit, ... from the normal environment, read-only
echo "$PWD/.venv/lib/python3.12/site-packages" \
  > .venv-diarization/lib/python3.12/site-packages/zz_shared_venv_readonly.pth
.venv-diarization/bin/python -m pip install -r transcription/requirements-speaker-identification.txt
```

If your normal environment is in another folder, put that folder's `site-packages` path in the `.pth` file. Check that
pip did not install a second torch: `.venv-diarization/bin/python -m pip list --path .venv-diarization/lib/python3.12/site-packages`
must not list `torch`.

Download the model once (the only step that needs the network):

```bash
.venv-diarization/bin/python - <<'PY'
from speechbrain.inference.speaker import EncoderClassifier
from speechbrain.utils.fetching import LocalStrategy
EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb",
                               savedir=".venv-diarization/models/spkrec-ecapa-voxceleb",
                               run_opts={"device": "cpu"}, local_strategy=LocalStrategy.COPY)
PY
```

Check the installation (verifies the file hashes, then loads the model offline):

```bash
PYTHONPATH=transcription .venv-diarization/bin/python -c \
  "import diarization as d; e = d.EcapaEncoder.get(); print('ready', round(e.load_seconds, 1), 's')"
```

## Run

```bash
RAFIQ_DEMO=1 RAFIQ_AUDIT_DB="$PWD/data/encounters/app_audit.db" \
  .venv-diarization/bin/python -m streamlit run app.py \
  --server.address 127.0.0.1 --server.port 8765 --server.fileWatcherType none
```

- Start the app **with this environment's Python**; with the normal one, speakers are chosen by hand.
- `--server.fileWatcherType none`: Streamlit's file watcher otherwise prints tracebacks about SpeechBrain's optional
  modules (harmless, but noisy). Restart the app after changing code.
- `RAFIQ_AUDIT_DB`: the default, `data/audit.db`, is tracked by git, so local use would show up as a change to commit.
  `data/encounters/` is ignored.
- `RAFIQ_DEMO=1` is still needed while the referral module is missing: only missing modules use the demo versions.

| Setting | Default | Meaning |
|---|---|---|
| `RAFIQ_SPEAKER_MODEL_DIR` | `.venv-diarization/models/spkrec-ecapa-voxceleb` in the project | folder of the model files |

The model runs on the CPU, after Whisper: about 3-4 s for a 10-minute recording. Audio never leaves the computer and
the app never downloads anything. Thresholds are in `DiarizationConfig`; do not change them without re-running
`transcription/evaluate_diarization.py`.

## Tests

```bash
.venv/bin/python -m pytest                     # real-model tests are skipped, with the reason
.venv-diarization/bin/python -m pytest         # also the real model and the real Documentation Agent
```

The real-model tests also need the local synthetic recordings, which are not in git; without them they are skipped.

## Problems

The reason is stored under `speakers.reason` in the encounter's metadata.

| Reason | Cause | What to do |
|---|---|---|
| `library_missing` | app started with the wrong Python, or packages not installed | start it with `.venv-diarization/bin/python` |
| `model_missing` | model folder not found or incomplete (links are refused) | download the model, or set `RAFIQ_SPEAKER_MODEL_DIR` |
| `model_changed` | a file differs from `transcription/speaker_model.sha256` | delete the folder and download again; do not edit the hashes |

## Known limits

- Overlapping speech: most of it is not marked. The "second voice" hint works for English only and is advisory.
- Hebrew and most Arabic results come from synthetic voices, not human recordings.
- When the two voices cannot be separated, or the roles are unclear, the clinician decides.

Measurements: `transcription/SPEAKER_IDENTIFICATION_REPORT_AR.md` (Arabic).
