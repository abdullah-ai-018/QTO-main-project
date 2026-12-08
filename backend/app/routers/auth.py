import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import clear_session, create_token, get_current_user, hash_password, set_session, verify_password
from app.core.db import get_db
from app.core.config import settings
from app.models import Organization, PasswordReset, User
from app.schemas import ForgotIn, LoginIn, RegisterIn, ResetIn, TokenOut, UserOut
from app.services import mailer

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, response: Response, db: Session = Depends(get_db)):
    email = body.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Email already registered")
    org = Organization(name=body.company.strip())
    db.add(org)
    db.flush()
    user = User(org_id=org.id, email=email, name=body.name.strip(),
                password_hash=hash_password(body.password), role="owner")
    db.add(user)
    db.commit()
    token = create_token(user.id)
    set_session(response, token)
    return TokenOut(token=token, user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email.lower()).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Wrong email or password")
    # The token is also in the body for scripts and tests, which send it as a Bearer header.
    # The browser app ignores it and relies on the HttpOnly cookie.
    token = create_token(user.id)
    set_session(response, token)
    return TokenOut(token=token, user=UserOut.model_validate(user))


@router.post("/open", response_model=TokenOut)
def open_access(response: Response, db: Session = Depends(get_db)):
    """Opens the app as the open-access account (settings.open_access_email). Refused when that is not set."""
    if not settings.open_access_email:
        raise HTTPException(404, "Not found")
    user = db.query(User).filter(User.email == settings.open_access_email.lower()).first()
    if user is None:
        raise HTTPException(404, "Not found")
    token = create_token(user.id)
    set_session(response, token)
    return TokenOut(token=token, user=UserOut.model_validate(user))


@router.post("/logout", status_code=204)
def logout(response: Response):
    clear_session(response)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/forgot-password")
def forgot_password(body: ForgotIn, db: Session = Depends(get_db)):
    """Emails a one-time link to choose a new password. The reply is the same whether or not the email is registered,
    so this cannot be used to find out who has an account."""
    reply = {"message": "If that email is registered, a link to choose a new password is on its way."}
    user = db.query(User).filter(User.email == body.email.lower()).first()
    if not user:
        return reply
    now = datetime.now(timezone.utc)
    recent = (db.query(PasswordReset).filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
              .order_by(PasswordReset.created_at.desc()).first())
    if recent and recent.created_at and now - recent.created_at.replace(tzinfo=recent.created_at.tzinfo or timezone.utc) < timedelta(seconds=60):
        return reply  # one link a minute is enough
    for old in db.query(PasswordReset).filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)):
        old.used_at = now  # an older link stops working
    token = secrets.token_urlsafe(32)
    db.add(PasswordReset(user_id=user.id, token_hash=_hash_token(token),
                         expires_at=now + timedelta(minutes=settings.password_reset_minutes)))
    db.commit()
    link = f"{settings.app_url.rstrip('/')}/reset-password?token={token}"
    text = (f"Hello {user.name or ''},\n\nUse this link to choose a new password for Protake. "
            f"It works once and expires in {settings.password_reset_minutes} minutes:\n\n{link}\n\n"
            "If you did not ask for this, ignore this email; your password stays the same.")
    if not mailer.send_email(user.email, "Choose a new password", text):
        if settings.env == "dev":
            log.warning("Password reset for %s (email is not set up, so open the link yourself): %s", user.email, link)
        else:
            log.warning("A password reset was asked for but no email could be sent; check the SMTP settings")
    return reply


@router.post("/reset-password")
def reset_password(body: ResetIn, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    row = db.query(PasswordReset).filter(PasswordReset.token_hash == _hash_token(body.token)).first()
    expires = row.expires_at.replace(tzinfo=row.expires_at.tzinfo or timezone.utc) if row else None
    user = db.get(User, row.user_id) if row else None
    if not row or row.used_at is not None or expires < now or not user:
        raise HTTPException(400, "This link has expired or was already used. Ask for a new one.")
    user.password_hash = hash_password(body.password)
    row.used_at = now
    db.commit()
    return {"message": "Your password was changed. You can log in now."}
