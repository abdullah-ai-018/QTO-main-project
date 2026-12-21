"""What a trade is, as far as the shared platform is concerned.

The platform (upload, render, OCR, scale, viewer, assistant, AI limits, exports) never knows trade details. It asks the
trade module for them through this description. Every field except `key` and `label` is optional, so a new trade can
start with an almost empty module and grow."""

from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import APIRouter
from sqlalchemy.orm import Session

# The trade names the database accepts in its `trade` columns. A new trade is added here AND in trades/registry.py.
TRADE_KEYS = ("drywall", "flooring", "roofing")

READY = "ready"        # estimators can work in it
PLANNED = "planned"    # the box exists (route, folder, tests) but its features are not built yet


@dataclass(frozen=True)
class TradeModule:
    key: str                       # "drywall" - used in URLs, the `trade` column and ENABLED_TRADES
    label: str                     # "Drywall" - shown in the UI
    status: str = PLANNED          # READY | PLANNED
    export_slug: str = ""          # file name part: <project>_<export_slug>.xlsx  (default: <key>_takeoff)
    assistant_title: str = ""      # title of the floating assistant in this trade

    # Called lazily (the first time they are needed), so importing a trade module stays cheap and cannot loop.
    routers: Callable[[], list[APIRouter]] = lambda: []

    # Quantity summary of the whole project for this trade, one dict per line:
    #   {"trade", "condition", "kind", "quantity", "unit", "items", "details": {...}}
    # Used by the combined "all trades" export. None = the trade has nothing to export yet.
    summary_rows: Callable[[Session, object], list[dict]] | None = None

    # The trade's own downloads: format ("xlsx" | "csv" | "pdf") -> (bytes, media_type, file_name). None = not built yet.
    export: Callable[[Session, object, object, str], tuple[bytes, str, str]] | None = None

    # Runs after a PDF has been read (shared processing done): (file_id, created_by_user_id) -> None.
    on_pdf_ready: Callable[[str, str], None] | None = None

    # Extra database statements for this trade's own tables, applied by core/migrate.py. Idempotent SQL only.
    migrations: tuple[str, ...] = field(default_factory=tuple)

    def slug(self) -> str:
        return self.export_slug or f"{self.key}_takeoff"
