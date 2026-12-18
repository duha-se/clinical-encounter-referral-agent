"""Clinician review of Rafiq transcripts (framework-independent business logic).

    audio      read-only original recording + exact segment extraction
    session    review state, corrections, warning resolution, progress
    approval   explicit approval gate
    export     reviewed / approved transcript and documentation hand-off export

The Gradio app in ui/transcription_app.py only calls these modules.
"""

from .approval import ApprovalError, approval_blockers, approve
from .audio import AudioError, AudioSource
from .export import build_documentation_input, export_approved, export_review
from .session import ReviewError, ReviewSession, check_reviewer

__all__ = ["ApprovalError", "AudioError", "AudioSource", "ReviewError", "ReviewSession", "approval_blockers",
           "approve", "build_documentation_input", "check_reviewer", "export_approved", "export_review"]
