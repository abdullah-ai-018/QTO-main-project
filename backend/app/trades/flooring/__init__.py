"""The flooring trade. Status: PLANNED (the box exists; its features are built by its own engineer).

Everything for flooring lives in this folder: its router, rules, AI prompts, export, questions, models and migrations.
It must not import another trade (tests/test_trade_boundaries.py). See trades/README.md for the checklist."""

from app.trades.base import PLANNED, TradeModule


def _routers():
    from app.trades.flooring.router import router

    return [router]


MODULE = TradeModule(key="flooring", label="Flooring", status=PLANNED, export_slug="flooring_takeoff",
                     assistant_title="Flooring project assistant", routers=_routers)
