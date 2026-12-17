# Development

## Repository layout

```
backend/
  app/
    core/         settings, databases, the seeded account (no login), dependencies, migrations
    routers/      HTTP endpoints
    services/     documents, context, detection, ai, takeoff
    models.py     application tables
    worker.py     Celery tasks
  tests/          unit tests (tests/README.md lists them), integration/ scripts
  evals/          offline evaluation fixtures and thresholds (python -m evals.run --suite all)
  scripts/        tools that spend money or need client data
frontend/
  app/            Next.js routes
  components/     assistant, dashboard, layout, project, viewer
  lib/            API client, shared types, geometry, calculators, floor fill
  public/         Protake logo (mark and name), chatbot logo
docs/             this documentation
data/             client plan sets and benchmark output (git-ignored)
```

Where a new file goes: a route in `routers/`, the logic behind it in `services/<area>/`, a test in `tests/` named
after the module, a screen in `frontend/app/`, a reusable piece in `frontend/components/<area>/`. When a module is
added, add a row to `backend/tests/README.md` and a line to `ARCHITECTURE.md`.

## Tests and checks

```powershell
docker compose exec backend pip install -r requirements-dev.txt
docker compose exec backend sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q"   # the whole suite, offline, providers stubbed
Set-Location frontend
npm ci
npm run typecheck
npm test
```

Docker builds use `backend/requirements-constraints.txt` to retain the verified Python 3.12/Linux application and
OCR dependency versions. Update that file deliberately when upgrading dependencies; it is also used by the offline
CI job. The image upgrades pip before installing packages to include the package-installer security fixes.

Verification on 2026-12-15: the final full backend run passed 1,210 tests (one optional `PLAN_DIR` regression skipped).
The PostgreSQL text aggregation was also checked against every page/chunk/vector of an existing 200-page project;
the results matched exactly. On this local sample, ordered source aggregation reduced freshness-loading time from
12.6 to 6.8 seconds; compact streaming reduced extra vector-loading peak memory from about 108 to 42 MiB compared
with raw JSON-vector materialization. These are local measurements, not latency guarantees for every plan set.
All nine API integration scripts and both existing golden fixtures passed in an isolated, key-free Docker stack.
Frontend transport tests passed (4), production build/typecheck passed, and responsive browser testing confirmed
the narrow-screen canvas has usable height. A Roman Urdu A2 material question returned its saved cement-board
definition and sheet citation. Further external-provider accuracy tests require permission to send the PDF excerpts;
the offline checks and this one result do not establish accuracy on every architectural drawing.
Dependency scans found no known vulnerabilities in the final 106 Python packages or the frontend production
packages. Only pip changed version; all 105 application/OCR package versions matched the pre-update image.
The installer update includes fixes documented in the [pip security advisory](https://osv.dev/vulnerability/GHSA-qwm4-qh6w-59xr).

The tests need no API keys. They use an in-memory database and stub the model providers. Run `pytest` after any
change to the analysis, the takeoff, the chatbot or the upload; run `tsc` after any frontend change. Two tests of
the wall workflow check the order of model calls, which now run several at a time, so they compare sorted lists.

On Windows, if the OS temporary directory makes rendered fixture paths exceed the path limit, run pytest from
`backend` with `-p no:cacheprovider --basetemp=.pytest_cache/run` after creating `.pytest_cache` there. This keeps
fixture paths short and test output inside the ignored workspace cache.

Gotchas seen while developing:

- `docker compose restart` does not re-read `.env`; use `up -d --force-recreate`.
- Recreating a container loses `pip install -r requirements-dev.txt`; install again before testing.
- Restart the API and workers after a backend change with `docker compose restart backend worker renderer indexer`.
- A task that reads text or runs OCR belongs on the `indexing` queue (`INDEXING_TASKS` in `worker.py`), served by
  `indexer`; a worker started without `-Q` serves only the default `celery` queue.
- In Git Bash prefix Docker commands that take Linux paths with `MSYS_NO_PATHCONV=1`.
- There is no login. Tests and screens use the one seeded account (`APP_USER_EMAIL`, default `demo@example.com`).
- Demo data: `docker compose exec backend python -m app.seed`.
- A Celery prefork worker cannot start multiprocessing children; page rendering therefore starts independent
  processes (`render_worker.py`) instead.

## The design of the screens

One blue, `#1e4d78` (the colour of the top bars, the tool bar, buttons and headings), on white and a very light
grey. Small, minimal sizes: 12 to 14 px body text, 22 to 24 px page titles. Motion is quiet (cards rising in,
numbers counting up, a plan drawing itself) and stops under "reduce motion". The top bar with the Protake mark and name appears on every screen; the plan viewer's bar also
carries the plan name, previous and next plan, undo and redo, and Download.

The logo files are `frontend/public/protake-mark.png` and `protake-word.png` (white on transparent). Their sizes
are set in one block at the end of `frontend/app/globals.css`.

## Conventions

- Geometry measures, models only judge. A model never writes a number into the takeoff.
- Anything replaced is archived, not deleted (`archived_at`); every query for a project's files or sheets filters it.
- Money: every model call is recorded on its `ai_runs` row; `AI_DAILY_BUDGET_USD` stops new jobs.
- User-facing text avoids internal names (it says "analysis", not the name of a model provider).

## Where to look when changing something

| Change | Start at |
|---|---|
| A new endpoint | `backend/app/routers/<area>.py`, schemas in `schemas.py`, a row in [API.md](API.md) |
| How a legend line is read into faces and boards | `services/takeoff/materials.py`, then `tests/test_wall_materials.py`, `test_materials.py` |
| What Gemini decides for a silent legend | `services/ai/wall_decision.py`, called from `services/takeoff/wall_runs.py` (`attach_decision`) |
| Tag patterns, legend readers | `services/ai/wall_pipeline_providers.py` |
| Finding tags on plans | `services/ai/tag_locator.py`, `drawing_area.py` |
| The analysis order, retries, stages | `services/ai/wall_workflow.py`, `ai_tasks.py` |
| OCR | `services/documents/ocr_fallback.py`, `ocr.py`, `ocria.py` |
| The chatbot | `services/ai/qto_assistant.py` and the `assistant_*` modules ([CHATBOT.md](CHATBOT.md)) |
| A calculator in the viewer | `frontend/lib/calculators.ts` (the formulas) and `frontend/components/viewer/Calculators.tsx` (the windows); no backend |
| A viewer tool or panel | `frontend/components/viewer/` and the page `frontend/app/projects/[id]/sheets/[sheetId]/page.tsx` |

Deep dives: [PIPELINE.md](PIPELINE.md), [WALL_TAGS_AND_MATERIALS.md](WALL_TAGS_AND_MATERIALS.md), [CHATBOT.md](CHATBOT.md).

## Branches

`abdullah` is the working branch and `main` the stable branch. Run the tests before bringing work to `main`.
