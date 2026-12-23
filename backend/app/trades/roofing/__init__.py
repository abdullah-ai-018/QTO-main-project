"""Roofing trade package."""

from app.trades.base import READY, TradeModule
from app.trades.roofing import models as _models  # noqa: F401 - register roofing_* tables on Base.metadata
from app.trades.roofing.migrations import ROOFING_MIGRATIONS


def _routers():
    from app.trades.roofing.router import router

    return [router]


def _summary_rows(db, project):
    from app.trades.roofing.export import summary_rows

    return summary_rows(db, project)


def _export(db, project, user, fmt):
    from app.trades.roofing.export import export

    return export(db, project, user, fmt)


def _check_pages(file_id, created_by):
    from app.trades.roofing.processing import check_pages

    return check_pages(file_id, created_by)


def _on_scale_changed(db, sheet, old_ppf, user):
    from app.trades.roofing.calculations import invalidate_on_scale_change

    return invalidate_on_scale_change(db, sheet, old_ppf, user)


def _on_item_changed(db, sheet, item, action, user):
    from app.trades.roofing.calculations import sync_item_hook

    return sync_item_hook(db, sheet, item, action, user)


def _run_trade_pipeline(db, plan, project, created_by, runner):
    from app.trades.roofing.processing import run_pipeline

    return run_pipeline(db, plan, project, created_by, runner)


from app.trades.roofing.processing import ROOFING_PIPELINE_STAGES  # noqa: E402


MODULE = TradeModule(
    key="roofing",
    label="Roofing",
    status=READY,
    export_slug="roofing_takeoff",
    assistant_title="Roofing project assistant",
    routers=_routers,
    summary_rows=_summary_rows,
    export=_export,
    on_pdf_ready=_check_pages,
    trade_pipeline_stages=ROOFING_PIPELINE_STAGES,
    run_trade_pipeline=_run_trade_pipeline,
    on_scale_changed=_on_scale_changed,
    on_item_changed=_on_item_changed,
    migrations=ROOFING_MIGRATIONS,
)
