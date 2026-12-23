"""Login, "who am I" and password change – shared by every app."""

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import Role, User
from ..schemas import ChangePassword, Me, Token
from ..security import create_access_token, get_current_user, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["Inloggning"])

# Protection against password guessing: 5 failed tries per account and IP -> 10 minutes wait
MAX_FAILED, LOCK_SECONDS = 5, 600
_failed: dict[str, list[float]] = {}


def _locked(key: str) -> bool:
    now = time.time()
    _failed[key] = [t for t in _failed.get(key, []) if now - t < LOCK_SECONDS]
    return len(_failed[key]) >= MAX_FAILED


@router.post("/login", response_model=Token)
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Log in with e-mail and password. Returns a token for the other endpoints."""
    email = form.username.strip().lower()
    key = f"{email}|{request.client.host if request.client else ''}"
    if _locked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "För många misslyckade försök. Vänta 10 minuter och försök igen.")

    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if user is None or not verify_password(form.password, user.password_hash):
        _failed.setdefault(key, []).append(time.time())
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Fel e-post eller lösenord.")

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Kontot är inte aktiverat. Kontakta taxibolagets administratör.")
    if user.role == Role.driver and (user.driver is None or not user.driver.license_valid):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Din taxiförarlegitimation har gått ut. Kontakta administratören.")

    _failed.pop(key, None)
    user.last_login_at = datetime.now(timezone.utc)
    audit.log(db, user, "user.login", "user", user.id)
    db.commit()
    return Token(access_token=create_access_token(user), role=user.role,
                 must_change_password=user.must_change_password)


@router.get("/me", response_model=Me)
def me(user: User = Depends(get_current_user)):
    return user


@router.post("/change-password", status_code=204)
def change_password(data: ChangePassword, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nuvarande lösenord stämmer inte.")
    if data.current_password == data.new_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Välj ett nytt lösenord som skiljer sig från det gamla.")
    user.password_hash = hash_password(data.new_password)
    user.must_change_password = False
    audit.log(db, user, "user.password_changed", "user", user.id)
    db.commit()
