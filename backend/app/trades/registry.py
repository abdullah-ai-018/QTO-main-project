"""The list of trades and which of them are switched on.

ENABLED_TRADES in .env (default "drywall,flooring,roofing") turns a trade off for the whole app without touching any
other trade: its routes are not mounted, its export is skipped and the UI does not offer it."""

from app.core.config import settings
from app.trades.base import TradeModule
from app.trades.drywall import MODULE as DRYWALL
from app.trades.flooring import MODULE as FLOORING
from app.trades.roofing import MODULE as ROOFING

ALL: dict[str, TradeModule] = {m.key: m for m in (DRYWALL, FLOORING, ROOFING)}


def enabled_keys() -> list[str]:
    wanted = [k.strip() for k in (settings.enabled_trades or "").split(",") if k.strip()]
    # Always in the order of ALL, so route order never depends on .env order. Drywall is the original product and the
    # shared screens still read its data, so it can not be switched off.
    return [k for k in ALL if k in wanted or k == "drywall"]


def enabled() -> list[TradeModule]:
    return [ALL[k] for k in enabled_keys()]


def get(key: str) -> TradeModule | None:
    """The trade with this key if it exists and is switched on, else None."""
    return ALL[key] if key in enabled_keys() else None


def all_migrations() -> list[str]:
    return [sql for module in ALL.values() for sql in module.migrations]


def run_pdf_ready_hooks(file_id: str, created_by: str) -> None:
    """After shared processing of a PDF: every enabled trade may start its own follow-up. One trade failing never stops
    another."""
    import logging

    for module in enabled():
        if module.on_pdf_ready:
            try:
                module.on_pdf_ready(file_id, created_by)
            except Exception:  # noqa: BLE001 - the PDF stays usable; the trade reports its own problem
                logging.getLogger(__name__).exception("Trade %s could not start after PDF %s was read", module.key, file_id)
