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
class SharedProcessing:
    """What the shared processing of a PDF already worked out, handed to a trade so its own steps need not repeat it.

    A trade's steps run after render, page text, title blocks and OCR, and only for projects that chose that trade."""

    rendered: bool          # the pages exist and can be worked on
    render_failed: bool     # the render step failed, so a step that needs pages never ran
    pages: dict[str, int]   # sheet id -> its page number in the PDF, for messages like "page 3 and 7"
    overdue: bool           # nothing has been saved for a while, so a silent step counts as stuck rather than running

    @property
    def count(self) -> int:
        """How many pages a trade's steps have to get through."""
        return len(self.pages)

    def waiting(self, key: str, label: str) -> dict:
        """The step to show while the pages are not ready: failed if the render failed, else still waiting."""
        if self.render_failed:
            return {"key": key, "label": label, "state": "failed", "message": "Not run: the PDF could not be read."}
        return {"key": key, "label": label, "state": "running", "message": "Waiting for the pages to render"}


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

    # Runs in the same DB transaction when a shared Sheet scale changes: (db, sheet, old_ppf, user) -> None.
    on_scale_changed: Callable[[Session, object, object, object], None] | None = None

    # Runs in the same DB transaction when a shared TakeoffItem belonging to this trade changes:
    # (db, sheet, item, action, user) -> None.
    on_item_changed: Callable[[Session, object, object, str, object], None] | None = None

    # The trade's own steps in a PDF's processing gate, after the shared ones (render, page text, title blocks, OCR):
    # (db, plan_file) -> [{"key", "label", "state", "message"}]. Only runs for projects that chose this trade.
    # None = the trade needs nothing of its own, so a PDF is ready for it as soon as the shared steps are done.
    processing_steps: Callable[[Session, object], list[dict]] | None = None

    # Ordered trade-specific processing pipeline stages executed after shared PDF processing:
    # tuple of (stage_key, stage_label).
    trade_pipeline_stages: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    # Real backend trade pipeline executor:
    # (db, plan_file, project, created_by, stage_runner) -> None.
    run_trade_pipeline: Callable[..., None] | None = None

    # Extra database statements for this trade's own tables, applied by core/migrate.py. Idempotent SQL only.
    migrations: tuple[str, ...] = field(default_factory=tuple)

    def slug(self) -> str:
        return self.export_slug or f"{self.key}_takeoff"
