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
