"""Run the REAL Rafiq app (api.main + frontend/dist) for the browser tests, with two local stand-ins:

* tests/smtp_sink.py      receives the verification / reset emails over real SMTP and writes them to --outbox
* tests/oidc_provider.py  an OpenID Connect provider with an account-chooser page, in place of Google's endpoints

Everything else is the production code path: accounts, sessions, CSRF, the Google code exchange and RS256 ID-token
verification, clinical-access gate, Whisper, review, orchestrator, audit. Test use only; never for real doctors.

    .venv-diarization/bin/python -m tests.e2e_react.serve_auth --port 8010 --outbox /tmp/x/outbox \
        --app-db /tmp/x/app.db --audit-db /tmp/x/audit.db
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "transcription"), str(ROOT)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--outbox", type=Path, required=True)
    ap.add_argument("--app-db", type=Path, required=True)
    ap.add_argument("--audit-db", type=Path, required=True)
    ap.add_argument("--clinical-approval", choices=("policy", "required", "off"), default="policy",
                    help="policy: what api/main.py decides for the address (127.0.0.1: not required)")
    a = ap.parse_args()
    os.environ["RAFIQ_APP_DB"] = str(a.app_db)
    os.environ["RAFIQ_AUDIT_DB"] = str(a.audit_db)

    import uvicorn

    from api import main as api_main
    from api.mailer import Mailer, SmtpConfig
    from api.store import Store
    from tests.oidc_provider import LocalOidcProvider
    from tests.smtp_sink import SmtpSink

    public = f"http://127.0.0.1:{a.port}"
    sink = SmtpSink(0, a.outbox).start()
    idp = LocalOidcProvider().start()
    services = api_main.Services(
        store=Store(a.app_db),
        mailer=Mailer(SmtpConfig("127.0.0.1", sink.port, "none", None, None, "Rafiq <no-reply@rafiq.test>")),
        google=idp.config(public + "/api/auth/google/callback"), public_url=public,
        clinical_approval=None if a.clinical_approval == "policy" else a.clinical_approval == "required")
    print(f"Rafiq on {public} | SMTP sink 127.0.0.1:{sink.port} -> {a.outbox} | test OpenID provider {idp.issuer}",
          flush=True)
    uvicorn.run(api_main.create_app(services), host="127.0.0.1", port=a.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
