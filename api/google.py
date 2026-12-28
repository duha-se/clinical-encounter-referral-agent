"""Continue with Google: OAuth 2.0 authorization code flow with OpenID Connect, verified on the server.

* Scopes: `openid email profile` only. No Gmail, Drive or any other Google data is requested.
* The browser is sent to Google with a random `state` (tied to this browser by an HttpOnly cookie), a `nonce` and a
  PKCE S256 challenge. Google sends the browser back with a one-time code; the server exchanges it, together with
  the client secret and the PKCE verifier, for an ID token over TLS.
* The ID token is verified before anything is trusted: RS256 signature against Google's published keys (JWKS),
  issuer, audience (= our client id), expiry, issue time, nonce, and `email_verified`. Other algorithms (none, HS256)
  are refused. The RSA check is PKCS#1 v1.5 with SHA-256 (RFC 8017, 8.2.2), written with the standard library
  because no JWT library is installed in the project environment.

Configuration (environment only, never in the repository): RAFIQ_GOOGLE_CLIENT_ID, RAFIQ_GOOGLE_CLIENT_SECRET.
The redirect URI is RAFIQ_PUBLIC_URL + /api/auth/google/callback and must be registered in Google Cloud exactly.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

SCOPES = "openid email profile"
CALLBACK_PATH = "/api/auth/google/callback"
LEEWAY = 60  # seconds of clock difference tolerated for exp/iat
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


class OidcError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def b64url_decode(part: str) -> bytes:
    if not isinstance(part, str) or not part or len(part) > 16384 or not all(
            c.isalnum() or c in "-_" for c in part):
        raise OidcError("token_invalid")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)  # 64 characters, RFC 7636: 43-128
    return verifier, b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def rsa_sha256_verify(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 verification with SHA-256 (RFC 8017 section 8.2.2), constant-time final comparison."""
    k = (n.bit_length() + 7) // 8
    if k < 256 or len(signature) != k or e < 3 or e % 2 == 0:  # at least 2048-bit keys
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def _http_json(url: str, data: dict | None = None, timeout: float = 10) -> dict:
    body = urllib.parse.urlencode(data).encode("ascii") if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Accept": "application/json", "User-Agent": "rafiq-oidc"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https endpoints
            raw = resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        raw = exc.read(100_000)
        try:
            detail = json.loads(raw).get("error", "")
        except ValueError:
            detail = ""
        raise OidcError("code_rejected" if detail == "invalid_grant" else "provider_error") from None
    except (OSError, ValueError):
        raise OidcError("provider_unreachable") from None
    try:
        out = json.loads(raw)
    except ValueError:
        raise OidcError("provider_error") from None
    if not isinstance(out, dict):
        raise OidcError("provider_error")
    return out


@dataclass
class GoogleOidc:
    client_id: str
    client_secret: str = field(repr=False)  # never printed
    redirect_uri: str = ""
    issuers: tuple[str, ...] = ("https://accounts.google.com", "accounts.google.com")
    auth_endpoint: str = "https://accounts.google.com/o/oauth2/v2/auth"
    token_endpoint: str = "https://oauth2.googleapis.com/token"
    jwks_uri: str = "https://www.googleapis.com/oauth2/v3/certs"
    http_json: Callable[..., dict] = field(default=_http_json, repr=False)
    clock: Callable[[], float] = field(default=time.time, repr=False)
    _keys: dict = field(default_factory=dict, repr=False)
    _keys_at: float = field(default=0.0, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        for url in (self.auth_endpoint, self.token_endpoint, self.jwks_uri):
            u = urllib.parse.urlsplit(url)
            if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
                raise ValueError("identity provider endpoints must use https")

    @classmethod
    def from_env(cls, public_url: str, env: dict | None = None) -> "GoogleOidc | None":
        env = os.environ if env is None else env
        cid, secret = (env.get("RAFIQ_GOOGLE_CLIENT_ID") or "").strip(), (env.get("RAFIQ_GOOGLE_CLIENT_SECRET") or "").strip()
        if not cid or not secret:
            return None
        return cls(cid, secret, public_url.rstrip("/") + CALLBACK_PATH)  # Google's fixed https endpoints

    # ------------------------------------------------------------ step 1: send the browser to Google
    def authorization_url(self, state: str, nonce: str, challenge: str) -> str:
        query = urllib.parse.urlencode({
            "client_id": self.client_id, "redirect_uri": self.redirect_uri, "response_type": "code",
            "scope": SCOPES, "state": state, "nonce": nonce, "code_challenge": challenge,
            "code_challenge_method": "S256", "prompt": "select_account",
        })
        return f"{self.auth_endpoint}?{query}"

    # ------------------------------------------------------------ step 2: code -> verified identity
    def exchange(self, code: str, verifier: str, nonce: str) -> dict:
        if not code or len(code) > 2048:
            raise OidcError("code_rejected")
        tokens = self.http_json(self.token_endpoint, {
            "code": code, "client_id": self.client_id, "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier})
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            raise OidcError("token_invalid")
        return self.verify(id_token, nonce)

    def _jwks(self, kid: str) -> dict:
        with self._lock:
            fresh = self.clock() - self._keys_at < 3600
            if kid not in self._keys and (not fresh or self.clock() - self._keys_at > 60):
                doc = self.http_json(self.jwks_uri)
                keys = {}
                for k in doc.get("keys", []):
                    if isinstance(k, dict) and k.get("kty") == "RSA" and k.get("kid") and k.get("alg", "RS256") == "RS256":
                        keys[k["kid"]] = (int.from_bytes(b64url_decode(k["n"]), "big"),
                                          int.from_bytes(b64url_decode(k["e"]), "big"))
                self._keys, self._keys_at = keys, self.clock()
            if kid not in self._keys:
                raise OidcError("token_invalid")
            return self._keys[kid]

    def verify(self, id_token: str, nonce: str) -> dict:
        parts = id_token.split(".")
        if len(parts) != 3 or len(id_token) > 16384:
            raise OidcError("token_invalid")
        try:
            header = json.loads(b64url_decode(parts[0]))
            claims = json.loads(b64url_decode(parts[1]))
        except (ValueError, UnicodeDecodeError):
            raise OidcError("token_invalid") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise OidcError("token_invalid")
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise OidcError("token_invalid")
        n, e = self._jwks(header["kid"])
        if not rsa_sha256_verify(n, e, f"{parts[0]}.{parts[1]}".encode("ascii"), b64url_decode(parts[2])):
            raise OidcError("token_invalid")
        now = self.clock()
        aud = claims.get("aud")
        if claims.get("iss") not in self.issuers:
            raise OidcError("token_invalid")
        if not (aud == self.client_id or (isinstance(aud, list) and self.client_id in aud
                                          and claims.get("azp") == self.client_id)):
            raise OidcError("token_invalid")
        exp, iat = claims.get("exp"), claims.get("iat")
        if not isinstance(exp, (int, float)) or not isinstance(iat, (int, float)):
            raise OidcError("token_invalid")
        if exp < now - LEEWAY or iat > now + LEEWAY:
            raise OidcError("token_expired")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
            raise OidcError("token_invalid")
        sub, email = claims.get("sub"), claims.get("email")
        if not isinstance(sub, str) or not 1 <= len(sub) <= 255 or not isinstance(email, str):
            raise OidcError("token_invalid")
        if claims.get("email_verified") not in (True, "true"):
            raise OidcError("google_email_unverified")
        name = claims.get("name") if isinstance(claims.get("name"), str) else ""
        return {"sub": sub, "email": email, "name": name}
