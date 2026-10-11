"""Pairing tokens: let a phone push frames for one browser camera without signing in (QR code on the Cameras page).

A token is ``p1.<payload>.<signature>`` (URL-safe base64). The payload binds the camera id, the organisation, the
scope ``camera:push`` and an expiry (12 h by default); the signature is an HMAC-SHA256 with a key derived from
``SDT_SECRET_KEY`` and a fixed label, so a pairing token can never pass as a login token or a signed file URL.
Deleting the camera (or rotating the secret key) invalidates every token for it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from ..config import get_settings

PAIRING_TTL_S = 12 * 3600
SCOPE = "camera:push"
_PREFIX = "p1"


class PairingError(ValueError):
    pass


@dataclass(frozen=True)
class PairingClaims:
    camera_id: str
    org_id: str
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key() -> bytes:
    return hmac.new(get_settings().secret_key.encode(), b"sdt/camera-pairing/v1", hashlib.sha256).digest()


def _sign(body: str) -> str:
    return _b64(hmac.new(_key(), f"{_PREFIX}.{body}".encode(), hashlib.sha256).digest()[:24])


def create_pairing_token(camera_id: str, org_id: str, ttl_s: int = PAIRING_TTL_S) -> tuple[str, int]:
    """Returns ``(token, expires_at epoch seconds)``."""
    exp = int(time.time()) + int(ttl_s)
    body = _b64(json.dumps({"c": camera_id, "o": org_id, "s": SCOPE, "e": exp}, separators=(",", ":")).encode())
    return f"{_PREFIX}.{body}.{_sign(body)}", exp


def verify_pairing_token(token: str, camera_id: str) -> PairingClaims:
    """Claims of a valid, unexpired token for ``camera_id``; raises ``PairingError`` otherwise."""
    try:
        prefix, body, sig = (token or "").split(".")
    except ValueError:
        raise PairingError("malformed pairing token") from None
    if prefix != _PREFIX or not hmac.compare_digest(_sign(body), sig):
        raise PairingError("invalid pairing token")
    try:
        claims = json.loads(_unb64(body))
        cam, org, scope, exp = str(claims["c"]), str(claims["o"]), claims["s"], int(claims["e"])
    except (ValueError, KeyError, TypeError):
        raise PairingError("malformed pairing token") from None
    if scope != SCOPE:
        raise PairingError("pairing token has the wrong scope")
    if exp < time.time():
        raise PairingError("pairing token expired; scan a new QR code")
    if not hmac.compare_digest(cam, camera_id):
        raise PairingError("pairing token belongs to another camera")
    return PairingClaims(cam, org, exp)
