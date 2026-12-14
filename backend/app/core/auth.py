"""There is no login. The app belongs to one seeded account (settings.app_user_email); every request acts as it."""

from fastapi import Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.models import Organization, User


def seeded_user(db: Session) -> User:
    """The one account the app runs as. It is created the first time it is needed, so a fresh database just works."""
    email = settings.app_user_email.lower()
    user = db.query(User).filter(User.email == email).first()
    if user is None:
        org = Organization(name="Contractors List")
        db.add(org)
        db.flush()
        user = User(org_id=org.id, email=email, name="Contractors List", password_hash="", role="owner")
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            # Another request may have created the account while this transaction was running.
            user = db.query(User).filter(User.email == email).first()
            if user is None:
                raise
    return user


def get_current_user(db: Session = Depends(get_db)) -> User:
    return seeded_user(db)


def require_editor(user: User = Depends(get_current_user)) -> User:
    if user.role == "viewer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Viewers cannot edit")
    return user
