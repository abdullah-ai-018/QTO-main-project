"""The drywall trade: walls, wall types, heights, boards, studs, mud, tape, screws.

This file only DESCRIBES the trade (see trades/base.py). Importing it must stay cheap: the real code is in the sub-packages
and is loaded when the trade is first used.

    routers/     wall workflow, wall takeoff (runs, build, heights, double trace), training data
    ai/          wall pipeline, wall decisions, section heights
    detection/   wall detection from vectors / raster, tag symbols
    takeoff/     quantities and materials (boards, studs, ...), wall runs
    hooks.py     what happens after a PDF has been read
    export.py    drywall downloads (the original Excel / CSV / PDF)
"""

from app.trades.base import READY, TradeModule


def _routers():
    from app.trades.drywall.routers import training, wall_takeoff, walls

    return [walls.router, training.router, wall_takeoff.router]


def _on_pdf_ready(file_id: str, created_by: str) -> None:
    from app.trades.drywall.hooks import start_uploaded_wall_catalog

    start_uploaded_wall_catalog(file_id, created_by)


def _summary_rows(db, project):
    from app.trades.drywall.export import summary_rows

    return summary_rows(db, project)


def _export(db, project, user, fmt):
    from app.trades.drywall.export import export

    return export(db, project, user, fmt)


def _processing_steps(db, plan, shared):
    from app.trades.drywall.processing import steps

    return steps(db, plan, shared)


def _run_trade_pipeline(db, plan, project, created_by, runner):
    from app.trades.drywall.processing import run_pipeline

    return run_pipeline(db, plan, project, created_by, runner)


from app.trades.drywall.processing import DRYWALL_PIPELINE_STAGES  # noqa: E402


MODULE = TradeModule(key="drywall", label="Drywall", status=READY, export_slug="drywall_takeoff",
                     assistant_title="Drywall project assistant", routers=_routers, on_pdf_ready=_on_pdf_ready,
                     summary_rows=_summary_rows, export=_export, processing_steps=_processing_steps,
                     trade_pipeline_stages=DRYWALL_PIPELINE_STAGES, run_trade_pipeline=_run_trade_pipeline)
