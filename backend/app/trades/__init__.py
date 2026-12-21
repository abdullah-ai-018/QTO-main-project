"""Trades: one folder per trade (drywall, flooring, roofing, ...), each a separate box.

HOW THIS PACKAGE IS ORGANISED
    base.py       what every trade must provide (the TradeModule description)
    registry.py   the list of trades, and ENABLED_TRADES from .env
    drywall/      the drywall trade (the original product)
    flooring/     the flooring trade
    roofing/      the roofing trade

RULES (checked by tests/test_trade_boundaries.py)
    1. A trade never imports another trade.
    2. Shared code (core/, routers/, services/ ...) reaches a trade only through the registry, never by importing it.
       The few older exceptions are listed in trades/BOUNDARY_ALLOWLIST.txt; that list may only get shorter.
    3. A trade's data carries its trade name (`trade` column, see models.py), so one trade never reads or deletes another's.
    4. Everything a trade needs lives in its own folder, and its tests carry its name (tests/trades/<trade>/).

ADDING A TRADE: see trades/README.md.
"""
