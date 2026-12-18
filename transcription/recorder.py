"""Audio intake for new encounters: browser recordings, uploads and demo files.

    ingest(source, encounter)  validate -> preserve original -> preprocess -> verify

* The format is detected from the file CONTENT with ffprobe; extensions are
  never trusted. Accepted containers: WAV, MP3, M4A/MP4 audio, WebM, Ogg
  (Ogg is what some browsers record), FLAC.
* FFmpeg skips damaged or missing parts and still reports success, which would silently drop
  speech. A file is therefore refused as "incomplete" when the loss can be detected:
  less audio decoded than the file declares; decoder errors when the length can not be
  checked; a WAV data size that does not match the file; an Ogg stream without its end
  mark. FLAC has checksums: any decoder error refuses it. WAV files with a streaming header
  (unknown size) are valid.
  NOT detectable: a cut MP3 without a length header, a cut streaming WAV, and changed
  samples inside PCM WAV. Such files carry nothing to check against.
* A longer recording than the limit is refused, also when the file hides its length.
* The decoded audio itself is checked: no audio stream, zero samples, digital
  silence, too short or too long are all rejected with a clear error code.
* FFmpeg/ffprobe only ever receive absolute local paths (never mistaken for an
  option or a protocol) and run with "-protocol_whitelist file".
* The original is copied byte-for-byte into the encounter folder with an
  exclusive create (never overwritten) and its SHA-256 recorded.
* FFmpeg converts it to WAV PCM signed 16-bit, 16 kHz, mono (the format used by
  the whole project). Subprocesses get an argument list (no shell) and a timeout.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import struct
import subprocess
import tempfile
import wave
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

import consent
from encounter import Encounter, utc_now

TARGET_RATE = 16000
# ffprobe format_name -> canonical extension used for the preserved original
ACCEPTED_FORMATS = {
    "wav": "wav",
    "mp3": "mp3",
    "mov,mp4,m4a,3gp,3g2,mj2": "m4a",
    "matroska,webm": "webm",
    "ogg": "ogg",
    "flac": "flac",
}
UPLOAD_EXTENSIONS = tuple(ACCEPTED_FORMATS.values())  # offered by the upload widget; content decides
STRICT_FORMATS = ("flac",)
STRICT_DURATION_TOLERANCE_S = 0.05
DURATION_TOLERANCE_S = 0.15            # encoder padding of lossy formats
MAX_TOOL_OUTPUT = 64 * 1024            # a damaged file can produce endless decoder messages
SOURCES = ("microphone", "upload", "demo")


class AudioValidationError(ValueError):
    """Error with a stable code (for translated UI messages) and a technical detail."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class AudioLimits:
    max_bytes: int = 200 * 1024 * 1024     # 200 MB
    max_duration_s: float = 600.0          # 10 minutes (project requirement); longer recordings are refused, never cut
    min_duration_s: float = 0.5
    silence_peak: int = 0                  # decoded peak <= this -> digital silence
    timeout_s: float = 180.0


DEFAULT_LIMITS = AudioLimits()


@dataclass
class ProbeResult:
    format_name: str
    container: str
    codec: str | None
    duration_s: float | None  # may be unknown for some browser WebM recordings
    channels: int | None
    sample_rate: int | None
    size_bytes: int
    duration_verifiable: bool = False  # the file itself states the length of its audio stream


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    """No shell, no stdin, a timeout, and bounded output (messages go to a file, only the start is read)."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            done = subprocess.run(args, stdout=out, stderr=err, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise AudioValidationError("timeout", f"{args[0]} exceeded {timeout:.0f}s") from exc
        except FileNotFoundError as exc:
            raise AudioValidationError("ffmpeg_missing", f"{args[0]} not found") from exc
        out.seek(0), err.seek(0)
        return subprocess.CompletedProcess(args, done.returncode, out.read(16 * MAX_TOOL_OUTPUT), err.read(MAX_TOOL_OUTPUT))


def _check_file(path: Path, limits: AudioLimits) -> int:
    if not path.is_file():
        raise AudioValidationError("missing", str(path.name))
    size = path.stat().st_size
    if size == 0:
        raise AudioValidationError("empty_file")
    if size > limits.max_bytes:
        raise AudioValidationError("too_large", f"{size} > {limits.max_bytes} bytes")
    return size


def probe(path: str | Path, limits: AudioLimits = DEFAULT_LIMITS) -> ProbeResult:
    """Identify the real container and audio stream from the file content."""
    p = Path(path).resolve()
    size = _check_file(p, limits)
    out = _run(["ffprobe", "-v", "warning", "-protocol_whitelist", "file", "-print_format", "json",
                "-show_format", "-show_streams", "-i", str(p)], timeout=min(limits.timeout_s, 30))
    if out.returncode != 0:
        raise AudioValidationError("unreadable", out.stderr.decode(errors="replace")[:300])
    try:
        info = json.loads(out.stdout or b"{}")
    except json.JSONDecodeError as exc:
        raise AudioValidationError("unreadable", "ffprobe returned invalid output") from exc
    fmt = (info.get("format") or {}).get("format_name", "")
    if fmt not in ACCEPTED_FORMATS:
        raise AudioValidationError("unsupported_format", fmt or "unknown")
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio:
        raise AudioValidationError("no_audio_stream")
    s = audio[0]

    def num(x, cast=float):
        try:
            value = float(x)
        except (TypeError, ValueError):
            return None
        return cast(value) if math.isfinite(value) and value >= 0 else None  # "nan", "inf", negative: not stated

    whole, own = num((info.get("format") or {}).get("duration")), num(s.get("duration"))
    duration = own or whole
    # The length of the whole file says something about the audio only if nothing else is in it.
    stated = bool(own or (whole and len(info.get("streams", [])) == 1))
    if b"Estimating duration from bitrate" in out.stderr:  # MP3 without a length header: a guess, not a statement
        stated = False
    if duration is not None and duration > limits.max_duration_s:
        raise AudioValidationError("too_long", f"{duration:.1f}s > {limits.max_duration_s:.0f}s")
    return ProbeResult(fmt, ACCEPTED_FORMATS[fmt], s.get("codec_name"), duration,
                       num(s.get("channels"), int), num(s.get("sample_rate"), int), size, stated)


def describe(path: str | Path, limits: AudioLimits = DEFAULT_LIMITS) -> dict:
    """Quick, read-only summary for the UI (name is shown, never used as a path)."""
    pr = probe(path, limits)
    return {"format": pr.container, "duration_s": pr.duration_s, "size_bytes": pr.size_bytes}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MIN_FREE_BYTES = 512 * 1024 * 1024    # kept free for the system after storing a recording


def check_disk_space(src: Path, encounter: Encounter, limits: AudioLimits = DEFAULT_LIMITS) -> None:
    """Security audit (2026-12-18): refuse before writing anything when the original copy, the processed WAV and
    the transcripts would not fit (a full disk can corrupt other encounters' files)."""
    need = src.stat().st_size + int(limits.max_duration_s * TARGET_RATE * 2) + MIN_FREE_BYTES
    free = shutil.disk_usage(encounter.root).free
    if free < need:
        raise AudioValidationError("disk_full", f"{free} bytes free, {need} needed")


def preserve_original(src: Path, encounter: Encounter, container: str) -> Path:
    """Byte-for-byte copy with exclusive create: an existing file is never overwritten."""
    dst = encounter.root / f"original.{container}"
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        shutil.copyfileobj(fin, fout, length=1 << 20)
    dst.chmod(0o400)  # read-only from now on
    return dst


def _wav_problem(path: Path) -> str | None:
    """Compare the sizes in a RIFF/WAVE header with the file. None = consistent or not stated (streaming header)."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        if f.read(4) != b"RIFF" or len(f.read(8)) != 8:
            return None  # RF64 and others: left to FFmpeg
        data_seen = False
        while True:
            header = f.read(8)
            if len(header) < 8:
                return None
            name, length = header[:4], struct.unpack("<I", header[4:])[0]
            position = f.tell()
            if data_seen and not (name.strip(b"\0 ").isalnum() and name.isascii()):
                return "audio continues after the declared end of the data"
            if name == b"data":
                if length in (0, 0xFFFFFFFF) or length >= 0x7FFFF000:
                    return None
                if position + length > size + 1:  # + 1: some writers leave out the padding byte
                    return f"{size - position} of {length} bytes of audio are present"
                data_seen = True
            f.seek(position + length + (length & 1))


def _ogg_has_end(path: Path) -> bool:
    """The last page of a finished Ogg stream carries the end-of-stream flag."""
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - 70_000))  # a page has at most 65,307 bytes
        tail = f.read()
    last = tail.rfind(b"OggS")
    return last >= 0 and last + 5 < len(tail) and bool(tail[last + 5] & 4)


def convert_to_wav(src: Path, dst: Path, limits: AudioLimits = DEFAULT_LIMITS, *, strict: bool = False) -> str:
    """FFmpeg -> WAV PCM s16le, 16 kHz, mono. '-n' refuses to overwrite an existing file.
    strict: any decoding error rejects the file (by default FFmpeg skips damaged parts).
    Returns the decoder's error messages (empty for an intact file)."""
    if dst.exists() or Path(dst).is_symlink():
        raise AudioValidationError("conversion_failed", f"{dst.name} already exists")
    src, dst = Path(src).resolve(), Path(dst).resolve()
    out = _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                *(["-xerror"] if strict else []), "-threads", "1", "-protocol_whitelist", "file", "-i", str(src), "-vn", "-map", "0:a:0", "-ac", "1", "-ar", str(TARGET_RATE), "-c:a", "pcm_s16le",
                "-t", str(limits.max_duration_s + 1), "-f", "wav", str(dst)], timeout=limits.timeout_s)
    if out.returncode != 0 or not dst.is_file():
        dst.unlink(missing_ok=True)
        raise AudioValidationError("unreadable" if strict else "conversion_failed", out.stderr.decode(errors="replace")[:300])
    return out.stderr.decode(errors="replace").strip()


def analyze_wav(path: Path, limits: AudioLimits = DEFAULT_LIMITS) -> dict:
    """Verify the decoded content (not just headers): samples, duration, level."""
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, TARGET_RATE):
            raise AudioValidationError("conversion_failed", "unexpected output format")
        frames = w.readframes(w.getnframes())
    samples = np.frombuffer(frames, dtype="<i2")
    if samples.size == 0:
        raise AudioValidationError("no_samples")
    duration = samples.size / TARGET_RATE
    peak = int(np.abs(samples.astype(np.int32)).max())
    if peak <= limits.silence_peak:
        raise AudioValidationError("silent", "decoded audio contains only digital silence")
    if duration > limits.max_duration_s:
        raise AudioValidationError("too_long", f"more than {limits.max_duration_s:.0f}s of audio")
    if duration < limits.min_duration_s:
        raise AudioValidationError("too_short", f"{duration:.2f}s < {limits.min_duration_s}s")
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    return {"samples": int(samples.size), "duration_s": round(duration, 3), "peak": peak,
            "rms_dbfs": round(20 * np.log10(max(rms, 1e-9) / 32768), 1),
            "very_quiet": rms < 32768 * 10 ** (-50 / 20)}


def _check_complete(pr: ProbeResult, original: Path, decoded_s: float, errors: str) -> list[str]:
    """Refuse a recording that lost audio; return notes about what could not be checked."""
    if pr.container == "ogg" and not _ogg_has_end(original):
        raise AudioValidationError("incomplete", "the Ogg stream has no end mark")
    if pr.duration_verifiable:
        missing = pr.duration_s - decoded_s
        if missing > (STRICT_DURATION_TOLERANCE_S if pr.container in STRICT_FORMATS else DURATION_TOLERANCE_S):
            raise AudioValidationError("unreadable" if pr.container in STRICT_FORMATS else "incomplete",
                                       f"decoded {decoded_s}s of {pr.duration_s:.3f}s")
        return ["decoder_messages"] if errors else []
    if errors:
        raise AudioValidationError("incomplete", errors[:300])
    return ["length_not_verifiable"]


def ingest(source: str | Path, encounter: Encounter, *, source_kind: str, display_name: str | None = None,
           limits: AudioLimits = DEFAULT_LIMITS) -> dict:
    """Validate, preserve and preprocess one recording into `encounter`. Returns metadata.
    Needs the recorded consent of exactly this encounter (consent.ConsentError otherwise)."""
    if source_kind not in SOURCES:
        raise ValueError(f"source_kind must be one of {SOURCES}")
    src = Path(source).resolve()
    consent.require(encounter, source=source_kind)
    pr = probe(src, limits)
    consent.bind_recording(encounter, sha256_file(src))  # a different recording needs a new confirmation
    check_disk_space(src, encounter, limits)
    original = preserve_original(src, encounter, pr.container)
    processed = encounter.processed_audio
    if pr.container == "wav" and (problem := _wav_problem(original)):
        raise AudioValidationError("incomplete", problem)
    errors = convert_to_wav(original, processed, limits, strict=pr.container in STRICT_FORMATS)
    try:
        decoded = analyze_wav(processed, limits)
        notes = _check_complete(pr, original, decoded["duration_s"], errors)
    except AudioValidationError:
        processed.unlink(missing_ok=True)  # never leave an unusable processed file behind
        raise
    meta = {
        "source": source_kind,
        "display_name": (display_name or src.name)[:200],
        "original": {"file": original.name, "sha256": sha256_file(original), **asdict(pr)},
        "processed": {"file": processed.name, "sha256": sha256_file(processed), "format": "wav pcm_s16le 16000 Hz mono",
                      **decoded},
        "notes": notes + (["very_quiet"] if decoded["very_quiet"] else []),
        "ingested_at": utc_now(),
    }
    encounter.update_metadata(audio=meta, status="audio_ready")
    return meta
