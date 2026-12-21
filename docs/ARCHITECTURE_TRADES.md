# Multi-trade architecture

Protake is one platform with separate trade boxes (drywall today; flooring and roofing next).

```
SHARED PLATFORM  (one time per project, same for every trade)
  upload PDF -> render -> OCR -> context -> scale -> page classification        "shared ready"
  viewer tools (ruler, area, trace, count, cutout, clean view), assistant engine, AI limits, reaper, downloads framework

TRADES  (each its own folder, tests, routes, data)
  drywall/   flooring/   roofing/     (more later: copy a folder, add one line to the registry)
```

Several estimators can work on the same project at the same time, each in their own trade, on the same PDF.

## Folder structure

```
backend/app/
  core/                 shared: auth, db, deps, limits, migrate, trade_scope.py (one-trade query helpers)
  routers/              shared routes (+ trades.py: GET /trades)
  services/             shared services (+ exports.py: per-trade and all-trades downloads)
  trades/
    base.py registry.py README.md BOUNDARY_ALLOWLIST.txt
    drywall/            routers/ ai/ detection/ takeoff/ hooks.py export.py   (the original code, moved here)
    flooring/           router.py README.md   (planned)
    roofing/            router.py README.md   (planned)
  (old paths such as services/ai/wall_workflow.py stay as one-line files pointing to the moved module)
backend/tests/
  test_*.py             shared tests and the existing drywall tests (unchanged)
  trades/<trade>/       tests of each trade's own box
frontend/
  app/projects/[id]/[trade]/sheets/[sheetId]/page.tsx   plan screen per trade
  app/projects/[id]/sheets/[sheetId]/page.tsx           old address: redirects to /drywall/
  components/ lib/      shared UI and helpers (lib/routes.ts: sheetHref, useTrade)
  trades/               types.ts registry.ts TradeWorkspace.tsx PlannedTrade.tsx drywall/ (flooring/ roofing/ later)
```

## Data

| Table | Trade-owned? |
|---|---|
| users, projects, plan_files, sheets (image, scale, number, title), markups, document context | shared |
| classifications, ai_runs, open_questions, project_facts | `trade` column, default `drywall` |
| takeoff_items | belongs to the trade of its condition |
| wall_pages, wall_instances, wall_labels, wall_type_colors, section_height_results | drywall's own tables |
| new trade tables | named `<trade>_*`, created by `trades/<trade>/migrations.py` |

Existing rows are drywall (column default), so current projects are unchanged. Unique keys do not include the trade, so a
new trade starts every `dedupe_key` and fact `key` with its name (`flooring.`).

## Downloads

`/projects/{id}/export.{xlsx,csv,pdf}` is drywall exactly as before. `?trade=flooring` is that trade's own download
(409 until built). `?trade=all` puts every trade in one file: Excel (summary sheet + one sheet per trade), CSV (Trade column),
PDF (each trade's pages one after the other).

## People and permissions (design, not built yet)

Planned table `project_members(project_id, user_id, trade, role)`. The check goes into `core/deps.py` (`get_project`,
`get_sheet`, `get_file`, `get_classification`, `get_item`), the one place every project object is loaded. A user with trade
`roofing` can read the shared sheets and read/write roofing rows only. Real login (the API currently runs as one seeded
user) comes first. Concurrency: add `updated_at/updated_by/version` to sheets, classifications and takeoff items and
refuse a PATCH with an old version; replace the project-wide `FOR UPDATE` (walls router) with one per (project, trade).

## Known debt (tracked, not hidden)

1. `DrywallWorkspace.tsx` is still one 1.7k-line screen; flooring/roofing build their own `Workspace` from the shared
   viewer. Shared pieces inside it move out as the second trade needs them.
2. The "PDF ready" gate (`processing_state`) still counts the drywall wall-catalog step; it must be split into shared steps
   and trade steps before a trade other than drywall relies on it.
3. Shared code that imports drywall code through the old paths: `app/trades/BOUNDARY_ALLOWLIST.txt` (only shrinks).
4. `Sheet.wall_height_ft`, `walls_complete` and `project.settings` are drywall data stored on shared rows; they move to
   per-trade storage when a second trade needs similar fields.
5. Scale is shared by all trades: changing or unverifying it affects everyone (by design; log it as a fact).
