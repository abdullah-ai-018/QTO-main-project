# Trade developer guide

For every engineer who builds or fixes a trade (drywall, flooring, roofing, and the ones after). Read this first, then
`backend/app/trades/README.md`, `frontend/trades/README.md` and `docs/ARCHITECTURE_TRADES.md`.

## 1. The idea in one picture
```
SHARED PLATFORM (one time per project, same for every trade)
  upload PDF -> render -> OCR -> context -> scale -> page classification
  viewer tools, assistant engine, AI limits, downloads framework

TRADES (each its own folder, tests, routes, data)
  drywall/      flooring/      roofing/      ...
```
A GC project is uploaded once. The shared steps run once. Then different people open the same PDF, each in their own
trade, and work at the same time without touching each other's data.

## 2. Where your code lives
| Layer | Backend | Frontend |
|---|---|---|
| Your trade (you own it) | `backend/app/trades/<trade>/` | `frontend/trades/<trade>/` |
| Your trade's tests | `backend/tests/trades/<trade>/` | next to your components |
| Shared (careful) | `core/ routers/ services/ models.py` | `components/ lib/ app/` |

Inside `backend/app/trades/<trade>/`: `__init__.py` (the `TradeModule`), `router.py` (routes under `/trades/<trade>/`),
`rules.py`, `prompts.py`, `ai.py`, `questions.py`, `export.py`, `models.py` (tables named `<trade>_*`), `migrations.py`.
Create only what you need.

## 3. The five rules (tests enforce them)
1. **A trade never imports another trade.** Flooring cannot import drywall. Shared helpers go to shared code.
2. **Shared code never imports a trade directly.** It asks `app/trades/registry.py`. Old exceptions are listed in
   `backend/app/trades/BOUNDARY_ALLOWLIST.txt`; that list may only get shorter.
3. **Your rows carry your trade.** Every row you write into a shared table has `trade="<trade>"`, and every query you
   write filters with `app/core/trade_scope.py` (`conditions_of`, `items_of`). Drywall is the default, so forgetting the
   filter shows drywall data in your screen.
4. **Names are namespaced.** `dedupe_key`, fact keys and open-question keys start with `<trade>.` (for example
   `flooring.room.101`). The unique constraints do not include the trade, so two trades using the same key would collide.
5. **Old drywall import paths are one-line shim files.** Do not put code in them, and do not move drywall files again
   without the drywall owner.

Run `cd backend && python -m pytest tests/test_trade_boundaries.py -q` before every push.

## 4. Add a trade, step by step
Backend
1. Copy `trades/flooring/__init__.py` to `trades/<trade>/__init__.py` and set `MODULE = TradeModule(key=..., label=...)`.
2. Add the key to `TRADE_KEYS` in `trades/base.py`, the module to `ALL` in `trades/registry.py`, and the key to the
   `Literal` in `schemas.ClassificationIn`/`ClassificationOut` if it is not there.
3. Routes: `router.py` with prefix `/trades/<trade>`. The registry mounts it for you; do not edit `main.py`.
4. Your own tables go in `models.py` (name `<trade>_*`), their SQL (idempotent: `IF NOT EXISTS`) in `migrations.py`,
   listed in `TradeModule.migrations`.
5. Downloads: implement `summary_rows(db, project)` (rows `{"trade","condition","kind","quantity","unit","items","details"}`)
   and `export(db, project, user, fmt)`. They give you `?trade=<trade>` and your sheet in `?trade=all` for free.
6. Work to run after upload: `on_pdf_ready(file_id, user_id)`.
7. Open questions and facts: write `questions.py`, use the `<trade>.` namespace.
8. Tests in `backend/tests/trades/<trade>/`. Add a test that your queries never return another trade's rows.

Frontend
1. Create `frontend/trades/<trade>/<Trade>Workspace.tsx`. Build it from the shared viewer (`components/viewer/*`) plus your
   own panels and popups in `frontend/trades/<trade>/components/`.
2. In `frontend/trades/registry.ts` set `Workspace` to a `dynamic(() => import("./<trade>/<Trade>Workspace"), { ssr: false })`
   and `status: "ready"`. Same for `status` in your backend `MODULE`.
3. Links to a plan: always `sheetHref(projectId, sheetId, trade)` from `lib/routes.ts`. Never write the path by hand.
4. Every API call for your data passes `?trade=<trade>` (conditions, items, exports, facts).
5. Browser storage keys you add start with your trade name.

## 5. Working together without conflicts
- One branch per engineer or trade (for example `flooring/<your-name>`). Do not push to `main` or `dev` directly.
- You may edit only your own trade folders. If you need a change in shared code, make it a **separate small commit/PR**
  and ask the owner of shared code to review it. Prefer adding a hook to `TradeModule` over importing your trade into
  shared code.
- Never change a shared database column or constraint without telling everyone. Migrations must be idempotent.
- Do not rename or move drywall files. Do not touch `trades/drywall/` from another trade.
- Turn a trade on or off in `.env` with `ENABLED_TRADES=drywall,flooring` (drywall always stays on).
- Recommended: a `CODEOWNERS` file with one owner per trade folder (not created yet).

## 6. Run and test
```
cd backend && python -m pytest tests -q -W ignore -p no:warnings      # all backend tests
cd frontend && npx tsc --noEmit                                         # frontend type check
docker compose up -d --build                                            # whole app (frontend :3000, API :8000)
```
Before you push: full backend tests pass, `tsc` clean, boundary tests pass, and a quick check that drywall still works
(open a project, open a sheet at `/projects/ID/drywall/sheets/SHEET`, draw a wall, download the Excel).

## 7. Known limits you must plan around (not hidden)
1. The "PDF ready" gate (`processing_state`) still counts the drywall wall-catalog step. Before your trade depends on it,
   split shared steps from trade steps.
2. `ai_tasks.run_ai_job` only runs the drywall AI job kinds. A new trade with its own AI jobs needs a dispatch hook (or its
   own task) there.
3. `routers/rooms_doors.py` (detect rooms, apply rooms) was written for drywall: it creates its AI run with the default
   trade, and apply does not check the trade. Pass a trade through before flooring uses it.
4. `Sheet.wall_height_ft`, `walls_complete` and `project.settings` are drywall data on shared rows. Keep your own
   per-trade data in your own tables or under `project.settings["trades"][<trade>]` (not built yet).
5. The scale of a sheet is shared by all trades. Changing or unverifying it affects everyone.
6. Real login, `project_members` and trade-wise permission are design only (see `docs/ARCHITECTURE_TRADES.md`). Today the API
   runs as one user.
7. `DrywallWorkspace.tsx` is one large screen. Your workspace should compose the shared viewer; do not copy it.

## 8. Definition of done for a trade feature
- Works only inside your trade folders (plus any reviewed shared change).
- Data tagged with your trade; another trade's data never appears in your screen or your download.
- Tests added, whole suite green, boundary tests green, drywall still works.
- Your download works alone and inside `?trade=all`.
- Anything the tool is unsure about becomes an **open question for the estimator**, never a silent guess.
