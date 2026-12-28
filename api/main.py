"""FastAPI application for the React frontend.

    .venv-diarization/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --no-access-log

`--no-access-log`: request lines are not needed and could in future carry identifying data. Errors are logged with
their type only. Every route below /api except the sign-in routes needs a session, and every clinical route also
needs clinical access granted by an administrator (signing in alone never grants it). Every route that changes
something needs the X-Rafiq-CSRF header (before sign-in: present; after: equal to the session's token). A doctor only ever sees their own patients and visits; anything else
answers 404, as if it did not exist.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api import visits as v
from api.google import GoogleOidc, OidcError, pkce_pair
from api.mailer import Mailer, SmtpConfig
from api.security import Accounts, AuthError, _sha
from api.store import Store

log = logging.getLogger("rafiq.api")
ROOT = Path(__file__).resolve().parent.parent
COOKIE = "rafiq_session"
OAUTH_COOKIE = "rafiq_oauth"  # binds a Google sign-in to the browser that started it (SameSite=Lax: Google redirects)
OAUTH_SECONDS = 600
MAX_AUDIO_BYTES = 200 * 1024 * 1024  # the recorder's own limit (transcription/recorder.py AudioLimits.max_bytes)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "media-src 'self' blob:; connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'")
Lang = Literal["auto", "ar", "he", "en"]


def public_url_from_env() -> str:
    """RAFIQ_PUBLIC_URL: the address doctors open (scheme://host[:port], no path). Used in emailed links and as the
    Google redirect URI, so it must be exactly the address registered in Google Cloud."""
    raw = (os.environ.get("RAFIQ_PUBLIC_URL") or "http://127.0.0.1:8000").strip().rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?|https?://\[[0-9a-fA-F:]+\](:[0-9]{1,5})?", raw):
        raise ValueError("RAFIQ_PUBLIC_URL must look like https://rafiq.example.org or http://localhost:8000")
    return raw


class Services:
    def __init__(self, *, store: Store | None = None, audit=None, root: Path | None = None, engine_factory=None,
                 mailer: Mailer | None = None, google: GoogleOidc | None | Literal["env"] = "env",
                 public_url: str | None = None):
        self.store = store or Store()
        orch, flow = v.build_services(audit, root=root, engine_factory=engine_factory)
        self.accounts = Accounts(self.store)
        self.audit = flow.audit
        self.visits = v.Visits(self.store, self.audit, orch, flow)
        self.registration_code = os.environ.get("RAFIQ_REGISTRATION_CODE") or None
        self.public_url = (public_url or public_url_from_env()).rstrip("/")
        self.secure_cookie = os.environ.get("RAFIQ_SECURE_COOKIE") == "1" or self.public_url.startswith("https://")
        self.mailer = mailer if mailer is not None else Mailer(SmtpConfig.from_env())
        self.google = GoogleOidc.from_env(self.public_url) if google == "env" else google


# ------------------------------------------------------------ request bodies (sizes capped; extra fields ignored)
class Register(BaseModel):
    full_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    password_confirm: str = Field(min_length=1, max_length=128)
    registration_code: str | None = Field(default=None, max_length=128)


class Login(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class EmailOnly(BaseModel):
    email: str = Field(min_length=1, max_length=254)


class TokenOnly(BaseModel):
    token: str = Field(min_length=1, max_length=100)


class NewPassword(BaseModel):
    token: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128)
    password_confirm: str = Field(min_length=1, max_length=128)


class GoogleStart(BaseModel):
    intent: Literal["login", "link"] = "login"
    password: str | None = Field(default=None, max_length=128)


class NewPatient(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    file_number: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    birth_year: int | None = Field(default=None, ge=1900, le=2100)
    sex: Literal["female", "male", "other"] | None = None
    language: Literal["ar", "he", "en"] = "ar"


class Search(BaseModel):
    query: str = Field(default="", max_length=120)


class NewVisit(BaseModel):
    patient_id: str = Field(min_length=3, max_length=40)
    language: Lang = "auto"


class ConsentBody(BaseModel):
    source: Literal["microphone", "upload", "demo"]


class StartBody(BaseModel):
    sample_id: str | None = Field(default=None, max_length=200)
    language: Lang | None = None


class ReviewBody(BaseModel):
    segment_id: str | None = Field(default=None, max_length=20)
    warning_id: str | None = Field(default=None, max_length=80)
    cluster_id: str | None = Field(default=None, max_length=8)
    role: Literal["doctor", "patient", "unknown"] | None = None
    text: str | None = Field(default=None, max_length=4000)
    verified: bool = False
    index: int = Field(default=0, ge=0, le=10)
    reason: str | None = Field(default=None, max_length=300)


class ApproveBody(BaseModel):
    attested: bool


class StatementEdit(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class Decision(BaseModel):
    decision: Literal["accepted", "rejected", "approved"]


def create_app(services: Services | None = None, *, serve_frontend: bool = True) -> FastAPI:
    app = FastAPI(title="Rafiq API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.services = services

    def svc() -> Services:
        if app.state.services is None:
            app.state.services = Services()
        return app.state.services

    # ------------------------------------------------------------ middleware and errors
    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(v.VisitError)
    async def visit_error(request: Request, exc: v.VisitError):
        return JSONResponse({"error": exc.code, **({"params": exc.params} if exc.params else {})}, status_code=exc.status)

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError):
        status = {"not_signed_in": 401, "csrf": 403, "too_many_attempts": 429, "registration_closed": 403,
                  "clinician_not_approved": 403, "email_unavailable": 503, "google_unavailable": 503,
                  "email_not_verified": 403}.get(exc.code, 400)
        return JSONResponse({"error": exc.code}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse({"error": "invalid_input"}, status_code=422)  # never echo the input back

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        log.error("unhandled %s on %s", type(exc).__name__, request.url.path)  # type only: no patient text
        return JSONResponse({"error": "server_error"}, status_code=500)

    # ------------------------------------------------------------ session
    def account(request: Request) -> dict:
        """Signed in (any account). Changes also need the session's CSRF token."""
        doc, csrf = svc().accounts.session(request.cookies.get(COOKIE))
        if request.method not in SAFE_METHODS and not secrets.compare_digest(
                request.headers.get("x-rafiq-csrf", ""), csrf):
            raise AuthError("csrf")
        return doc

    def doctor(request: Request) -> dict:
        """Signed in AND granted clinical access by an administrator. Signing in alone never grants it."""
        doc = account(request)
        if not doc["clinician_approved"]:
            raise AuthError("clinician_not_approved")
        return doc

    def anonymous(request: Request) -> None:
        """Before a session exists there is no CSRF token, but the custom header is still required: a cross-site
        page can only send it after a CORS preflight, which this API never grants."""
        if not request.headers.get("x-rafiq-csrf"):
            raise AuthError("csrf")

    def lang_of(request: Request) -> str:
        lang = request.headers.get("x-rafiq-lang", "en")
        return lang if lang in v.LANGS else "en"

    def client_of(request: Request) -> str:
        return request.client.host if request.client else "-"

    # ------------------------------------------------------------ accounts
    def set_session(response: Response, token: str) -> None:
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=svc().secure_cookie,
                            max_age=12 * 3600, path="/")

    def mail(kind: str, row: dict, request: Request, link: str) -> None:
        """Send one account email unless this address or client reached its limit (silently: same answer)."""
        if svc().accounts.mail_per_address.hit(f"{kind}:{row['id']}"):
            svc().mailer.send(kind, lang_of(request), row["email"], row["display_name"], link)

    def needs_mail(request: Request) -> None:
        if not svc().mailer.enabled:
            raise AuthError("email_unavailable")
        if not svc().accounts.mail_per_client.hit(client_of(request)):
            raise AuthError("too_many_attempts")

    ACCEPTED = {"status": "check_email"}  # the same answer whether or not the address has an account

    @app.get("/api/auth/config")
    def auth_config():
        return {"registration_code_required": bool(svc().registration_code), "email_enabled": svc().mailer.enabled,
                "google_enabled": svc().google is not None, "public_url": svc().public_url}

    @app.post("/api/auth/register", status_code=202)
    def register(body: Register, request: Request, _: None = Depends(anonymous)):
        code = svc().registration_code
        if code and not secrets.compare_digest(body.registration_code or "", code):
            raise AuthError("registration_closed")
        if not svc().mailer.enabled:  # before anything is stored: an account that could never be confirmed
            raise AuthError("email_unavailable")
        row, created = svc().accounts.register(body.full_name, body.email, body.password, body.password_confirm)
        needs_mail(request)
        if created:
            token = svc().accounts.issue(row["id"], "verify_email")
            mail("verify_email", row, request, f"{svc().public_url}/#/verify/{token}")
        else:  # tell the owner instead of the person at the form
            mail("already_registered", row, request, f"{svc().public_url}/#/forgot")
        return ACCEPTED

    @app.post("/api/auth/resend-verification", status_code=202)
    def resend_verification(body: EmailOnly, request: Request, _: None = Depends(anonymous)):
        needs_mail(request)
        row = svc().accounts.by_email(body.email)
        if row and not row["email_verified_at"]:
            token = svc().accounts.issue(row["id"], "verify_email")
            mail("verify_email", row, request, f"{svc().public_url}/#/verify/{token}")
        return ACCEPTED

    @app.post("/api/auth/verify-email")
    def verify_email(body: TokenOnly, _: None = Depends(anonymous)):
        svc().accounts.verify_email(body.token)
        return {"status": "verified"}  # no session from a link: the doctor signs in with the password

    @app.post("/api/auth/forgot-password", status_code=202)
    def forgot_password(body: EmailOnly, request: Request, _: None = Depends(anonymous)):
        needs_mail(request)
        row = svc().accounts.by_email(body.email)
        if row:
            token = svc().accounts.issue(row["id"], "reset_password")
            mail("reset_password", row, request, f"{svc().public_url}/#/reset/{token}")
        return ACCEPTED

    @app.post("/api/auth/reset-password")
    def reset_password(body: NewPassword, _: None = Depends(anonymous)):
        svc().accounts.reset_password(body.token, body.password, body.password_confirm)
        return {"status": "password_changed"}

    @app.post("/api/auth/login")
    def login(body: Login, request: Request, response: Response, _: None = Depends(anonymous)):
        doc, token, csrf = svc().accounts.login(body.email, body.password, client_of(request))
        set_session(response, token)
        return {"doctor": doc, "csrf": csrf}

    @app.get("/api/auth/me")
    def me(request: Request):
        doc, csrf = svc().accounts.session(request.cookies.get(COOKIE))
        return {"doctor": doc, "csrf": csrf}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, doc: dict = Depends(account)):
        svc().accounts.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    # ------------------------------------------------------------ Continue with Google (OpenID Connect)
    @app.post("/api/auth/google/start")
    def google_start(body: GoogleStart, request: Request, response: Response):
        google = svc().google
        if google is None:
            raise AuthError("google_unavailable")
        public = svc().public_url.split("://", 1)[1]
        if request.headers.get("host", "") != public:
            # Google returns to RAFIQ_PUBLIC_URL; the browser-binding cookie only exists on the address in use
            raise v.VisitError("google_wrong_address", 400, {"url": svc().public_url})
        doctor_id = None
        if body.intent == "link":
            doc = account(request)
            if doc["google_linked"]:
                raise AuthError("google_already_linked")
            svc().accounts.confirm_password(doc["id"], body.password or "", client_of(request))
            doctor_id = doc["id"]
        else:
            anonymous(request)
        state, nonce, binding = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, challenge = pkce_pair()
        now = time.time()
        svc().store.run("DELETE FROM oauth_states WHERE expires_at < ?", now)
        svc().store.run("INSERT INTO oauth_states (state_sha, binding_sha, nonce, verifier, intent, doctor_id, lang, "
                        "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", _sha(state), _sha(binding), nonce, verifier,
                        body.intent, doctor_id, lang_of(request), now + OAUTH_SECONDS)
        response.set_cookie(OAUTH_COOKIE, binding, httponly=True, samesite="lax", secure=svc().secure_cookie,
                            max_age=OAUTH_SECONDS, path="/api/auth/google")
        return {"url": google.authorization_url(state, nonce, challenge)}

    @app.get("/api/auth/google/callback")
    def google_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        def back(route: str, result: str | None = None, token: str | None = None) -> RedirectResponse:
            out = RedirectResponse(f"/#/{route}" + (f"?google={result}" if result else ""), status_code=303)
            out.delete_cookie(OAUTH_COOKIE, path="/api/auth/google")
            if token:
                set_session(out, token)
            return out

        row = None
        if re.fullmatch(r"[A-Za-z0-9_-]{20,100}", state or ""):
            row = svc().store.one("SELECT * FROM oauth_states WHERE state_sha = ?", _sha(state))
            svc().store.run("DELETE FROM oauth_states WHERE state_sha = ?", _sha(state))  # single use
        binding = request.cookies.get(OAUTH_COOKIE, "")
        if row is None or row["expires_at"] < time.time() or not binding or len(binding) > 100 or \
                not secrets.compare_digest(row["binding_sha"], _sha(binding)):
            return back("signin", "expired")
        route = "account" if row["intent"] == "link" else "signin"
        if error or not code or svc().google is None:
            return back(route, "cancelled" if error == "access_denied" else "failed")
        try:
            claims = svc().google.exchange(code, row["verifier"], row["nonce"])
            if row["intent"] == "link":
                # The session cookie (SameSite=Strict) is not sent on Google's cross-site redirect. The state row was
                # created by this doctor's signed-in, password-confirmed request and is bound to this browser.
                svc().accounts.google_link(row["doctor_id"], claims)
                return back("account", "linked")
            doc, token, _, created = svc().accounts.google_login(claims)
            return back("patients", "created" if created else None, token)
        except OidcError as exc:
            log.warning("google sign-in refused: %s", exc.code)
            return back(route, exc.code)
        except AuthError as exc:
            return back(route, exc.code)

    # ------------------------------------------------------------ patients
    def patient_out(row: dict) -> dict:
        last = svc().store.one("SELECT created_at FROM visits WHERE patient_id = ? ORDER BY created_at DESC LIMIT 1",
                               row["id"])
        count = svc().store.one("SELECT COUNT(*) AS n FROM visits WHERE patient_id = ?", row["id"])["n"]
        return {**{k: row[k] for k in ("id", "full_name", "file_number", "birth_year", "sex", "language", "created_at")},
                "visits": count, "last_visit": last["created_at"] if last else None}

    @app.post("/api/patients", status_code=201)
    def create_patient(body: NewPatient, doc: dict = Depends(doctor)):
        name = " ".join(body.full_name.split())
        if re.search(r"[<>{}\\]", name) or len(name) < 2:
            raise v.VisitError("invalid_input", 422)
        if svc().store.one("SELECT id FROM patients WHERE doctor_id = ? AND file_number = ?", doc["id"], body.file_number):
            raise v.VisitError("file_number_taken", 409)
        pid = "pt_" + secrets.token_hex(8)
        svc().store.run("INSERT INTO patients (id, doctor_id, full_name, file_number, birth_year, sex, language, "
                        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", pid, doc["id"], name, body.file_number,
                        body.birth_year, body.sex, body.language, time.time())
        return patient_out(svc().store.one("SELECT * FROM patients WHERE id = ?", pid))

    @app.post("/api/patients/search")  # POST: the name never appears in a URL or a server log line
    def search_patients(body: Search, doc: dict = Depends(doctor)):
        q = " ".join(body.query.split())
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = svc().store.all("SELECT * FROM patients WHERE doctor_id = ? AND (full_name LIKE ? ESCAPE '\\' OR "
                               "file_number LIKE ? ESCAPE '\\') ORDER BY created_at DESC LIMIT 100", doc["id"], like, like)
        return {"patients": [patient_out(r) for r in rows]}

    @app.get("/api/patients/{patient_id}")
    def get_patient(patient_id: str, doc: dict = Depends(doctor)):
        row = svc().store.one("SELECT * FROM patients WHERE id = ? AND doctor_id = ?", patient_id, doc["id"])
        if row is None:
            raise v.VisitError("not_found", 404)
        rows = svc().store.all("SELECT * FROM visits WHERE patient_id = ? AND doctor_id = ? ORDER BY created_at DESC",
                               patient_id, doc["id"])
        return {"patient": patient_out(row), "visits": [svc().visits.summary_row(r) for r in rows]}

    # ------------------------------------------------------------ sample recordings (synthetic or simulated only)
    @app.get("/api/samples")
    def samples(request: Request, doc: dict = Depends(doctor)):
        lang = lang_of(request)
        return {"samples": [{"id": s.id, "language": s.language, "origin": s.origin, "duration": s.duration_s,
                             "title": s.title(lang), "credit": s.credit} for s in v.discover()[0]]}

    @app.get("/api/samples/audio")
    def sample_audio(id: str, doc: dict = Depends(doctor)):
        sample = next((s for s in v.discover()[0] if s.id == id), None)  # only listed ids: no path from the request
        if sample is None:
            raise v.VisitError("not_found", 404)
        return FileResponse(sample.path, media_type="audio/wav")

    # ------------------------------------------------------------ visits
    def visit(doc: dict, visit_id: str) -> v.Runtime:
        return svc().visits.get(doc, visit_id)

    def answer(rt: v.Runtime, request: Request, doc: dict, **extra: Any) -> dict:
        return {"visit": svc().visits.view(rt, lang_of(request), doc["username"]), **extra}

    def act(visit_id: str, request: Request, doc: dict, fn) -> dict:
        rt = visit(doc, visit_id)
        with rt.lock:
            svc().visits.refresh(rt)
            result = fn(rt)
            lang = lang_of(request)
            if isinstance(result, tuple):  # orchestrator step: (ok, reasons)
                ok, reasons = result
                return answer(rt, request, doc, ok=ok, reasons=v.reasons_json(reasons, lang) if not ok else [])
            return answer(rt, request, doc, feedback=v.feedback_json(result, lang))

    @app.post("/api/visits", status_code=201)
    def create_visit(body: NewVisit, request: Request, doc: dict = Depends(doctor)):
        return answer(svc().visits.create(doc, body.patient_id, body.language), request, doc)

    @app.get("/api/visits")
    def recent_visits(doc: dict = Depends(doctor)):
        rows = svc().store.all("SELECT v.*, p.full_name, p.file_number FROM visits v JOIN patients p ON p.id = v.patient_id "
                               "WHERE v.doctor_id = ? ORDER BY v.updated_at DESC LIMIT 50", doc["id"])
        return {"visits": [{**svc().visits.summary_row(r), "patient_name": r["full_name"], "file_number": r["file_number"]}
                           for r in rows]}

    @app.get("/api/visits/{visit_id}")
    def get_visit(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        rt = visit(doc, visit_id)
        with rt.lock:
            svc().visits.refresh(rt)
            return answer(rt, request, doc)

    @app.post("/api/visits/{visit_id}/consent")
    def give_consent(visit_id: str, body: ConsentBody, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.consent(rt, doc, body.source, lang_of(request)))

    @app.delete("/api/visits/{visit_id}/consent")
    def untick_consent(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.release(rt, doc))

    @app.post("/api/visits/{visit_id}/withdraw")
    def withdraw(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.withdraw(rt, doc))

    @app.put("/api/visits/{visit_id}/audio")
    async def upload_audio(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        if int(request.headers.get("content-length") or 0) > MAX_AUDIO_BYTES:
            raise v.VisitError("too_large", 413)
        chunks, total = [], 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_AUDIO_BYTES:
                raise v.VisitError("too_large", 413)
            chunks.append(chunk)
        if not total:
            raise v.VisitError("no_audio", 422)
        name = request.headers.get("x-file-name") or None  # a label only; the format is detected from the content
        return act(visit_id, request, doc, lambda rt: svc().visits.stage(rt, b"".join(chunks), name))

    @app.get("/api/visits/{visit_id}/audio")
    def visit_audio(visit_id: str, which: Literal["staged", "processed"] = "processed", doc: dict = Depends(doctor)):
        rt = visit(doc, visit_id)
        with rt.lock:
            data = svc().visits.audio_bytes(rt, which)
        media = "audio/wav" if data[:4] == b"RIFF" else "application/octet-stream"
        return Response(data, media_type=media, headers={"Content-Disposition": "inline"})

    @app.get("/api/visits/{visit_id}/segments/{segment_id}/audio")
    def segment_audio(visit_id: str, segment_id: str, doc: dict = Depends(doctor)):
        rt = visit(doc, visit_id)
        with rt.lock:
            return Response(svc().visits.segment_audio(rt, segment_id), media_type="audio/wav")

    @app.post("/api/visits/{visit_id}/start")
    def start(visit_id: str, body: StartBody, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.start(rt, doc, body.sample_id, body.language))

    @app.post("/api/visits/{visit_id}/cancel")
    def cancel(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.cancel(rt, doc))

    @app.post("/api/visits/{visit_id}/review/{action}")
    def review(visit_id: str, action: str, body: ReviewBody, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.review(rt, doc, action, body.model_dump()))

    @app.post("/api/visits/{visit_id}/approve-transcript")
    def approve_transcript(visit_id: str, body: ApproveBody, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.approve_transcript(rt, doc, body.attested))

    @app.post("/api/visits/{visit_id}/draft")
    def draft(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.draft(rt))

    @app.post("/api/visits/{visit_id}/statements/{statement_id}")
    def edit_statement(visit_id: str, statement_id: int, body: StatementEdit, request: Request,
                       doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.edit_statement(rt, doc, statement_id, body.text))

    @app.post("/api/visits/{visit_id}/statements/{statement_id}/decision")
    def decide_statement(visit_id: str, statement_id: int, body: Decision, request: Request,
                         doc: dict = Depends(doctor)):
        if body.decision == "approved":
            raise v.VisitError("invalid_input", 422)
        return act(visit_id, request, doc,
                   lambda rt: svc().visits.review_suggestion(rt, doc, statement_id, body.decision))

    @app.post("/api/visits/{visit_id}/note/decision")
    def decide_note(visit_id: str, body: Decision, request: Request, doc: dict = Depends(doctor)):
        if body.decision not in ("approved", "rejected"):
            raise v.VisitError("invalid_input", 422)
        return act(visit_id, request, doc, lambda rt: svc().visits.decide_note(rt, doc, body.decision))

    @app.post("/api/visits/{visit_id}/referral")
    def refer(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.refer(rt, doc))

    @app.post("/api/visits/{visit_id}/complete")
    def complete(visit_id: str, request: Request, doc: dict = Depends(doctor)):
        return act(visit_id, request, doc, lambda rt: svc().visits.complete(rt, doc))

    # ------------------------------------------------------------ audit (read from the real, hash-chained log)
    @app.get("/api/audit")
    def audit(visit_id: str | None = None, doc: dict = Depends(doctor)):
        rows = svc().store.all("SELECT v.id, e.encounter_id, p.full_name FROM visits v JOIN patients p ON p.id = v.patient_id "
                               "JOIN visit_encounters e ON e.visit_id = v.id WHERE v.doctor_id = ?", doc["id"])
        if visit_id is not None:
            if svc().store.one("SELECT id FROM visits WHERE id = ? AND doctor_id = ?", visit_id, doc["id"]) is None:
                raise v.VisitError("not_found", 404)
            rows = [r for r in rows if r["id"] == visit_id]
        events = []
        for r in rows:
            for e in svc().audit.events(r["encounter_id"], limit=10_000):
                events.append({"id": e.id, "ts": e.ts, "stage": e.stage, "event": e.event_type, "actor": e.actor,
                               "source_ids": list(e.source_ids), "details": e.details, "visit_id": r["id"],
                               "patient": r["full_name"]})
        events.sort(key=lambda e: e["id"], reverse=True)
        limit = 10_000 if visit_id else 500  # one visit: everything; all visits: the latest 500
        chain = svc().audit.verify_chain()
        return {"events": events[:limit], "truncated": len(events) > limit,
                "chain": {"ok": chain.ok, "checked": chain.checked}}

    # ------------------------------------------------------------ the built React app (one origin, no CORS)
    dist = ROOT / "frontend" / "dist"
    if serve_frontend and (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            target = (dist / path).resolve()
            if path and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
