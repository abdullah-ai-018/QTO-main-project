"""HTTP routes of the roofing trade. Every route is under /trades/roofing/ so it can never clash with another trade."""

from fastapi import APIRouter

router = APIRouter(prefix="/trades/roofing", tags=["roofing"])


@router.get("/status")
def roofing_status():
    """The box exists; its takeoff features are not built yet."""
    return {"trade": "roofing", "status": "planned"}
