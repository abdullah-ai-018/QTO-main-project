# Adding or fixing a trade (backend)

Each trade is a folder in `app/trades/<trade>/` and is described by one `TradeModule` (`base.py`) in its `__init__.py`.
The platform (upload, render, OCR, scale, assistant, AI limits, downloads) asks the module; it never knows trade details.

## Add a trade
1. `app/trades/<trade>/__init__.py` with `MODULE = TradeModule(...)` (copy `flooring/__init__.py`).
2. Add the module to `registry.py` and the key to `TRADE_KEYS` (`base.py`) and the `Literal` in `schemas.ClassificationIn`.
3. Put its code in its folder: `router.py` (routes under `/trades/<trade>/`), `rules.py`, `prompts.py`, `questions.py`,
   `export.py` (`summary_rows`, `export`), `models.py` (tables named `<trade>_*`), `migrations.py` (idempotent SQL, listed in
   `TradeModule.migrations`).
4. Rows in shared tables carry `trade="<trade>"`, every query filters with `app/core/trade_scope.py`, `dedupe_key` and fact
   keys start with `<trade>.`.
5. Tests: `tests/trades/<trade>/test_<trade>_*.py`.
6. Frontend: see `frontend/trades/README.md`.

## Fix a trade
Everything to change is in that trade's folder. If a fix needs a change outside it, the shared code is missing a hook:
add the hook to `TradeModule` instead of importing the trade.

## Switch a trade off
`ENABLED_TRADES=drywall,flooring` in `.env` (drywall always stays on). The trade's routes are not mounted, its download is
skipped and the UI does not offer it.

## Rules (tests enforce them)
- A trade never imports another trade.
- Shared code never imports a trade; it uses `registry`. Old exceptions: `BOUNDARY_ALLOWLIST.txt` (can only shrink).
- The old drywall import paths (`app/services/ai/wall_workflow.py` ...) are one-line files that point to the same module
  as `app/trades/drywall/...`. Do not put code in them.


## A project is bid on some trades, not all of them

`projects.trades` holds the trades an estimator ticked when the job was created (`["drywall", "flooring"]`). It is
never empty: `registry.clean()` drops anything unknown or switched off and falls back to drywall. Projects made
before the column existed were backfilled with the trades they already held work for.

Inside a project, follow `registry.of_project(project)`, not `registry.enabled()`. `enabled()` is the catalogue a NEW
job may pick from; `of_project()` is what this job actually chose. Taking a trade off a job only stops it being
offered: nothing measured is deleted, and it comes back if the trade is ticked again.

## A trade's own processing steps

The shared processing of a PDF (render, page text, title blocks, OCR) is the same for every trade and lives in
`services/documents/pdf_processing.py`. After it, each trade the project is bid on adds its own steps:

```python
# app/trades/<trade>/processing.py
def steps(db, plan, shared: SharedProcessing) -> list[dict]:
    return [{"key": "...", "label": "...", "state": "done|running|failed", "message": "..."}]

# app/trades/<trade>/__init__.py
MODULE = TradeModule(..., processing_steps=_processing_steps)
```

`SharedProcessing` carries what the shared steps already worked out (`rendered`, `render_failed`, `pages`, `overdue`),
so a trade never redoes that work. Drywall owns `classify` and `wall_tags`. Flooring and roofing declare none, so for
them a PDF is ready as soon as the shared steps are done - and they say so rather than showing a step that does
nothing. A trade that raises never locks the PDF: its step is reported as failed and the pages still open.

Every trade sees every page of the set: a trade never narrows the sheet list.
