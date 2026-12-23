"""The flooring trade: floor areas, wall base, transition strips, wall tile and thresholds, measured off the finish plan.

Status: READY. Rooms and their finishes are proposed from the drawings (analyze.py) for the estimator to check; every
tool also works by hand.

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


def _run_job(run_id: str) -> None:
    from app.trades.flooring.jobs import run_takeoff

    run_takeoff(run_id)


# READY: an estimator can accept proposed rooms or measure by hand, and download the result.
MODULE = TradeModule(key="flooring", label="Flooring", status=READY, export_slug="flooring_takeoff",
                     assistant_title="Flooring project assistant",
                     on_pdf_ready=_on_pdf_ready,  # page kinds and verified scales, on jobs without drywall
                     routers=_routers, run_job=_run_job,  # Run Takeoff
                     summary_rows=_summary_rows, export=_export)
