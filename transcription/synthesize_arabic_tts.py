"""Synthetic speech for the long Arabic scenarios (data/sample_audio/arabic_synthetic/<scenario>/).

Engine: macOS `say`, voice "Majed" (ar_001), the only Arabic system voice installed: local, free, no network.
Majed is a Modern Standard Arabic voice reading a Palestinian-dialect script, so pronunciation is NOT natural
dialect (e.g. added case endings); the recordings test transcription of synthetic speech only. Two distinct
speakers come from the one voice with a different pitch / timbre and rate (the same method as the Hebrew TTS,
transcription/synthesize_hebrew_tts.py, whose build() is reused). No voice cloning, no external service.

    python transcription/synthesize_arabic_tts.py --scenario ar_long_01 --target-seconds 570
    python transcription/synthesize_arabic_tts.py --scenario ar_long_02
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import synthesize_hebrew_tts as tts  # noqa: E402

AR_ROOT = tts.PROJECT_ROOT / "data" / "sample_audio" / "arabic_synthetic"
VOICE = "Majed"
# chosen after a probe of 8 dialect sentences x 3 profiles (scratch, Whisper round trip used only to check
# intelligibility, never as a reference): m1/m2 male, f1 a raised pitch used as the female speaker
PROFILES = {
    "m1": {"voice": VOICE, "rate": 175, "pitch": 1.00},
    "m2": {"voice": VOICE, "rate": 165, "pitch": 0.90},
    "f1": {"voice": VOICE, "rate": 170, "pitch": 1.28},
}


def roles() -> dict:
    out = {}
    for meta in AR_ROOT.glob("*/metadata.json"):
        m = json.loads(meta.read_text(encoding="utf-8"))
        out[m["scenario"]] = m["voice_roles"]
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenario", required=True)
    p.add_argument("--target-seconds", type=float)
    p.add_argument("--seed", type=int, default=None)
    a = p.parse_args(argv)
    r = roles()
    if a.scenario not in r:
        p.error(f"unknown scenario; known: {sorted(r)}")
    seed = a.seed if a.seed is not None else 100 + int(a.scenario[-2:])
    out = tts.build(a.scenario, a.target_seconds, seed, root=AR_ROOT, roles=r, profiles=PROFILES,
                    spoken_fn=lambda text: text, voice=VOICE, spoken_forms={})
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
