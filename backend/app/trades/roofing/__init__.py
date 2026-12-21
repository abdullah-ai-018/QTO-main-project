"""The roofing trade. Status: PLANNED (the box exists; its features are built by its own engineer).

Everything for roofing lives in this folder: its router, rules, AI prompts, export, questions, models and migrations.
It must not import another trade (tests/test_trade_boundaries.py). See trades/README.md for the checklist."""

from app.trades.base import PLANNED, TradeModule


def _routers():
    from app.trades.roofing.router import router

    return [router]


MODULE = TradeModule(key="roofing", label="Roofing", status=PLANNED, export_slug="roofing_takeoff",
                     assistant_title="Roofing project assistant", routers=_routers)
