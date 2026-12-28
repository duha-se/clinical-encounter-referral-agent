"""A local OpenID Connect provider that behaves like Google's endpoints, for tests only.

Google itself can not be used in automated tests without the project's own OAuth client and a real Google account,
so this stands in for accounts.google.com / oauth2.googleapis.com / googleapis.com/oauth2/v3/certs on 127.0.0.1:

* /authorize  an account chooser (an HTML form), then a redirect back with a one-time code and the state
* /token      code -> ID token; checks client id + secret, redirect URI, and the PKCE S256 verifier
* /certs      JWKS with the RSA public key

ID tokens are real RS256 JWTs signed with a freshly generated 2048-bit RSA key, so api/google.py's signature and
claim checks run exactly as with Google. `tamper` makes the next token wrong in one way, to prove it is refused.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from api.google import b64url

_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _probable_prime(bits: int) -> int:
    small = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]
    while True:
        n = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if any(n % p == 0 for p in small):
            continue
        d, r = n - 1, 0
        while d % 2 == 0:
            d, r = d // 2, r + 1
        for _ in range(40):  # Miller-Rabin
            x = pow(secrets.randbelow(n - 3) + 2, d, n)
            if x in (1, n - 1):
                continue
            for _ in range(r - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                break
        else:
            return n


class RsaKey:
    def __init__(self, bits: int = 2048) -> None:
        e = 65537
        while True:
            p, q = _probable_prime(bits // 2), _probable_prime(bits // 2)
            phi = (p - 1) * (q - 1)
            if p != q and phi % e and (p * q).bit_length() == bits:
                break
        self.n, self.e, self.d = p * q, e, pow(e, -1, phi)
        self.kid = secrets.token_hex(8)

    def sign(self, message: bytes) -> bytes:
        k = (self.n.bit_length() + 7) // 8
        t = _DIGEST_INFO + hashlib.sha256(message).digest()
        em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
        return pow(int.from_bytes(em, "big"), self.d, self.n).to_bytes(k, "big")

    def jwk(self) -> dict:
        def enc(i: int) -> str:
            return b64url(i.to_bytes((i.bit_length() + 7) // 8, "big"))
        return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": self.kid, "n": enc(self.n), "e": enc(self.e)}


class LocalOidcProvider:
    def __init__(self, client_id: str = "rafiq-test-client.apps.example", client_secret: str = "test-secret") -> None:
        self.client_id, self.client_secret = client_id, client_secret
        self.key = RsaKey()
        self.codes: dict[str, dict] = {}
        self.requests: list[dict] = []   # every /authorize query, to check the scopes asked for
        self.tamper: str | None = None
        self.next_user: dict | None = None  # for tests without a browser: /authorize approves this user at once
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._server.server_address[1]
        self.issuer = f"http://127.0.0.1:{self.port}"

    # ------------------------------------------------------------ for api/google.GoogleOidc
    def config(self, redirect_uri: str):
        from api.google import GoogleOidc
        return GoogleOidc(self.client_id, self.client_secret, redirect_uri, issuers=(self.issuer,),
                          auth_endpoint=f"{self.issuer}/authorize", token_endpoint=f"{self.issuer}/token",
                          jwks_uri=f"{self.issuer}/certs")

    def start(self) -> "LocalOidcProvider":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def issue_code(self, query: dict, user: dict) -> str:
        code = secrets.token_urlsafe(24)
        self.codes[code] = {"query": query, "user": user, "used": False}
        return code

    def id_token(self, query: dict, user: dict) -> str:
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": self.client_id, "azp": self.client_id, "sub": user["sub"],
                  "email": user["email"], "email_verified": user.get("email_verified", True),
                  "name": user.get("name", ""), "nonce": query.get("nonce", ""), "iat": now, "exp": now + 3600}
        header = {"alg": "RS256", "kid": self.key.kid, "typ": "JWT"}
        t, self.tamper = self.tamper, None
        if t == "wrong_aud":
            claims["aud"] = "someone-else.apps.example"
        elif t == "wrong_iss":
            claims["iss"] = "https://evil.example"
        elif t == "expired":
            claims["iat"], claims["exp"] = now - 7200, now - 3600
        elif t == "wrong_nonce":
            claims["nonce"] = "not-the-nonce"
        elif t == "alg_none":
            header["alg"] = "none"
        elif t == "hs256":
            header["alg"] = "HS256"
        signing = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}"
        sig = self.key.sign(signing.encode("ascii"))
        if t == "bad_signature":
            sig = bytes([sig[0] ^ 1]) + sig[1:]
        if t == "alg_none":
            return signing + "."
        return f"{signing}.{b64url(sig)}"

    def _handler(self):
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def redirect_with_code(self, query: dict, user: dict) -> None:
                code = provider.issue_code(query, user)
                target = query["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": query["state"]})
                self.send(302, b"", "text/plain", {"Location": target})

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(url.query))
                if url.path == "/certs":
                    return self.send(200, json.dumps({"keys": [provider.key.jwk()]}).encode(), "application/json")
                if url.path == "/authorize":
                    provider.requests.append(query)
                    if query.get("client_id") != provider.client_id or query.get("response_type") != "code" or \
                            query.get("code_challenge_method") != "S256":
                        return self.send(400, b"invalid_request", "text/plain")
                    if provider.next_user is not None:
                        return self.redirect_with_code(query, provider.next_user)
                    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                                     for k, v in query.items())
                    page = (f"<!doctype html><title>Test identity provider</title><h1>Choose an account</h1>"
                            f"<p>Local OpenID Connect test provider (stands in for Google).</p>"
                            f"<form method=post action=/approve>{hidden}"
                            f"<label>Email <input name=login_email id=login_email></label>"
                            f"<label>Name <input name=login_name id=login_name></label>"
                            f"<button id=approve>Continue</button></form>"
                            f"<form method=post action=/deny>{hidden}<button id=deny>Cancel</button></form>")
                    return self.send(200, page.encode(), "text/html; charset=utf-8")
                self.send(404, b"", "text/plain")

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                form = dict(urllib.parse.parse_qsl(self.rfile.read(length).decode()))
                path = urllib.parse.urlsplit(self.path).path
                if path in ("/approve", "/deny"):
                    query = {k: v for k, v in form.items() if not k.startswith("login_")}
                    if path == "/deny":
                        target = query["redirect_uri"] + "?" + urllib.parse.urlencode(
                            {"error": "access_denied", "state": query["state"]})
                        return self.send(302, b"", "text/plain", {"Location": target})
                    em = form.get("login_email", "")
                    user = {"sub": "1" + hashlib.sha256(em.lower().encode()).hexdigest()[:20], "email": em,
                            "name": form.get("login_name", ""), "email_verified": True}
                    return self.redirect_with_code(query, user)
                if path == "/token":
                    item = provider.codes.get(form.get("code", ""))
                    ok = (item is not None and not item["used"] and form.get("grant_type") == "authorization_code"
                          and form.get("client_id") == provider.client_id
                          and form.get("client_secret") == provider.client_secret
                          and form.get("redirect_uri") == item["query"]["redirect_uri"]
                          and b64url(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                          == item["query"].get("code_challenge"))
                    if not ok:
                        return self.send(400, b'{"error":"invalid_grant"}', "application/json")
                    item["used"] = True
                    body = {"access_token": secrets.token_urlsafe(16), "token_type": "Bearer", "expires_in": 3599,
                            "scope": item["query"].get("scope", ""),
                            "id_token": provider.id_token(item["query"], item["user"])}
                    return self.send(200, json.dumps(body).encode(), "application/json")
                self.send(404, b"", "text/plain")

        return Handler
