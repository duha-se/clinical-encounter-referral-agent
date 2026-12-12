"""Resolve the three pipeline modules by entry-point contract.

Contract (each owner exposes exactly this function):
* ``transcription.transcribe.transcribe(encounter_id: str, audio_path: Path) -> dict``
* ``documentation_agent.draft_note.draft_note(transcript: dict) -> dict``
* ``services_guide.referral.build_referral(note: dict, transcript: dict) -> dict``

A module that does not exist yet falls back to the synthetic demo only when
``RAFIQ_DEMO=1``; otherwise startup fails loudly. Import errors raised *inside*
an existing module are never swallowed.
"""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from typing import Any, Callable

from core import demo_modules

_ENTRY_POINTS = (
    ("transcriber", "transcription.transcribe", "transcribe", demo_modules.demo_transcribe),
    ("note_drafter", "documentation_agent.draft_note", "draft_note", demo_modules.demo_draft_note),
    ("referral_service", "services_guide.referral", "build_referral", demo_modules.demo_build_referral),
)


class WiringError(RuntimeError):
    """A pipeline module is missing or does not follow the entry-point contract."""


@dataclass(frozen=True)
class Modules:
    transcriber: Callable[..., Any]
    note_drafter: Callable[..., Any]
    referral_service: Callable[..., Any]


def load_modules(*, demo: bool | None = None) -> Modules:
    demo = os.environ.get("RAFIQ_DEMO") == "1" if demo is None else demo
    found: dict[str, Callable[..., Any]] = {}
    for attr, module_name, func_name, fallback in _ENTRY_POINTS:
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name not in (module_name, module_name.split(".")[0]):
                raise
            if not demo:
                raise WiringError(f"{module_name} is not available (set RAFIQ_DEMO=1 for synthetic demo modules)") from exc
            found[attr] = fallback
            continue
        func = getattr(module, func_name, None)
        if not callable(func):
            raise WiringError(f"{module_name}.{func_name} is missing or not callable")
        found[attr] = func
    return Modules(**found)
