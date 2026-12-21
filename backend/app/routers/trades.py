"""Which trades exist and are switched on: the UI builds its trade switcher from this."""

from fastapi import APIRouter

from app.trades import registry

router = APIRouter(tags=["trades"])


@router.get("/trades")
def list_trades():
    """[{key, label, status, assistant_title, can_export}] in display order; only trades switched on in ENABLED_TRADES."""
    return [{"key": m.key, "label": m.label, "status": m.status, "assistant_title": m.assistant_title or f"{m.label} assistant",
             "can_export": m.export is not None} for m in registry.enabled()]
