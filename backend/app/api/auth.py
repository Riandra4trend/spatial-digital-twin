from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..models import ApiKey, Organization, User
from ..schemas.api import (
    ApiKeyIn, ApiKeyOut, LoginIn, RegisterIn, TokenOut, UserCreateIn, UserOut, UserUpdateIn,
)
from ..security import (
    Principal, create_access_token, get_user, hash_password, login_limiter, new_api_key, require, verify_password,
)

router = APIRouter(tags=["auth"])


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)) -> TokenOut:
    ip = request.client.host if request.client else "?"
    if not login_limiter.hit(f"{ip}:{body.email.lower()}"):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many login attempts, try again in a minute")
    user = db.scalar(select(User).where(func.lower(User.email) == body.email.lower().strip()))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    token, exp = create_access_token(user)
    return TokenOut(access_token=token, expires_at=exp, user=UserOut.model_validate(user))


@router.post("/auth/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)) -> TokenOut:
    """Create an organisation and its first admin. Open only while the instance has no users, or in dev."""
    s = get_settings()
    has_users = db.scalar(select(func.count(User.id))) or 0
    if has_users and s.env == "prod":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "registration is closed; ask an administrator for an account")
    if db.scalar(select(User).where(func.lower(User.email) == body.email.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    org = Organization(name=body.organization)
    db.add(org)
    db.flush()
    user = User(org_id=org.id, email=body.email.lower(), name=body.name, role="admin",
                password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    token, exp = create_access_token(user)
    return TokenOut(access_token=token, expires_at=exp, user=UserOut.model_validate(user))


@router.get("/auth/me", response_model=UserOut)
def me(p: Principal = Depends(get_user)) -> UserOut:
    return UserOut.model_validate(p.user)


@router.post("/auth/logout-all", status_code=204)
def logout_all(p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> None:
    user = db.get(User, p.user.id)
    user.token_version += 1
    db.commit()


# ------------------------------------------------------------------------------------------------ users
@router.get("/users", response_model=list[UserOut])
def list_users(p: Principal = Depends(get_user), db: Session = Depends(get_db)) -> list[User]:
    return list(db.scalars(select(User).where(User.org_id == p.org_id).order_by(User.created_at)))


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreateIn, request: Request, p: Principal = Depends(require("user:manage")),
                db: Session = Depends(get_db)) -> User:
    if db.scalar(select(User).where(func.lower(User.email) == body.email.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    user = User(org_id=p.org_id, email=body.email.lower(), name=body.name, role=body.role,
                password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    audit(db, "user.create", principal=p, request=request, target_type="user", target_id=user.id,
          details={"role": body.role})
    return user


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: str, body: UserUpdateIn, request: Request, p: Principal = Depends(get_user),
                db: Session = Depends(get_db)) -> User:
    user = db.get(User, user_id)
    if user is None or user.org_id != p.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    is_self = user.id == p.user.id
    if not is_self and not p.can("user:manage"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing permission: user:manage")
    if (body.role is not None or body.is_active is not None) and not p.can("user:manage"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only administrators change roles")
    if is_self and body.role is not None and body.role != "admin" and user.role == "admin":
        admins = db.scalar(select(func.count(User.id)).where(User.org_id == p.org_id, User.role == "admin",
                                                            User.is_active.is_(True)))
        if (admins or 0) <= 1:
            raise HTTPException(status.HTTP_409_CONFLICT, "cannot remove the last administrator")
    if body.name is not None:
        user.name = body.name
    if body.role is not None:
        user.role = body.role
        user.token_version += 1
    if body.is_active is not None:
        user.is_active = body.is_active
        user.token_version += 1
    if body.password is not None:
        user.password_hash = hash_password(body.password)
        user.token_version += 1
    db.commit()
    audit(db, "user.update", principal=p, request=request, target_type="user", target_id=user.id,
          details=body.model_dump(exclude={"password"}, exclude_none=True))
    return user


# ------------------------------------------------------------------------------------------------ api keys
@router.get("/api-keys", response_model=list[ApiKeyOut])
def list_keys(p: Principal = Depends(require("apikey:manage")), db: Session = Depends(get_db)) -> list[ApiKey]:
    return list(db.scalars(select(ApiKey).where(ApiKey.org_id == p.org_id).order_by(ApiKey.created_at.desc())))


@router.post("/api-keys", response_model=ApiKeyOut, status_code=201)
def create_key(body: ApiKeyIn, request: Request, p: Principal = Depends(require("apikey:manage")),
               db: Session = Depends(get_db)) -> ApiKeyOut:
    if body.space_id:
        from .deps import space_or_404

        space_or_404(db, p, body.space_id)
    full, prefix, secret_hash = new_api_key()
    key = ApiKey(org_id=p.org_id, name=body.name, prefix=prefix, secret_hash=secret_hash, scopes=list(body.scopes),
                 space_id=body.space_id, created_by=p.id)
    db.add(key)
    db.commit()
    audit(db, "apikey.create", principal=p, request=request, target_type="api_key", target_id=key.id,
          details={"scopes": body.scopes, "space_id": body.space_id})
    out = ApiKeyOut.model_validate(key)
    out.key = full
    return out


@router.delete("/api-keys/{key_id}", status_code=204)
def revoke_key(key_id: str, request: Request, p: Principal = Depends(require("apikey:manage")),
               db: Session = Depends(get_db)) -> None:
    key = db.get(ApiKey, key_id)
    if key is None or key.org_id != p.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    key.revoked_at = datetime.now(timezone.utc)
    db.commit()
    audit(db, "apikey.revoke", principal=p, request=request, target_type="api_key", target_id=key.id)
