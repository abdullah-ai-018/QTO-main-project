from fastapi import APIRouter, Depends

from app.core.auth import get_current_user
from app.models import User
from app.schemas import UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    """Who the app runs as (there is no login; see core/auth.py)."""
    return user
