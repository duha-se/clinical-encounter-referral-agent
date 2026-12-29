"""HTTP API for the React UI. A thin layer over ``core.orchestrator``: it forwards requests and never decides.

Approval, guardrails and state checks all stay in the orchestrator and the pipeline modules.
"""
