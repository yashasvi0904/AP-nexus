"""Prototype role-based access control.

Requests carry `X-User-Token`. Tokens are stored as SHA-256 hashes. When `APN_REQUIRE_AUTH`
is false (local development only) an unauthenticated request acts as the seeded admin, so the
dashboard works without a login screen during the demo. Production must set it to true and use
a real identity provider; this module is the single place to swap that in.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models import User

ROLES = ("admin", "ap_clerk", "reviewer", "viewer")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_current_user(
    x_user_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if x_user_token:
        user = db.scalar(select(User).where(User.api_token_hash == hash_token(x_user_token)))
        if user is None or not user.is_active:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or inactive user token")
        return user
    if get_settings().require_auth:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing X-User-Token header")
    user = db.scalar(select(User).where(User.username == "admin"))
    if user is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "System not initialised: run `python -m app.cli init-db`")
    return user


def require_roles(*roles: str) -> Callable[..., User]:
    def _dep(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role '{user.role}' may not perform this action")
        return user

    return _dep
