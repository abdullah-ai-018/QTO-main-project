from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import clear_session, create_token, get_current_user, hash_password, set_session, verify_password
from app.core.db import get_db
from app.models import Organization, User
from app.schemas import LoginIn, RegisterIn, TokenOut, UserOut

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


@router.post("/logout", status_code=204)
def logout(response: Response):
    clear_session(response)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user
