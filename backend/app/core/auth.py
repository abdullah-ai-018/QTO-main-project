from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.models import User


SESSION_COOKIE = "dw_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def set_session(response: Response, token: str) -> None:
    """The login token goes to the browser as an HttpOnly cookie, out of reach of page scripts."""
    response.set_cookie(SESSION_COOKIE, token, max_age=settings.jwt_expire_minutes * 60, httponly=True,
                        secure=settings.env != "dev", samesite="lax", path="/")


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=settings.env != "dev", samesite="lax")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_token(user_id: str) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode({"sub": user_id, "exp": exp}, settings.jwt_secret, algorithm="HS256")


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: Session = Depends(get_db),
) -> User:
    """Bearer header (scripts, tests) or the session cookie (the browser app)."""
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:]
    elif session:
        # A cookie rides along with any request the browser makes, so a change must come from our own
        # front end. SameSite=Lax already stops other sites; this also stops other origins on our site.
        origin = request.headers.get("origin")
        allowed = {o.strip() for o in settings.cors_origins.split(",") if o.strip()}
        if request.method not in SAFE_METHODS and origin and origin not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Request from an unknown site")
        token = session
    else:
        raise unauthorized
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise unauthorized
    user = db.get(User, payload.get("sub"))
    if not user:
        raise unauthorized
    return user


def require_editor(user: User = Depends(get_current_user)) -> User:
    if user.role == "viewer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Viewers cannot edit")
    return user
