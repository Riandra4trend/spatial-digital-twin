"""Authentication and authorisation.

Three kinds of principals reach the API:
* users (JWT bearer tokens), with a role that maps to a permission set;
* integration API keys (``sdt_<prefix>_<secret>``), e.g. the PRD 1 live-ingest feed;
* view-only share links (``X-Share-Token`` header or ``share`` query parameter), scoped to one space and
  optionally to specific options, with expiry (DT-FR-71).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import ApiKey, ShareLink, Space, User

ROLES = ("admin", "manager", "planner", "designer", "technician", "approver", "viewer")

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {"*"},
    "manager": {
        "space:create", "space:edit", "space:delete", "scan:upload", "scan:review", "scan:delete", "option:edit",
        "option:approve", "option:comment", "option:vote", "sim:run", "export", "share:create", "live:view",
        "camera:manage", "data:delete", "audit:view", "apikey:manage",
    },
    "planner": {
        "space:edit", "scan:upload", "scan:review", "option:edit", "option:comment", "option:vote", "sim:run",
        "export", "share:create", "live:view",
    },
    "designer": {"scan:review", "option:edit", "option:comment", "option:vote", "export", "share:create"},
    "technician": {"scan:upload", "scan:review", "live:view", "camera:manage"},
    "approver": {"option:comment", "option:vote", "option:approve", "export", "live:view"},
    "viewer": set(),
}

API_KEY_SCOPES = {"live:ingest", "read", "write", "zones:sync"}


# ----------------------------------------------------------------------------------------------- passwords
def _iterations() -> int:
    return 1_000 if get_settings().env == "test" else 600_000


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    it = _iterations()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, it)
    return f"pbkdf2_sha256${it}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, it, salt_b64, hash_b64 = encoded.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(it))
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


# ----------------------------------------------------------------------------------------------- tokens
def create_access_token(user: User) -> tuple[str, datetime]:
    s = get_settings()
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=s.access_token_minutes)
    payload = {"sub": user.id, "org": user.org_id, "role": user.role, "ver": user.token_version,
               "iat": int(now.timestamp()), "exp": int(exp.timestamp()), "typ": "access"}
    return jwt.encode(payload, s.secret_key, algorithm="HS256"), exp


def decode_access_token(token: str) -> dict:
    return jwt.decode(token, get_settings().secret_key, algorithms=["HS256"], options={"require": ["exp", "sub"]})


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def new_api_key() -> tuple[str, str, str]:
    """Returns (full_key, prefix, secret_hash). Only the hash is stored."""
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    return f"sdt_{prefix}_{secret}", prefix, _sha256(secret)


def new_share_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, _sha256(token)


def hash_share_token(token: str) -> str:
    return _sha256(token)


def sign_file_key(key: str, ttl_s: int | None = None) -> tuple[int, str]:
    s = get_settings()
    exp = int(time.time()) + (ttl_s or s.file_url_ttl_s)
    sig = hmac.new(s.secret_key.encode(), f"{key}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return exp, sig


def verify_file_signature(key: str, exp: int, sig: str) -> bool:
    if exp < time.time():
        return False
    s = get_settings()
    expected = hmac.new(s.secret_key.encode(), f"{key}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig)


# ----------------------------------------------------------------------------------------------- principal
@dataclass
class Principal:
    kind: str  # user | api_key | share
    org_id: str
    user: User | None = None
    api_key: ApiKey | None = None
    share: ShareLink | None = None
    permissions: set[str] = field(default_factory=set)

    @property
    def id(self) -> str | None:
        if self.user:
            return self.user.id
        if self.api_key:
            return self.api_key.id
        return self.share.id if self.share else None

    @property
    def label(self) -> str:
        if self.user:
            return self.user.email
        if self.api_key:
            return f"api-key:{self.api_key.name}"
        return f"share:{self.share.token_hint}" if self.share else "anonymous"

    def can(self, perm: str) -> bool:
        return "*" in self.permissions or perm in self.permissions

    def require(self, perm: str) -> None:
        if not self.can(perm):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing permission: {perm}")


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return None


def _share_principal(db: Session, token: str) -> Principal:
    link = db.scalar(select(ShareLink).where(ShareLink.token_hash == hash_share_token(token)))
    now = datetime.now(timezone.utc)
    if link is None or link.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or revoked share link")
    exp = link.expires_at if link.expires_at.tzinfo else link.expires_at.replace(tzinfo=timezone.utc)
    if exp < now:
        raise HTTPException(status.HTTP_410_GONE, "share link expired")
    perms = {"option:comment"} if link.permission == "comment" else set()
    return Principal("share", link.org_id, share=link, permissions=perms)


def resolve_principal(request: Request, db: Session, token: str | None = None) -> Principal:
    token = token or _bearer(request)
    share = request.headers.get("x-share-token") or request.query_params.get("share")
    if token and token.startswith("sdt_"):
        try:
            _, prefix, secret = token.split("_", 2)
        except ValueError:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "malformed API key") from None
        key = db.scalar(select(ApiKey).where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None)))
        if key is None or not hmac.compare_digest(key.secret_hash, _sha256(secret)):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key")
        key.last_used_at = datetime.now(timezone.utc)
        perms: set[str] = set()
        if "read" in key.scopes:
            perms |= {"live:view"}
        if "write" in key.scopes:
            perms |= {"option:edit", "sim:run", "export", "scan:upload"}
        if "live:ingest" in key.scopes:
            perms |= {"live:ingest"}
        if "zones:sync" in key.scopes:
            perms |= {"zones:sync"}
        return Principal("api_key", key.org_id, api_key=key, permissions=perms)
    if token:
        try:
            claims = decode_access_token(token)
        except jwt.ExpiredSignatureError:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token expired") from None
        except jwt.PyJWTError:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from None
        user = db.get(User, claims["sub"])
        if user is None or not user.is_active or user.token_version != claims.get("ver", 0):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user inactive or token revoked")
        return Principal("user", user.org_id, user=user, permissions=set(ROLE_PERMISSIONS.get(user.role, set())))
    if share:
        return _share_principal(db, share)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required",
                        headers={"WWW-Authenticate": "Bearer"})


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    return resolve_principal(request, db)


def get_user(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.kind != "user":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "a user account is required")
    return principal


def require(perm: str):
    def dep(principal: Principal = Depends(get_principal)) -> Principal:
        principal.require(perm)
        return principal

    return dep


def check_space(principal: Principal, space: Space | None) -> Space:
    if space is None or space.deleted_at is not None or space.org_id != principal.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "space not found")
    if principal.share is not None and principal.share.space_id != space.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "space not found")
    if principal.api_key is not None and principal.api_key.space_id and principal.api_key.space_id != space.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "space not found")
    return space


def check_option_visible(principal: Principal, option_id: str) -> None:
    if principal.share is not None and principal.share.option_ids and option_id not in principal.share.option_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "option not found")


# ----------------------------------------------------------------------------------------------- rate limiting
class RateLimiter:
    """Small in-process sliding-window limiter (login, share-link resolution)."""

    def __init__(self, limit: int, window_s: float) -> None:
        self.limit, self.window = limit, window_s
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < self.window]
            allowed = len(hits) < self.limit
            if allowed:
                hits.append(now)
            self._hits[key] = hits
            if len(self._hits) > 10_000:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < self.window}
            return allowed


login_limiter = RateLimiter(limit=10, window_s=60)
share_limiter = RateLimiter(limit=120, window_s=60)
