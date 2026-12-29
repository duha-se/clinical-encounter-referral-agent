"""HTTP API for the React application (frontend/). It adds accounts, encounters (visits) and their history around the existing
modules and never re-implements them: transcription, speaker identification, guardrails and the review rules run in
transcription/ (ReviewFlow), every clinical step goes through core.orchestrator.Orchestrator, and every decision is
written to core.audit_log.AuditLog. See api/README.md.
"""
