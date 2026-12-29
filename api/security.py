"""Optional shared secret. Without ``RAFIQ_API_TOKEN`` the API is open (local prototype only)."""
from __future__ import annotations

import hmac

from fastapi import Depends, Header

from api.deps import Services, get_services
from api.errors import ApiError


def require_token(
    services: Services = Depends(get_services),
    x_rafiq_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    if not services.token:
        return
    supplied = x_rafiq_token
    if supplied is None and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if supplied is None or not hmac.compare_digest(supplied.encode("utf-8"), services.token.encode("utf-8")):
        raise ApiError(401, "unauthorized")
