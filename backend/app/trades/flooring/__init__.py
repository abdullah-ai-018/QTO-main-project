"""The flooring trade: floor areas, wall base, transition strips, wall tile and thresholds, measured off the finish plan.

Status: READY for manual takeoff. Room detection and finish-schedule reading are not built yet.

Everything for flooring lives in this folder: its router, rules, AI prompts, export, questions, models and migrations.
It must not import another trade (tests/test_trade_boundaries.py). See trades/README.md for the checklist."""

from app.trades.base import READY, TradeModule


def _routers():
    from app.trades.flooring.router import router

    return [router]


def _summary_rows(db, project):
    from app.trades.flooring.export import summary_rows

    return summary_rows(db, project)


def _export(db, project, user, fmt):
    from app.trades.flooring.export import export

    return export(db, project, user, fmt)


def _on_pdf_ready(file_id: str, created_by: str) -> None:
    from app.trades.flooring.processing import check_pages

    check_pages(file_id, created_by)


from app.trades.flooring.processing import FLOORING_PIPELINE_STAGES


def _run_trade_pipeline(db, plan, project, created_by, runner):
    from app.trades.flooring.processing import run_pipeline

    return run_pipeline(db, plan, project, created_by, runner)


# READY: an estimator can measure a whole floor by hand and download it. Finding rooms automatically and reading the
# finish schedule are the next pieces; /trades/flooring/status says plainly which of them work.
MODULE = TradeModule(key="flooring", label="Flooring", status=READY, export_slug="flooring_takeoff",
                     assistant_title="Flooring project assistant",
                     on_pdf_ready=_on_pdf_ready,
                     trade_pipeline_stages=FLOORING_PIPELINE_STAGES,
                     run_trade_pipeline=_run_trade_pipeline,
                     routers=_routers,
                     summary_rows=_summary_rows, export=_export)
