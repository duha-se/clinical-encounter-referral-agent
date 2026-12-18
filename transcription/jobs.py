"""Background transcription jobs for the Streamlit review screen.

Streamlit re-runs the whole screen script on every interaction, so Whisper must
not run inside the script. A job runs once in a daemon thread, keyed by the
encounter id. Starting the same id twice is refused (no duplicate transcription
on reruns or double clicks), and every rerun only *reads* the job's progress.

Whisper itself is serialised by ``pipeline._WHISPER_LOCK`` (one model run per
process); a job that waits for it reports ``waiting=True``.

A job never reports success unless its function returned. A job that is still
running after ``SLOW_AFTER_SECONDS`` is flagged as slow, never as finished: a
Python thread cannot be killed, so the screen tells the doctor and keeps waiting.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

RUNNING, DONE, FAILED = "running", "done", "failed"
SLOW_AFTER_SECONDS = 600.0
MAX_FINISHED_JOBS = 200
# Security audit (2026-12-18): Whisper is serialised, but every waiting job has already stored its recording and
# runs FFmpeg before the lock. Without a limit, many sessions could queue jobs without bound (CPU, disk).
MAX_ACTIVE_JOBS = 3


class DuplicateJob(RuntimeError):
    """A job with this id already exists."""


class Busy(RuntimeError):
    """MAX_ACTIVE_JOBS jobs are running or waiting: refuse instead of queueing without limit."""


@dataclass
class Job:
    id: str
    status: str = RUNNING
    stage: str | None = None
    step: int = 0
    waiting: bool = False
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    result: Any = None
    error: BaseException | None = None

    @property
    def elapsed(self) -> float:
        return (self.finished or time.monotonic()) - self.started

    @property
    def slow(self) -> bool:
        return self.status == RUNNING and self.elapsed > SLOW_AFTER_SECONDS


Progress = Callable[[str, dict], None]


class JobRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}

    def submit(self, job_id: str, fn: Callable[[Progress], Any]) -> Job:
        with self._lock:
            if job_id in self._jobs:
                raise DuplicateJob(job_id)
            if sum(j.status == RUNNING for j in self._jobs.values()) >= MAX_ACTIVE_JOBS:
                raise Busy(f"{MAX_ACTIVE_JOBS} transcriptions are already running or waiting")
            self._prune()
            job = self._jobs[job_id] = Job(job_id)

        def progress(stage: str, info: dict) -> None:
            job.stage, job.step = stage, int(info.get("step", job.step))
            job.waiting = bool(info.get("waiting", False))

        def run() -> None:
            try:
                job.result = fn(progress)
                job.status = DONE
            except BaseException as exc:  # recorded for the screen; never swallowed silently
                job.error, job.status = exc, FAILED
            finally:
                job.finished = time.monotonic()

        threading.Thread(target=run, name=f"transcription-{job_id}", daemon=True).start()
        return job

    def get(self, job_id: str | None) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id) if job_id else None

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.status != RUNNING]
        for j in sorted(finished, key=lambda j: j.finished or 0)[:max(0, len(finished) - MAX_FINISHED_JOBS)]:
            del self._jobs[j.id]


JOBS = JobRegistry()
