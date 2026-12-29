"""The sample recordings offered on the "new encounter" screen: complete synthetic or simulated visits found on disk.

Every folder under data/sample_audio that holds a `full_visit.wav` is a candidate; nothing is listed by hand, so a new
visit appears as soon as its folder exists. The folders themselves are local datasets and are not in git. A candidate
is offered only if all of this holds (otherwise it is left out, with a reason in the log):

* its origin is stated: computer-generated voices, or a role-played consultation (human voices, no real patient). The
  statement comes from the folder's metadata.json, or from sample_recordings.json for that exact file (SHA-256). A
  recording that does not say what it is is never offered: it could be a real patient;
* the file is a readable 16-bit WAV that holds all the audio its header announces, is not silent, and matches the
  SHA-256 in its metadata;
* it lasts at most the project limit (recorder.AudioLimits, 600 s), measured from the audio and not from metadata;
* it is a whole visit: the clips of single turns and excerpts cut from another visit are not;
* the same audio was not already found in another folder.

Offering a recording does not weaken anything: consent, the full validation in recorder.py and the review still apply.
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import wave
from dataclasses import dataclass, field
from pathlib import Path

from recorder import AudioLimits

log = logging.getLogger(__name__)
SAMPLE_ROOT = Path(__file__).resolve().parent.parent / "data" / "sample_audio"
KNOWN = Path(__file__).with_name("sample_recordings.json")
FILE_NAME = "full_visit.wav"
LANGUAGES = ("ar", "he", "en")  # also the order of the list
SYNTHETIC, SIMULATED = "synthetic_voice", "simulated_human"
SKIP_FOLDERS = {"turns", "encounters", "excerpts", "source_transcripts"}


@dataclass(frozen=True)
class Sample:
    id: str                    # folder relative to the sample root, "/" separated
    path: Path
    language: str              # ar | he | en
    origin: str                # synthetic_voice | simulated_human
    duration_s: float
    titles: dict = field(default_factory=dict, hash=False)  # UI language -> title
    credit: str | None = None  # dataset to name next to the recording (licence)

    def title(self, lang: str) -> str:
        return self.titles.get(lang) or self.titles.get("") or self.id

    @property
    def clock(self) -> str:
        s = int(self.duration_s)  # whole seconds, cut like the audio player does
        return f"{s // 60}:{s % 60:02d}"


class Unsuitable(ValueError):
    """Why a candidate is not offered (the message is the reason code)."""


@functools.lru_cache(maxsize=256)
def _inspect(path: str, size: int, mtime_ns: int) -> tuple[float, str]:
    """(duration in seconds, SHA-256) of a sound WAV file. Cached until the file changes."""
    h, frames, width, sound = hashlib.sha256(), 0, 2, False
    try:
        with wave.open(path, "rb") as w:
            announced, rate, width = w.getnframes(), w.getframerate(), w.getsampwidth() * w.getnchannels()
            if w.getsampwidth() != 2 or rate <= 0:
                raise Unsuitable("corrupted")
            while block := w.readframes(1 << 18):
                frames += len(block) // width
                sound = sound or any(block)
    except (wave.Error, EOFError, OSError) as exc:
        raise Unsuitable("corrupted") from exc
    if frames != announced or not frames or not sound:
        raise Unsuitable("corrupted")
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return frames / rate, h.hexdigest()


def _origin(meta: dict) -> str | None:
    kind = str(meta.get("data_type") or "").lower()
    if "role-played" in kind and "not a real patient" in kind and "human voices" in kind:
        return SIMULATED
    made = f"{meta.get('audio_status') or ''} {meta.get('recording_source') or ''}".lower()
    if kind.startswith("synthetic") or "synthetic speech generated" in made:
        return SYNTHETIC
    return None


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _sample(folder: Path, root: Path, known: dict, limit_s: float) -> tuple[Sample, str]:
    path, rel = folder / FILE_NAME, folder.relative_to(root).as_posix()
    if path.is_symlink() or not path.is_file():
        raise Unsuitable("not_a_file")
    stat = path.stat()
    duration, digest = _inspect(str(path), stat.st_size, stat.st_mtime_ns)
    meta, entry = _read_json(folder / "metadata.json"), known.get(rel, {})
    if meta.get("source_visit"):
        raise Unsuitable("excerpt")
    audio = meta.get("audio") or meta.get("full_visit") or {}
    if audio.get("sha256") and audio["sha256"] != digest:
        raise Unsuitable("corrupted")
    stated = entry if entry.get("sha256") == digest else {}  # facts about one exact file, never about a folder name
    language = meta.get("language") or stated.get("language")
    origin = _origin(meta) or stated.get("origin")
    if language not in LANGUAGES or origin not in (SYNTHETIC, SIMULATED):
        raise Unsuitable("origin_not_stated")
    if duration > limit_s:
        raise Unsuitable("too_long")
    topic = meta.get("topic") or meta.get("presenting_complaint") or meta.get("scenario") or folder.name
    titles = {"": re.sub(r"\s+", " ", str(topic)).strip()[:60], **(entry.get("titles") or {})}
    source = meta.get("source")
    credit = str(source["dataset"]).split(":")[0] if isinstance(source, dict) and source.get("dataset") else None
    return Sample(rel, path, language, origin, duration, titles, credit), digest


def discover(root: Path = SAMPLE_ROOT, *, limits: AudioLimits = AudioLimits(),
             known: dict | None = None) -> tuple[list[Sample], dict[str, str]]:
    """(recordings to offer, reason per folder left out). Arabic, Hebrew, then English; numbered visits first."""
    root, known = Path(root), _read_json(KNOWN) if known is None else known
    folders = []
    for here, dirs, files in os.walk(root):  # links to other folders are not followed
        dirs[:] = [d for d in dirs if d not in SKIP_FOLDERS and d[0] not in "._"]
        if FILE_NAME in files:
            folders.append(Path(here))
    folders.sort(key=lambda p: (len(p.relative_to(root).parts), p.relative_to(root).as_posix()))
    found, left_out, seen = [], {}, {}
    for folder in folders:
        rel = folder.relative_to(root).as_posix()
        try:
            sample, digest = _sample(folder, root, known, limits.max_duration_s)
            if digest in seen:
                raise Unsuitable("duplicate")
        except (Unsuitable, OSError) as exc:
            left_out[rel] = str(exc) if isinstance(exc, Unsuitable) else "corrupted"
            log.info("sample recording %s not offered: %s", rel, left_out[rel])
            continue
        seen[digest] = rel
        found.append(sample)
    found.sort(key=lambda s: LANGUAGES.index(s.language))  # stable: keeps the folder order inside a language
    return found, left_out
