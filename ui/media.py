"""Session-scoped audio serving.

The encounters folder is NOT exposed through a general file route. Instead a
session registers the one file it needs and receives an unguessable token
(capability URL: /rq-media/<token>). Tokens are random (192 bits), map to a
single file, are only rendered into the page of the session that registered
them, can be revoked, and are re-checked against the allowed roots on every
request. Range requests are supported (seeking in the browser player).
"""

from __future__ import annotations

import secrets
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse


class MediaRegistry:
    def __init__(self, allowed_roots: list[Path]):
        self.allowed_roots = [Path(r).resolve() for r in allowed_roots]
        self._tokens: dict[str, Path] = {}
        self._lock = threading.Lock()

    def _allowed(self, path: Path) -> bool:
        return any(path == root or root in path.parents for root in self.allowed_roots)

    def register(self, path: str | Path) -> str:
        p = Path(path).resolve()
        if not p.is_file() or not self._allowed(p):
            raise PermissionError("File cannot be served")
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._tokens[token] = p
        return token

    def revoke(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._tokens.pop(token, None)

    def resolve(self, token: str) -> Path | None:
        with self._lock:
            p = self._tokens.get(token)
        if p is None or not p.is_file() or not self._allowed(p.resolve()):
            return None
        return p

    @staticmethod
    def url(token: str) -> str:
        return f"/rq-media/{token}"


def install_media_route(app: FastAPI, registry: MediaRegistry) -> None:
    @app.get("/rq-media/{token}", include_in_schema=False)
    def media(token: str):  # noqa: ANN202
        path = registry.resolve(token)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="audio/wav",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
