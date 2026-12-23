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


def clean(wanted: list[str] | None) -> list[str]:
    """The trades a project may actually use: what was asked for, kept to the ones switched on, in the order of ALL.
    An empty or unknown list falls back to drywall, so a project is never left with no trade at all."""
    asked = {k.strip() for k in (wanted or []) if isinstance(k, str)}
    keys = [k for k in enabled_keys() if k in asked]
    return keys or ["drywall"]


def of_project(project: object) -> list[TradeModule]:
    """The trade modules of one project: the trades its estimator chose, minus any since switched off."""
    return [ALL[k] for k in clean(getattr(project, "trades", None))]


def all_migrations() -> list[str]:
    return [sql for module in ALL.values() for sql in module.migrations]


def run_pdf_ready_hooks(file_id: str, created_by: str, only: set[str] | None = None) -> None:
    """After shared processing of a PDF: every trade THIS PROJECT is bid on may start its own follow-up. A job that is
    not bid on a trade never starts that trade's work, so nothing is spent on it. One trade failing never stops
    another."""
    import logging

    from app.core.db import SessionLocal
    from app.models import PlanFile, Project

    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        project = db.get(Project, plan.project_id) if plan else None
    modules = of_project(project) if project else enabled()

    for module in modules:
        if only is not None and module.key not in only:
            continue
        if module.on_pdf_ready:
            try:
                module.on_pdf_ready(file_id, created_by)
            except Exception:  # noqa: BLE001 - the PDF stays usable; the trade reports its own problem
                logging.getLogger(__name__).exception("Trade %s could not start after PDF %s was read", module.key, file_id)


def run_scale_changed_hooks(db, sheet, old_ppf, user) -> None:
    """Notify each trade bid on this sheet's project when the shared Sheet scale changes."""
    from app.models import Project

    project = db.get(Project, sheet.project_id)
    modules = of_project(project) if project else enabled()
    for module in modules:
        if module.on_scale_changed:
            module.on_scale_changed(db, sheet, old_ppf, user)


def run_item_changed_hook(db, sheet, item, action: str, user) -> None:
    """Notify the trade that owns `item`'s Classification whenever a shared TakeoffItem changes."""
    from app.models import Classification

    cls_row = db.get(Classification, item.classification_id)
    trade = (cls_row.trade if cls_row else None) or "drywall"
    module = get(trade)
    if module and module.on_item_changed:
        module.on_item_changed(db, sheet, item, action, user)
