# Development

## Repository layout

```
backend/
  app/
    core/         settings, database, auth, dependencies, migrations
    routers/      HTTP endpoints
    services/     documents, context, detection, ai, takeoff
    models.py     application tables
    worker.py     Celery tasks
  tests/          unit tests (tests/README.md lists them), integration/ scripts
  evals/          offline evaluation fixtures and thresholds
  scripts/        tools that spend money or need client data
frontend/
  app/            Next.js routes
  components/     assistant, layout, project, viewer
  lib/            API client, shared types, geometry, floor fill
  public/         Protake logo (mark and name), login photo, chatbot logo
docs/             this documentation
data/             client plan sets and benchmark output (git-ignored)
```

Where a new file goes: a route in `routers/`, the logic behind it in `services/<area>/`, a test in `tests/` named
after the module, a screen in `frontend/app/`, a reusable piece in `frontend/components/<area>/`. When a module is
added, add a row to `backend/tests/README.md` and a line to `ARCHITECTURE.md`.

## Tests and checks

```powershell
docker compose exec backend pip install -r requirements-dev.txt
docker compose exec backend python -m pytest -q          # about 400 tests, offline, providers stubbed
docker compose exec frontend npx tsc --noEmit            # type check
```

The tests need no API keys. They use an in-memory database and stub the model providers. Run `pytest` after any
change to the analysis, the takeoff, the chatbot or the upload; run `tsc` after any frontend change. Two tests of
the wall workflow check the order of model calls, which now run several at a time, so they compare sorted lists.

Gotchas seen while developing:

- `docker compose restart` does not re-read `.env`; use `up -d --force-recreate`.
- Recreating a container loses `pip install -r requirements-dev.txt`; install again before testing.
- The workers (`worker`, `indexer`) do not hot-reload; restart them after a backend change.
- A task that reads text or runs OCR belongs on the `indexing` queue (`INDEXING_TASKS` in `worker.py`), served by
  `indexer`; a worker started without `-Q` serves only the default `celery` queue.
- In Git Bash prefix Docker commands that take Linux paths with `MSYS_NO_PATHCONV=1`.
- The `.test` email domain is rejected by the email validator; use `example.com` for test accounts.
- A Celery prefork worker cannot start multiprocessing children; page rendering therefore starts independent
  processes (`render_worker.py`) instead.

## The design of the screens

One blue, `#1e4d78` (the colour of the top bars, the tool bar, buttons and headings), on white and a very light
grey. Small, minimal sizes: 12 to 14 px body text, 22 to 24 px page titles. Motion is quiet (cards rising in,
numbers counting up, a plan drawing itself) and stops under "reduce motion". The login page is the only place with
a photo. The top bar with the Protake mark and name appears on every screen after login; the plan viewer's bar also
carries the plan name, previous and next plan, undo and redo, and Download.

The logo files are `frontend/public/protake-mark.png` and `protake-word.png` (white on transparent). Their sizes
are set in one block at the end of `frontend/app/globals.css`.

## Conventions

- Geometry measures, models only judge. A model never writes a number into the takeoff.
- Anything replaced is archived, not deleted (`archived_at`); every query for a project's files or sheets filters it.
- Any list returned to the user hides what the user should not see (members only see their projects).
- Money: every model call is recorded on its `ai_runs` row; `AI_DAILY_BUDGET_USD` stops new jobs.
- User-facing text avoids internal names (it says "analysis", not the name of a model provider).

## Branches and merging

| Branch | Use |
|---|---|
| `abdullah` | Working branch |
| `dev` | Same code as `abdullah`, for developers who clone |
| `main` | Stable branch |

`main` once received edits to an older wall pipeline (`wall_ai.py`, `wall_trace.py`, a vision DeepSeek client)
while `abdullah` replaced that pipeline with the Jev catalog-first analysis and deleted those files. Merging them
conflicts on `config.py`, `llm.py`, `vision_providers.py`, `.env.example`, the two deleted files and their tests.
The rule used to resolve it: keep the `abdullah` version of everything the new analysis touches, and take from
`main` only the independent additions (`detection/tag_symbols.py` and its hook in `wall_detect.py`,
`takeoff/markup_pdf.py` label fitting, `evals/markup_truth.py`, `scripts/eval_walls_vs_markups.py` and their tests).

Merge `main` into `abdullah` first, run the tests, and only then bring `main` forward (fast-forward), so `main`
never breaks.

## What changed recently

| Area | Change |
|---|---|
| Takeoff | Wall tracing with per-side materials, double trace, same-board detection, red "double sided" mark |
| Viewer | Tool bar, gallery, download menu, right-click menus, fill floor, copy and paste, undo, minimisable panel |
| Screens | One blue theme, Protake branding, projects and project pages redesigned |
| Chatbot | Answers from traced walls; floor, deck and ceiling heights; summary fallback; always light |
| Upload | PDF checks, replaced copies archived, per-page recovery, live sync between users |
| Speed | Pages rendered in parallel and overlapped with saving; model calls sent four at a time |
| Cleanup | Dead components, CSS and functions removed |
| Sides | One-sided, same board on both faces and different boards read from the legend (`materials.legend_faces`); board counted per face; the double-sided signal only for different boards |
| Marks | Numbered wall tags (1, 10) marked where printed alone and confirmed by Jev |
| Safety | Replace PDF keeps the old PDF until the new one is ready; any error on one page no longer stops the analysis |
| Chatbot | Whole-value and unit checks on every number; each answer's AI cost booked in `ai_runs` (kind `assistant`) and held to the daily budget |
| Chatbot (2) | Hybrid search: keyword + meaning (embeddings in `context_chunks`, `context/semantic.py`); drywall word checks with negation |
| Marks (2) | Only wall tags: the notes/title column is never marked and a callout Jev rejects is left out |
| Tracing | The wall type is picked from the nearest tag (or the last type used); Enter saves |
| Heights | `GET /sheets/{id}/heights` lists every height for the floor (floor to floor, deck, ceiling, named heights), no model call |
| Revisions | Same PDF again = earlier copy restored (no re-read); revised PDF takes over heights, scale, walls by sheet number; delete is reversible |
| Openings | Doors and windows are never cut out of the board |
| Screens | One-column tool rail with actions, four-step guide, light/dark theme, logo loading screen |
