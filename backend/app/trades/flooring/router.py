"""HTTP routes of the flooring trade. Every route is under /trades/flooring/ so it can never clash with another trade."""

from fastapi import APIRouter

router = APIRouter(prefix="/trades/flooring", tags=["flooring"])


@router.get("/status")
def flooring_status():
    """The box exists; its takeoff features are not built yet."""
    return {"trade": "flooring", "status": "planned"}
