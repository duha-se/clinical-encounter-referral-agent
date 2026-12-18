"""Build one project visit folder from a PriMock57 consultation (CC BY 4.0, Babylon Health).

    python transcription/prepare_primock.py --repo <primock57 clone> --audio <folder with the two LFS .wav files> \
        --consultation day5_consultation08 --visit visit_004 --topic respiratory

PriMock57 stores the doctor and the patient in two time-synchronised channels and one TextGrid per channel.
This script, without changing what was said:
  * mixes the two channels on their common timeline exactly like the dataset's own scripts/mix_audio.sh
    (`sox -m`: each input scaled by 1/2, then summed; the shorter channel is padded with silence). Overlapping speech
    stays overlapped. No noise removal, no silence removal, no enhancement. Output: 16 kHz mono PCM 16-bit.
  * keeps the original TextGrids unchanged (source_transcripts/).
  * writes reference_utterances.json (start, end, speaker, original text, evaluation text) and ground_truth.txt:
    one utterance per line in time order, no speaker labels, no timestamps, with these rules:
      <UNSURE>words</UNSURE>  -> words kept (counted; the transcriber was unsure)
      <UNIN/>, <INAUDIBLE_SPEECH/> and any other empty tag -> removed (no reference words exist for that audio)
      original spelling, capitalisation and punctuation kept (normalisation happens in the evaluator)
  * writes metadata.json (provenance, licence, attribution, changes, checks).
It refuses to write into an existing visit folder. critical_terms.json is written by hand, separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import wave
from datetime import date
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_ROOT = PROJECT_ROOT / "data" / "sample_audio"
SR = 16000
_INTERVAL = re.compile(r'xmin = ([\d.]+)\s*\n\s*xmax = ([\d.]+)\s*\n\s*text = "((?:[^"]|"")*)"', re.S)
_UNSURE = re.compile(r"<UNSURE>(.*?)</UNSURE>", re.S)
_EMPTY_TAG = re.compile(r"<[A-Za-z_]+/>")
SOURCE = {
    "dataset": "PriMock57: A Dataset Of Primary Care Mock Consultations",
    "repository": "https://github.com/babylonhealth/primock57",
    "paper": "https://aclanthology.org/2022.acl-short.65/",
    "creators": "Alex Papadopoulos Korfiatis, Francesco Moramarco, Radmila Sarac, Aleksandar Savkov (Babylon Health)",
    "license": "Creative Commons Attribution 4.0 International (CC BY 4.0), https://creativecommons.org/licenses/by/4.0/",
    "citation": "Papadopoulos Korfiatis A., Moramarco F., Sarac R., Savkov A. PriMock57: A Dataset Of Primary Care "
                "Mock Consultations. Proceedings of ACL 2022 (short papers).",
}


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SR):
            raise ValueError(f"{path.name}: expected 16 kHz mono 16-bit, got "
                             f"{w.getframerate()} Hz, {w.getnchannels()} ch, {8 * w.getsampwidth()} bit")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


def decode_check(path: Path) -> str:
    """Full decode with FFmpeg: returns its error output ('' = clean)."""
    p = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-f", "null", "-"],
                       capture_output=True, text=True)
    return p.stderr.strip()


def mix(doctor: np.ndarray, patient: np.ndarray) -> np.ndarray:
    n = max(len(doctor), len(patient))
    a = np.zeros(n, dtype=np.int32); a[:len(doctor)] = doctor
    b = np.zeros(n, dtype=np.int32); b[:len(patient)] = patient
    return np.round((a + b) / 2).astype("<i2")  # sox -m default: -v 1/2 on each input; cannot clip


def parse_textgrid(path: Path) -> tuple[float, list[dict]]:
    raw = path.read_text(encoding="utf-8")
    xmax = float(re.search(r"xmax = ([\d.]+)", raw).group(1))
    return xmax, [{"start": float(a), "end": float(b), "text": t.replace('""', '"').strip()}
                  for a, b, t in _INTERVAL.findall(raw)]


def evaluation_text(text: str) -> tuple[str, int, int]:
    """(text for the reference, words inside <UNSURE>, number of removed non-speech tags)."""
    unsure = sum(len(m.split()) for m in _UNSURE.findall(text))
    removed = len(_EMPTY_TAG.findall(text))
    t = _UNSURE.sub(lambda m: m.group(1), text)
    t = _EMPTY_TAG.sub(" ", t)
    t = re.sub(r"\s+([,.?!;:])", r"\1", " ".join(t.split()))
    t = re.sub(r"^[,.;:]\s*", "", t)
    return t, unsure, removed


def build(repo: Path, audio: Path, consultation: str, visit: str, topic: str) -> dict:
    out = AUDIO_ROOT / visit
    if out.exists():
        raise SystemExit(f"refusing to write: {out} exists")
    files, channels, utterances, tg_end = {}, {}, [], {}
    for ch in ("doctor", "patient"):
        wav = audio / f"{consultation}_{ch}.wav"
        err = decode_check(wav)
        if err:
            raise SystemExit(f"{wav.name}: decoder errors: {err[:300]}")
        channels[ch] = read_wav(wav)
        files[ch] = {"audio": wav.name, "audio_sha256": hashlib.sha256(wav.read_bytes()).hexdigest(),
                     "audio_seconds": round(len(channels[ch]) / SR, 3)}
        tg = repo / "transcripts" / f"{consultation}_{ch}.TextGrid"
        tg_end[ch], items = parse_textgrid(tg)
        files[ch].update(textgrid=tg.name, textgrid_sha256=hashlib.sha256(tg.read_bytes()).hexdigest(),
                         textgrid_xmax=round(tg_end[ch], 3))
        utterances += [{**u, "speaker": ch} for u in items if u["text"]]
        if abs(tg_end[ch] - len(channels[ch]) / SR) > 0.05:
            raise SystemExit(f"{ch}: TextGrid length {tg_end[ch]:.3f} s does not match audio {len(channels[ch]) / SR:.3f} s")
    utterances.sort(key=lambda u: (u["start"], u["speaker"]))
    lines, unsure_words, removed_tags, empty_after = [], 0, 0, 0
    for i, u in enumerate(utterances):
        t, uw, rt = evaluation_text(u["text"])
        unsure_words, removed_tags = unsure_words + uw, removed_tags + rt
        u.update(index=i, original_text=u.pop("text"), evaluation_text=t, unsure_words=uw, removed_tags=rt)
        if t:
            lines.append(t)
        else:
            empty_after += 1
    overlaps = sum(1 for a, b in zip(utterances, utterances[1:]) if b["start"] < a["end"] and a["speaker"] != b["speaker"])
    mixed = mix(channels["doctor"], channels["patient"])

    out.mkdir(parents=True)
    (out / "source_transcripts").mkdir()
    for ch in ("doctor", "patient"):
        shutil.copy2(repo / "transcripts" / files[ch]["textgrid"], out / "source_transcripts" / files[ch]["textgrid"])
    with wave.open(str(out / "full_visit.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(mixed.tobytes())
    (out / "ground_truth.txt").write_text("\n".join(lines), encoding="utf-8")
    (out / "reference_utterances.json").write_text(json.dumps(utterances, ensure_ascii=False, indent=1) + "\n",
                                                   encoding="utf-8")
    note = json.loads((repo / "notes" / f"{consultation}.json").read_text(encoding="utf-8"))
    words = sum(len(x.split()) for x in lines)
    meta = {
        "visit": visit, "language": "en", "dialect": "British English (speakers' accents not documented)",
        "scenario_topic": topic, "presenting_complaint": note.get("presenting_complaint"),
        "data_classification": "synthetic",
        "data_type": "Mock (role-played) primary-care consultation: Babylon clinicians as doctors, Babylon employees "
                     "acting as patients from case cards. Not a real patient. Human voices (not TTS).",
        "created": date.today().isoformat(),
        "source": {**SOURCE, "consultation_id": consultation, "repository_commit": None, "files": files},
        "changes_made": [
            "Doctor and patient channels mixed into one mono track on their common timeline (equivalent to the "
            "dataset's scripts/mix_audio.sh, sox -m: each channel x 1/2, summed).",
            "Reference text built from the two original TextGrids (rules in ground_truth.rules).",
            "No other change: no trimming, no noise or silence removal, no enhancement."],
        "redistribution": "Permitted under CC BY 4.0 with attribution, a link to the licence and an indication of the "
                          "changes (this file and data/sample_audio/PRIMOCK57_ATTRIBUTION.md). Whether to publish it in "
                          "the team repository is a team decision; nothing was committed.",
        "audio": {"file": "full_visit.wav", "format": "WAV, PCM signed 16-bit little-endian, 16000 Hz, mono",
                  "duration_seconds": round(len(mixed) / SR, 3), "sha256": hashlib.sha256((out / "full_visit.wav").read_bytes()).hexdigest(),
                  "decode_errors": decode_check(out / "full_visit.wav") or None,
                  "clipped_samples": int(np.sum(np.abs(mixed.astype(np.int32)) >= 32767)),
                  "peak_dbfs": round(20 * np.log10(np.abs(mixed.astype(np.int32)).max() / 32768 + 1e-12), 2)},
        "ground_truth": {
            "file": "ground_truth.txt", "utterance_file": "reference_utterances.json", "original": "source_transcripts/",
            "lines": len(lines), "words": words, "utterances": len(utterances),
            "speaker_utterances": {ch: sum(u["speaker"] == ch for u in utterances) for ch in ("doctor", "patient")},
            "rules": ["one utterance per line, ordered by start time (both speakers), no speaker labels, no timestamps",
                      "<UNSURE>…</UNSURE>: words kept", "<UNIN/>, <INAUDIBLE_SPEECH/>: removed",
                      "spelling, case and punctuation as transcribed"],
            "unsure_words": unsure_words, "removed_nonspeech_tags": removed_tags,
            "utterances_empty_after_cleaning": empty_after,
            "overlapping_utterance_pairs": overlaps,
            "source": "Manual utterance-level transcription by the dataset authors (PriMock57).",
            "status": "HUMAN TRANSCRIPT FROM THE DATASET - not re-verified by listening in this project",
            "known_limits": ["Words inside <UNSURE> may be wrong.",
                             "Audio under <UNIN/> / <INAUDIBLE_SPEECH/> has no reference words: anything an ASR model "
                             "writes there counts as an insertion.",
                             "With overlapping speech the order of words in a single reference line is a convention."]},
        "critical_terms": {"file": "critical_terms.json", "status": "annotated from the reference before any ASR run"},
        "evaluation_status": "not evaluated yet",
    }
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--audio", required=True, type=Path)
    p.add_argument("--consultation", required=True)
    p.add_argument("--visit", required=True)
    p.add_argument("--topic", required=True)
    p.add_argument("--commit", default=None, help="PriMock57 commit the files come from")
    a = p.parse_args(argv)
    meta = build(a.repo, a.audio, a.consultation, a.visit, a.topic)
    if a.commit:
        path = AUDIO_ROOT / a.visit / "metadata.json"
        meta["source"]["repository_commit"] = a.commit
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: meta[k] for k in ("visit", "audio", "ground_truth")}, ensure_ascii=False, indent=1)[:1500])
    return 0


if __name__ == "__main__":
    sys.exit(main())
