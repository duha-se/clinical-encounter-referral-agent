"""Sign-in and session handling for the app shell (Person 4).

Everything except the ``render_*`` functions is framework-free and unit tested.

* Sign-in and sign-out are audited under the pseudo encounter id ``_auth`` (stage ``auth``).
  Failed attempts log only a hash of the attempted id, never the id or the password.
* A successful sign-in is denied if its audit record cannot be written (fail closed).
* The session expires after 30 minutes without activity. Signing out or expiring clears the
  encounter from the session, so patient data does not stay behind a login screen.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, MutableMapping

from core.audit_log import AuditLog, AuditLogError, fingerprint
from core.auth import MAX_PASSWORD_LEN, AuthError, DoctorRegistry, LockedOut, Principal
from i18n.loader import Translator
from ui.layout import KEY_ENCOUNTER, KEY_PAGE

KEY_AUTH, KEY_NOTICE = "auth", "login_notice"
AUTH_STREAM = "_auth"
IDLE_TIMEOUT_SECONDS = 1800
_MAX_ID_LEN = 64


@dataclass(frozen=True)
class LoginResult:
    ok: bool
    reason: str | None = None  # invalid_credentials | locked | service_unavailable


def _audit(audit: AuditLog, event: str, *, actor: str = "system", details: dict[str, Any] | None = None) -> bool:
    """Best-effort audit write for events that never grant access."""
    try:
        audit.record(AUTH_STREAM, "auth", event, actor=actor, details=details)
        return True
    except (AuditLogError, ValueError):
        return False


def clear_session(state: MutableMapping[str, Any]) -> None:
    """Drop credentials and any patient data held in the session."""
    state.pop(KEY_AUTH, None)
    state[KEY_ENCOUNTER] = None
    state.pop(KEY_PAGE, None)


def attempt_login(state: MutableMapping[str, Any], registry: DoctorRegistry, audit: AuditLog,
                  doctor_id: Any, password: Any, *, clock: Callable[[], float] = time.time) -> LoginResult:
    if not (isinstance(doctor_id, str) and isinstance(password, str)
            and 0 < len(doctor_id) <= _MAX_ID_LEN and len(password) <= MAX_PASSWORD_LEN):
        _audit(audit, "login_failed", details={"reason": "invalid_input"})
        return LoginResult(False, "invalid_credentials")
    try:
        principal = registry.authenticate(doctor_id, password)
    except LockedOut as exc:
        _audit(audit, "login_locked", details={"retry_after": exc.retry_after})
        return LoginResult(False, "locked")
    except AuthError:
        _audit(audit, "login_failed", details={"reason": "invalid_credentials", "id_sha256": fingerprint(doctor_id)})
        return LoginResult(False, "invalid_credentials")
    try:
        audit.record(AUTH_STREAM, "auth", "login_succeeded", actor=principal.doctor_id)
    except (AuditLogError, ValueError):
        return LoginResult(False, "service_unavailable")  # no audit record, no session
    clear_session(state)  # never inherit leftovers from an earlier user
    state[KEY_AUTH] = {"principal": principal, "last_seen": clock()}
    return LoginResult(True)


def _expire(state: MutableMapping[str, Any], audit: AuditLog, doctor_id: str | None, reason: str) -> None:
    clear_session(state)
    state[KEY_NOTICE] = "expired"
    _audit(audit, "session_expired", actor=doctor_id or "system", details={"reason": reason})


def current_principal(state: MutableMapping[str, Any], registry: DoctorRegistry, audit: AuditLog,
                      *, clock: Callable[[], float] = time.time) -> Principal | None:
    """Return the signed-in doctor, or None (clearing the session) if it is missing, invalid or idle."""
    entry = state.get(KEY_AUTH)
    if entry is None:
        return None
    principal = entry.get("principal") if isinstance(entry, dict) else None
    last_seen = entry.get("last_seen") if isinstance(entry, dict) else None
    shaped = isinstance(principal, Principal) and isinstance(last_seen, (int, float)) and not isinstance(last_seen, bool)
    if not shaped or not registry.verify(principal):
        _expire(state, audit, principal.doctor_id if isinstance(principal, Principal) else None, "invalid")
        return None
    now = clock()
    if now - last_seen > IDLE_TIMEOUT_SECONDS:
        _expire(state, audit, principal.doctor_id, "idle")
        return None
    entry["last_seen"] = now
    return principal


def logout(state: MutableMapping[str, Any], audit: AuditLog) -> None:
    entry = state.get(KEY_AUTH)
    principal = entry.get("principal") if isinstance(entry, dict) else None
    clear_session(state)
    _audit(audit, "logout", actor=principal.doctor_id if isinstance(principal, Principal) else "system")


# --------------------------------------------------------------------------
# Streamlit rendering
# --------------------------------------------------------------------------
def render_login(*, tr: Translator, state: MutableMapping[str, Any], registry: DoctorRegistry, audit: AuditLog) -> None:
    import streamlit as st

    st.subheader(tr.t("login.title"))
    if state.pop(KEY_NOTICE, None) == "expired":
        st.warning(tr.t("login.expired"))
    if not registry.has_doctors:
        st.error(tr.t("login.no_doctors"))
        return
    with st.form("login_form", clear_on_submit=True):
        doctor_id = st.text_input(tr.t("login.doctor_id"), key="login_id", max_chars=_MAX_ID_LEN)
        password = st.text_input(tr.t("login.password"), type="password", key="login_password", max_chars=MAX_PASSWORD_LEN)
        submitted = st.form_submit_button(tr.t("login.submit"))
    if submitted:
        result = attempt_login(state, registry, audit, doctor_id, password)
        if result.ok:
            st.rerun()
        else:
            st.error(tr.t(f"login.{result.reason}"))


def render_account_box(*, tr: Translator, state: MutableMapping[str, Any], audit: AuditLog, principal: Principal) -> None:
    import streamlit as st

    st.sidebar.caption(tr.t("login.signed_in_as", doctor=principal.doctor_id))
    st.sidebar.button(tr.t("login.logout"), key="logout_button", on_click=logout, args=(state, audit))
