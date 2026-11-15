"""Password hashing (PBKDF2-SHA256) and signed access tokens (HMAC-SHA256)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime

from app.errors import Unauthorized

_SCHEME = "pbkdf2_sha256"


def hash_password(password: str, iterations: int) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), iterations)
    return f"{_SCHEME}${iterations}${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt, expected = encoded.split("$")
    except ValueError:
        return False
    if scheme != _SCHEME:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(digest.hex(), expected)


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    role: str
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(payload: dict[str, object], secret: str) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signature = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def verify(token: str, secret: str) -> dict[str, object]:
    try:
        body, signature = token.split(".")
    except ValueError as exc:
        raise Unauthorized("malformed token") from exc
    expected = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise Unauthorized("bad token signature")
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError) as exc:
        raise Unauthorized("malformed token") from exc
    if not isinstance(payload, dict):
        raise Unauthorized("malformed token")
    return payload


def create_access_token(user_id: int, role: str, *, secret: str, ttl_seconds: int, now: datetime) -> str:
    return sign(
        {"sub": user_id, "role": role, "exp": int(now.timestamp()) + ttl_seconds, "typ": "access"}, secret
    )


def decode_access_token(token: str, *, secret: str, now: datetime) -> TokenClaims:
    payload = verify(token, secret)
    if payload.get("typ") != "access":
        raise Unauthorized("not an access token")
    expires_at = payload.get("exp")
    user_id = payload.get("sub")
    role = payload.get("role")
    if not isinstance(expires_at, int) or not isinstance(user_id, int) or not isinstance(role, str):
        raise Unauthorized("malformed token")
    if expires_at <= int(now.timestamp()):
        raise Unauthorized("token expired")
    return TokenClaims(user_id=user_id, role=role, expires_at=expires_at)
