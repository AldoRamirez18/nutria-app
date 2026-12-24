import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .models import AccountEvent, Profile, User, UserSession, utc_now


SESSION_COOKIE = "nutria_session"
SESSION_TTL = timedelta(days=7)
password_hasher = PasswordHasher()


def _cookie_secure() -> bool:
    if os.environ.get("APP_ENV", "").lower() == "production":
        return True
    configured = os.environ.get("NUTRIA_COOKIE_SECURE")
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes"}
    return False


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        secure=_cookie_secure(),
        samesite="strict",
        path="/",
    )


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=utc_now() + SESSION_TTL,
        )
    )
    return token


def record_account_event(db: Session, user: User, event_type: str) -> None:
    db.add(AccountEvent(user_id=user.id, event_type=event_type))


def get_current_user(
    request: Request, db: Session = Depends(get_db)
) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Inicia sesión para continuar.",
        )

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    user_session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > datetime.now(timezone.utc),
        )
    )
    user = db.get(User, user_session.user_id) if user_session else None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tu sesión no es válida. Inicia sesión de nuevo.",
        )
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para ver esta sección.",
        )
    return user


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except VerificationError:
        return False


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def ensure_admin(db: Session) -> User | None:
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    production = os.environ.get("APP_ENV", "").lower() == "production"
    if not admin_password:
        if production:
            raise RuntimeError(
                "Configura ADMIN_PASSWORD como secreto antes de iniciar NutrIA en producción."
            )
        return None
    if len(admin_password) < 12:
        raise RuntimeError("ADMIN_PASSWORD debe tener al menos 12 caracteres.")

    username = os.environ.get("ADMIN_USERNAME", "admin").strip().lower()
    if re.fullmatch(r"[a-zA-Z0-9_.-]{3,32}", username) is None:
        raise RuntimeError("ADMIN_USERNAME debe usar letras, números, '.', '_' o '-'.")

    user = db.scalar(select(User).where(User.username == username))
    if user is not None:
        if user.role != "admin":
            raise RuntimeError(
                "ADMIN_USERNAME ya pertenece a una cuenta normal. Elige otro nombre de administrador."
            )
        return user

    user = User(
        username=username,
        password_hash=hash_password(admin_password),
        role="admin",
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        existing = db.scalar(select(User).where(User.username == username))
        if existing is not None and existing.role == "admin":
            return existing
        raise RuntimeError(
            "No se pudo crear el administrador; revisa ADMIN_USERNAME."
        ) from exc
    db.add(Profile(user_id=user.id, name=username))
    db.commit()
    db.refresh(user)
    return user
