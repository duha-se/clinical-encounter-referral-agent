"""SYNTHETIC Hebrew audio for the Hebrew scenarios, with the local macOS speech synthesizer (`say`).

Engine: macOS `say`, Hebrew voice "Carmit" (the only Hebrew system voice installed; local, free, no network).
Two distinguishable speakers come from the same voice with a different pitch / timbre (ffmpeg asetrate + atempo,
tempo kept) and speaking rate. No voice cloning, no external service.

Per scenario folder (data/sample_audio/hebrew_synthetic/<scenario>):
  turns/NNN_<speaker>.wav   one file per turn (16 kHz mono 16-bit), as for the recorded Arabic visits
  full_visit.wav            the turns joined with pauses (16 kHz mono 16-bit)
  reference_utterances.json turn, speaker, voice profile, text, start / end of the speech in full_visit.wav
  tts_manifest.json         engine, voice, settings, seed, checks and sha256 of every file
  metadata.json             updated: audio facts and how it was made (the script text is not touched)
The reference text is the script that was given to the synthesizer, turn by turn; Whisper is never used for it.
Refuses to run when full_visit.wav already exists.

    python transcription/synthesize_hebrew_tts.py --scenario scenario_01
    python transcription/synthesize_hebrew_tts.py --scenario scenario_05 --target-seconds 570
    python transcription/synthesize_hebrew_tts.py --probe --out <dir>     # pronunciation probe clips only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HE_ROOT = PROJECT_ROOT / "data" / "sample_audio" / "hebrew_synthetic"
SR = 16000
VOICE = "Carmit"
LIMIT_S = 600.0

# pitch factor < 1 = lower voice (and timbre); rate = `say` words per minute
PROFILES = {
    "female_a": {"voice": VOICE, "rate": 175, "pitch": 1.00},
    "female_b": {"voice": VOICE, "rate": 160, "pitch": 1.10},
    "male_a": {"voice": VOICE, "rate": 172, "pitch": 0.80},
    "male_b": {"voice": VOICE, "rate": 158, "pitch": 0.88},
}
ROLES = {  # speaker role -> profile, per scenario (genders from the scripts' verb forms)
    "scenario_01": {"doctor": "male_a", "patient": "male_b"},
    "scenario_02": {"doctor": "male_a", "parent": "female_a"},
    "scenario_03": {"doctor": "female_a", "patient": "female_b"},
    "scenario_04": {"doctor": "male_a", "patient": "male_b"},
    "scenario_05": {"doctor": "female_a", "patient": "male_b"},
}
PROBE = ["אמלודיפין", "אטורבסטטין", "רמיפריל", "מטפורמין", "אמפגליפלוזין", "ג׳רדיאנס", "אמוקסיצילין", "אוגמנטין",
         "דוקסיציקלין", "לורטדין", "פרדניזון", "פניסטיל", "אפיקסבן", "אליקוויס", "ביסופרולול", "אספירין", "אקמולי",
         "נורופן", "אדוויל", "וולטרן", "קומדין", "אק״ג", "מד״א", "המוגלובין מסוכרר", "פרפור פרוזדורים",
         "מאה חמישים ושתיים על תשעים ושש", "שלושים ותשע נקודה ארבע", "שמונה מאות שבעים וחמישה מיליגרם",
         "שתיים וחצי מיליגרם פעם ביום", "אחד עשר מיליליטר פעמיים ביום", "לא היה לי קוצר נשימה", "סחרחורת לא",
         "אין לי אלרגיות לתרופות", "לאבא שלו יש אלרגיה לפניצילין"]


# Carmit does not read Hebrew abbreviations written with gershayim (it skips them: near-silence in the probe).
# Only the text handed to the synthesizer uses the spoken form; the reference keeps the written form.
SPOKEN_FORMS = {"אק״ג": "אק גה", "מד״א": "מדא"}


def spoken(text: str) -> str:
    for written, said in SPOKEN_FORMS.items():
        text = text.replace(written, said)
    return text


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def synth(text: str, profile: dict, tmp: Path) -> np.ndarray:
    """One utterance -> float32 16 kHz mono."""
    txt, aiff, wav = tmp / "u.txt", tmp / "u_say.wav", tmp / "u.wav"  # say: LEI16 needs a WAV container
    txt.write_text(text, encoding="utf-8")
    subprocess.run(["say", "-v", profile["voice"], "-r", str(profile["rate"]), "-f", str(txt), "-o", str(aiff),
                    "--data-format=LEI16@22050"], check=True, capture_output=True)
    p = profile["pitch"]
    af = (f"asetrate={22050 * p:.0f},aresample=22050,atempo={1 / p:.6f}," if p != 1.0 else "") + f"aresample={SR}"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(aiff), "-af", af, "-ac", "1", "-ar", str(SR),
                    "-sample_fmt", "s16", str(wav)], check=True)
    with wave.open(str(wav), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768


def trim(x: np.ndarray, thr_db: float = -45.0, pad_s: float = 0.03) -> np.ndarray:
    frame = int(0.01 * SR)
    n = len(x) // frame
    rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-12)
    on = np.where(20 * np.log10(rms) > thr_db)[0]
    if len(on) == 0:
        return x[:0]
    a, b = max(0, on[0] * frame - int(pad_s * SR)), min(len(x), (on[-1] + 1) * frame + int(pad_s * SR))
    return x[a:b]


def level(x: np.ndarray, target_db: float = -20.0) -> np.ndarray:
    rms = np.sqrt(np.mean(x ** 2) + 1e-12)
    return x * (10 ** (target_db / 20) / rms)


def write_wav(path: Path, x: np.ndarray) -> None:
    y = np.clip(np.round(x * 32767), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(y.tobytes())


def pauses(turns: list[dict], seed: int) -> list[float]:
    """Gap BEFORE each turn: longer when the speaker changes, a little longer after a question."""
    rng = random.Random(seed)
    out = [0.6]  # lead-in
    for prev, cur in zip(turns, turns[1:]):
        g = rng.uniform(0.35, 0.85) if prev["speaker"] != cur["speaker"] else rng.uniform(0.25, 0.45)
        if prev["text"].rstrip().endswith("?"):
            g += 0.2
        out.append(g)
    return out


def probe(out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=False)
    rows = []
    with tempfile.TemporaryDirectory() as t:
        for name in ("female_a", "male_a", "male_b", "female_b"):
            clips = []
            for i, text in enumerate(PROBE):
                x = level(trim(synth(text, PROFILES[name], Path(t))))
                write_wav(out_dir / f"{name}_{i:02d}.wav", x)
                rows.append({"profile": name, "item": i, "text": text, "seconds": round(len(x) / SR, 2)})
                clips += [x, np.zeros(int(0.8 * SR), np.float32)]
            write_wav(out_dir / f"{name}_all.wav", np.concatenate(clips) * 0.9 / max(1e-9, np.max(np.abs(np.concatenate(clips)))))
    (out_dir / "probe.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(rows)} probe clips in {out_dir}")
    return 0


def build(scenario: str, target: float | None, seed: int, *, root: Path = HE_ROOT, roles: dict | None = None,
          profiles: dict | None = None, spoken_fn=None, voice: str = VOICE, spoken_forms: dict | None = None) -> dict:
    """Synthesize one scenario. The keyword arguments let another language reuse this (synthesize_arabic_tts.py);
    their defaults are the Hebrew settings."""
    roles = (roles or ROLES)[scenario]
    profiles = profiles or PROFILES
    spoken_fn = spoken_fn or spoken
    spoken_forms = SPOKEN_FORMS if spoken_forms is None else spoken_forms
    folder = root / scenario
    if (folder / "full_visit.wav").exists():
        raise SystemExit(f"refusing to overwrite {folder / 'full_visit.wav'}")
    script = json.loads((folder / "script.json").read_text(encoding="utf-8"))
    speech, problems = [], []
    with tempfile.TemporaryDirectory() as t:
        for turn in script:
            x = trim(synth(spoken_fn(turn["text"]), profiles[roles[turn["speaker"]]], Path(t)))
            if len(x) < 0.2 * SR:
                problems.append(f"turn {turn['turn']}: no or too little speech ({len(x) / SR:.2f}s)")
            speech.append(level(x))
    # speaking-rate outliers would show skipped or garbled text
    cps = np.array([len(tu["text"]) / max(len(x) / SR, 1e-3) for tu, x in zip(script, speech)])
    med = float(np.median(cps))
    outliers = [{"turn": tu["turn"], "chars_per_s": round(float(c), 1)} for tu, c in zip(script, cps)
                if c > 1.8 * med or c < med / 1.8]
    gaps = pauses(script, seed)
    speech_s, gap_s = sum(len(x) for x in speech) / SR, sum(gaps) + 0.6
    scale = 1.0
    if target:
        scale = (target - speech_s - 0.6) / sum(gaps)
        if not 0.7 <= scale <= 2.6:
            raise SystemExit(f"{scenario}: speech {speech_s:.1f}s; reaching {target}s needs pause scale {scale:.2f} "
                             "(outside 0.7-2.6): change the script length or the speaking rate instead")
        gaps = [g * scale for g in gaps]
    (folder / "turns").mkdir()
    parts, utts, pos = [], [], 0
    for turn, x, g in zip(script, speech, gaps):
        sil = np.zeros(int(round(g * SR)), np.float32)
        parts += [sil, x]
        pos += len(sil)
        utts.append({"turn": turn["turn"], "speaker": turn["speaker"], "voice_profile": roles[turn["speaker"]],
                     "text": turn["text"], **({"tts_text": spoken_fn(turn["text"])} if spoken_fn(turn["text"]) != turn["text"] else {}), "start": round(pos / SR, 3), "end": round((pos + len(x)) / SR, 3)})
        pos += len(x)
        write_wav(folder / "turns" / f"{turn['turn']:03d}_{turn['speaker']}.wav", x * 0.9 / max(1e-9, float(np.max(np.abs(x)))))
    parts.append(np.zeros(int(0.6 * SR), np.float32))
    full = np.concatenate(parts)
    peak = float(np.max(np.abs(full)))
    full = full * (0.89 / peak)  # about -1 dBFS peak, no clipping
    duration = len(full) / SR
    if duration > LIMIT_S:
        raise SystemExit(f"{scenario}: {duration:.1f}s exceeds the {LIMIT_S:.0f}s limit; nothing written to full_visit.wav")
    write_wav(folder / "full_visit.wav", full)
    with wave.open(str(folder / "full_visit.wav"), "rb") as w:
        check = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        real_duration = w.getnframes() / w.getframerate()
    (folder / "reference_utterances.json").write_text(json.dumps(utts, ensure_ascii=False, indent=1), encoding="utf-8")
    say_version = subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True).stdout.strip()
    manifest = {
        "scenario": scenario, "engine": "macOS say (local speech synthesis)", "voice": voice,
        "voice_quality": f"{voice} as installed (compact)", "macos": say_version, "machine": platform.machine(),
        "profiles": {r: {"profile": p, **profiles[p]} for r, p in roles.items()},
        "spoken_forms": spoken_forms, "pitch_method": "ffmpeg asetrate + aresample + atempo (pitch and timbre shifted together, tempo kept)",
        "level": "each turn RMS-normalised to -20 dBFS, whole file peak-scaled to about -1 dBFS",
        "pauses": {"seed": seed, "scale": round(scale, 3), "lead_in_s": 0.6, "tail_s": 0.6,
                   "speaker_change_s": [0.35, 0.85], "same_speaker_s": [0.25, 0.45], "after_question_extra_s": 0.2},
        "speech_seconds": round(speech_s, 2), "duration_seconds": round(real_duration, 3), "limit_seconds": LIMIT_S,
        "checks": {"turns": len(script), "turn_files": len(list((folder / 'turns').glob('*.wav'))),
                   "too_little_speech": problems, "speaking_rate_outliers": outliers,
                   "median_chars_per_s": round(med, 1), "clipped_samples": int(np.sum(np.abs(check.astype(np.int32)) >= 32767)),
                   "within_limit": real_duration <= LIMIT_S},
        "reference": "script.json / ground_truth.txt as given to the synthesizer (not an ASR output)",
        "sha256": {"full_visit.wav": sha(folder / "full_visit.wav"), "script.json": sha(folder / "script.json"),
                   "ground_truth.txt": sha(folder / "ground_truth.txt"),
                   "turns": {p.name: sha(p) for p in sorted((folder / 'turns').glob('*.wav'))}},
    }
    (folder / "tts_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    meta_path = folder / "metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update({
        "audio_status": "synthetic speech generated (TTS), not a human recording",
        "recording_source": f"SYNTHETIC: macOS say, voice {voice}; two speakers from one voice by pitch/rate (see tts_manifest.json)",
        "audio": {"file": "full_visit.wav", "duration_seconds": round(real_duration, 3), "sample_rate_hz": SR,
                  "channels": 1, "bit_depth": 16, "sha256": manifest["sha256"]["full_visit.wav"],
                  "clipped_samples": manifest["checks"]["clipped_samples"]},
        "reference_status": "the script given to the synthesizer, turn by turn (spoken content by construction); "
                            "pronunciation is the synthesizer's and was only spot-checked",
    })
    tmp = meta_path.with_name("metadata.json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, meta_path)
    return {"scenario": scenario, "duration_s": round(real_duration, 2), "speech_s": round(speech_s, 2),
            "pause_scale": round(scale, 3), "problems": problems, "rate_outliers": len(outliers)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenario", choices=sorted(ROLES))
    p.add_argument("--target-seconds", type=float)
    p.add_argument("--seed", type=int, default=None, help="pause seed (default: scenario number)")
    p.add_argument("--probe", action="store_true")
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    if a.probe:
        return probe(a.out)
    if not a.scenario:
        p.error("--scenario or --probe")
    seed = a.seed if a.seed is not None else int(a.scenario[-2:])
    print(json.dumps(build(a.scenario, a.target_seconds, seed), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
