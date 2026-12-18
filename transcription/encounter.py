"""Encounter folders: one isolated directory per recorded or uploaded visit.

    data/encounters/encounter_<UTC timestamp>_<random hex>/
        original.<ext>                 the recording exactly as received (never modified)
        audio_16k.wav                  processed audio: WAV PCM s16le, 16 kHz, mono
        transcript.json                Whisper transcript (validated)
        transcript_with_warnings.json  + medical guardrail warnings
        metadata.json                  provenance, checksums, processing status
        consent.json                   the clinician's record of the patient's consent (consent.py)
        reviews/                       review drafts, approved transcript, hand-off

Folders are created exclusively (never reused or overwritten). Identifiers are
validated before any path is built from them, so an identifier coming from a
browser can never escape the encounters directory.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENCOUNTERS_ROOT = PROJECT_ROOT / "data" / "encounters"
ENCOUNTER_ID_RE = re.compile(r"^encounter_\d{8}T\d{6}Z_[0-9a-f]{8}$")


class EncounterError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Encounter:
    id: str
    root: Path

    # ------------------------------------------------------------- creation
    @classmethod
    def create(cls, base: str | Path = ENCOUNTERS_ROOT) -> "Encounter":
        base = Path(base)
        base.mkdir(parents=True, exist_ok=True)
        _protect_from_git(base)
        for _ in range(5):
            eid = f"encounter_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{secrets.token_hex(4)}"
            root = base / eid
            try:
                root.mkdir(mode=0o700)  # exclusive: fails if it already exists
            except FileExistsError:
                continue
            enc = cls(eid, root.resolve())
            enc.write_metadata({"encounter_id": eid, "created_at": utc_now(), "status": "created"})
            return enc
        raise EncounterError("Could not allocate a unique encounter identifier")

    @classmethod
    def open(cls, encounter_id: str, base: str | Path = ENCOUNTERS_ROOT) -> "Encounter":
        if not ENCOUNTER_ID_RE.match(encounter_id or ""):
            raise EncounterError("Invalid encounter identifier")
        root = (Path(base) / encounter_id).resolve()
        if root.parent != Path(base).resolve() or not root.is_dir():
            raise EncounterError("Unknown encounter")
        return cls(encounter_id, root)

    # ---------------------------------------------------------------- paths
    @property
    def processed_audio(self) -> Path:
        return self.root / "audio_16k.wav"

    @property
    def transcript(self) -> Path:
        return self.root / "transcript.json"

    @property
    def transcript_with_warnings(self) -> Path:
        return self.root / "transcript_with_warnings.json"

    @property
    def metadata_path(self) -> Path:
        return self.root / "metadata.json"

    @property
    def reviews(self) -> Path:
        return self.root / "reviews"

    def relative(self, path: Path) -> str:
        """`encounters/<id>/<file>`: identifies a file without revealing where the data folder is."""
        return f"{self.root.parent.name}/{self.id}/{path.name}"

    def original_audio(self) -> Path | None:
        found = sorted(self.root.glob("original.*"))
        return found[0] if found else None

    # ------------------------------------------------------------- metadata
    def read_metadata(self) -> dict:
        if not self.metadata_path.is_file():
            return {}
        return json.loads(self.metadata_path.read_text(encoding="utf-8"))

    def write_metadata(self, data: dict) -> None:
        """Atomic write (temp file + rename) so a crash never leaves half a file."""
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".metadata.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.metadata_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def update_metadata(self, **fields) -> dict:
        data = self.read_metadata()
        data.update(fields)
        data["updated_at"] = utc_now()
        self.write_metadata(data)
        return data


def _protect_from_git(base: Path) -> None:
    """Recordings must never be committed: a local .gitignore in the encounters folder."""
    marker = base / ".gitignore"
    if not marker.exists():
        try:
            with open(marker, "x", encoding="utf-8") as f:
                f.write("# Encounter recordings and transcripts are never committed.\n*\n!.gitignore\n")
        except FileExistsError:
            pass
