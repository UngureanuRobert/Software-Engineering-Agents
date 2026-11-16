"""API keys with three roles. viewer: read; operator: create tasks, decide approvals, answer, cancel; admin: also
register repositories. Keys are compared in constant time and never logged; the audit trail records a fingerprint."""

from __future__ import annotations

import hashlib
import hmac
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel

from engineering_agents.config import Settings

Role = Literal["viewer", "operator", "admin"]
RANK: dict[str, int] = {"viewer": 0, "operator": 1, "admin": 2}


class Principal(BaseModel):
    name: str
    role: Role


def fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:10]


def _presented_key(request: Request) -> str | None:
    key = request.headers.get("x-api-key")
    if key:
        return key.strip()
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def authenticate(request: Request) -> Principal:
    settings: Settings = request.app.state.settings
    keys = settings.role_keys()
    if not keys:
        if settings.env == "prod":
            # fail closed: a production deployment without keys serves nothing
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication is not configured")
        return Principal(name="local-dev", role="admin")
    presented = _presented_key(request)
    if presented is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing API key", headers={"WWW-Authenticate": "Bearer"})
    role: str | None = None
    for key, key_role in keys.items():
        if hmac.compare_digest(presented.encode(), key.encode()):
            role = key_role
    if role is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key", headers={"WWW-Authenticate": "Bearer"})
    return Principal(name=f"{role}:{fingerprint(presented)}", role=role)  # type: ignore[arg-type]


def require(minimum: Role):
    def check(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
        if RANK[principal.role] < RANK[minimum]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"needs the {minimum} role")
        return principal

    return check


Viewer = Annotated[Principal, Depends(require("viewer"))]
Operator = Annotated[Principal, Depends(require("operator"))]
Admin = Annotated[Principal, Depends(require("admin"))]
