# Protake: AI-assisted drywall takeoff

Protake (repository `QTO-main-project`, "ContractorList Pro") turns an architectural PDF plan set into a drywall
takeoff. It reads the wall types printed in the drawings, finds the wall tags (A1, A2, B-17 ...) on the floor plans,
and lets an estimator trace walls on the plan. The app counts length, wall area, board, studs, track, screws, tape and
joint compound from the wall type's legend text and the floor's wall height. The estimator decides; every number comes
from geometry and the printed legend, never from a model.

**Who uses it:** drywall estimators (and the QA reviewer who gets the Excel file). There is no login, no teams and no
roles in the screens: the app runs as one seeded account, so run it only on a machine or network you trust.

## Contents

- [The user-visible flow](#the-user-visible-flow)
- [The screens](#the-screens)
- [Quick start](#quick-start)
- [Folder map](#folder-map)
- [Configuration](#configuration)
- [Testing](#testing)
- [Documentation](#documentation)
- [Security and privacy](#security-and-privacy)

## The user-visible flow

1. **Upload a PDF.** The file is checked (password, damage, size, page limit), stored, and each page is rendered as a
   sheet image. A popup lists the steps while it works.
2. **Page text, and OCR only where needed.** Each page's text layer is saved to a separate context database. A page
   with almost no text that matters (a scan, or text drawn as lines) is read with OCR: PaddleOCR first, then a second
   engine (OCRia-nano-1) if the first fails, times out or finds nothing. A page nobody could read shows a **Retry OCR**
   button; the rest of the PDF keeps processing in the background while that page is waiting.
3. **Analysis.** Jev (TypeSafe) classifies every page (floor plan, wall schedule, legend, detail, other) and reads the
   wall legends. Gemini is used for smaller jobs (deciding sides and boards when a legend is silent, measuring a
   height from a section on request). Claude verifies tag marks.
4. **Wall legend and tags.** Each wall type (tag, printed description, source sheet) goes into a catalog. Every catalog
   tag is then located on every floor plan: PDF text first, OCR text second, the picture third.
5. **Scale.** The printed scale of each floor plan is read from the PDF and verified automatically when it is
   unambiguous. A scan, or a plan with several or no scales, is set by hand: pick a standard scale or calibrate on a known length.
6. **Trace walls.** The estimator picks the Wall tool and traces a wall. A dialog opens: colour, wall type from the
   legend (the nearest printed tag is already suggested), height, then **Save** (or Enter). If the legend leaves a
   face's material unknown, a small panel asks only about that face.
7. **Heights, materials, quantities.** Heights come from the legend hint, the saved section heights, the floor's
   printed heights or a typed value. A wall can be split into parts with their own heights and can be double traced
   (a different board on each face). The app counts board, sheets, studs, track, screws, tape and mud.
8. **Export.** The Excel QA workbook, a CSV, and an annotated PDF of the plans.

The QTO Assistant (the round logo bottom-right of a project) answers questions from the saved PDF text, the wall
catalog, the tag marks and the traced walls. See [docs/CHATBOT.md](docs/CHATBOT.md).

## The screens

| Route | What it is |
|---|---|
| `/` | Redirects to `/home` (no login) |
| `/home` | Start a new project and upload plans (drop a PDF anywhere on the page) |
| `/projects` | Project list with the new-project form |
| `/takeoffs` | Every project's progress: PDFs, sheets, floor plans, scales verified, wall tags, walls traced, length, status |
| `/quantities` | Walls traced and length per project, with Excel, CSV and annotated PDF downloads |
| `/projects/[id]` | One project: tabs **Sheets** (PDFs, analysis, per-page OCR state), **Wall types & conditions**, **Quantities & export** |
| `/projects/[id]/sheets/[sheetId]` | The plan viewer |
| `/projects/[id]/compare` | Compare two versions of a drawing |

The home pages share a left menu (Home, Projects, Takeoffs, Quantities) fed by `GET /dashboard`.

### The plan viewer

| Part | Contents |
|---|---|
| Top | Header with the menu row (Project, Plans, Assemblies menus; Takeoff, Quantities, BOQ, Reports, Analytics), plan name, previous and next plan, undo and redo, Download |
| Left rail | Home, **Pages**, **Layers**, **Elements**, **Sets** lists, plan gallery, and **Calculators** (floating, movable calculator windows: see `frontend/lib/calculators.ts` and `frontend/components/viewer/Calculators.tsx`) |
| Tools bar | Select, zoom, cutout, set scale, note, pen, highlighter, pan, measure, area, count, length (wall), perimeter, polygon, fill floor, auto count of wall tags, scale menu, full screen |
| Right panel | **Takeoff** tab (analysis state, scale, the wall types list, quantities of this plan) and **Walls** tab (floor plans with every traced wall, its materials and floor totals) |
| Bottom | The **quantity drawer**: a draggable table with filters, grouping, columns, totals and exports |

Right-click a wall for its menu (materials, double trace, split heights, remove). Tool shortcuts are listed in the
viewer's help (V select, L wall, M measure, K set scale, F fill floor, and so on).

## Quick start

Requirements: Docker with Docker Compose, and API keys for the providers you want.

```sh
cp .env.example .env        # then add your keys (see Configuration)
docker compose up --build
```

Open [http://localhost:3000](http://localhost:3000). The API is on [http://localhost:8000](http://localhost:8000)
(interactive docs at `/docs`). Create a project, upload a PDF, wait for the popup to finish, open a floor plan.

Compose starts: `db` (application PostgreSQL), `context-db` (page-text PostgreSQL), `redis`, `backend` (FastAPI),
`worker` (queue `celery`, wall analysis), `renderer` (queue `render`, page rendering), `indexer` (queue `indexing`,
page text, OCR and embeddings) and `frontend` (Next.js, built then served). After changing backend code run
`docker compose restart backend worker renderer indexer`. After changing frontend code, rebuild its image with
`docker compose up -d --build frontend`. The published ports bind to localhost by default. More in [docs/SETUP.md](docs/SETUP.md).

To get a demo project with a sample plan: `docker compose exec backend python -m app.seed`.

## Folder map

```
backend/
  app/
    core/         settings (config.py), databases, the seeded account (auth.py), migrations (migrate.py)
    routers/      HTTP endpoints (one file per area)
    services/
      documents/  PDF checks, rendering, OCR engines, scale, search, compare, revisions
      context/    saved page text, entities, meaning search (the separate context database)
      ai/         wall workflow, tag locator, wall decision, section heights, the assistant, provider clients
      detection/  vector wall geometry, tag symbols, rooms
      takeoff/    materials, wall runs, Excel export, annotated PDF
    models.py     application tables
    worker.py     Celery tasks and queue routing
    seed.py       demo project
  tests/          unit tests (offline, providers stubbed) and integration/ scripts
  scripts/        tools that spend money or need client plan sets
  evals/          offline evaluation fixtures
frontend/
  app/            Next.js routes (home, projects, takeoffs, quantities, project, viewer, compare)
  components/     assistant, dashboard, layout, project, viewer
  lib/            API client, shared types, geometry, calculators, floor fill
docs/             documentation (below)
data/             client plan sets and benchmark output (git-ignored)
```

## Configuration

All settings live in `.env`; every one is described in [.env.example](.env.example) and read in
`backend/app/core/config.py`. The most important:

| Setting | Purpose |
|---|---|
| `TYPESAFE_API_KEY`, `JEV_MODEL` | Jev: page classification, legend reading, tag verification |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Gemini: wall decisions, section measuring, tag-to-wall choice, embeddings; also the assistant when `ASSISTANT_PROVIDER=gemini` |
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Claude verification of tag marks |
| `DEEPSEEK_API_KEY`, `ASSISTANT_PROVIDER` | The assistant: `deepseek` (default in `config.py`) or `gemini` |
| `MAX_UPLOAD_MB`, `MAX_PDF_PAGES`, `AI_PARALLEL` | Largest PDF (300 MB, 600 pages) and how many pages go to a model at once (4) |
| `OCR_*` | OCR engine order and time budgets, see [docs/PIPELINE.md](docs/PIPELINE.md) |
| `AI_DAILY_BUDGET_USD` | New AI jobs and assistant answers stop when the day's recorded spend reaches this (0 = no limit) |
| `ENV` | `dev`, `staging` or `production`; production refuses the default database password and `AI_MOCK=true` |

## Testing

```sh
docker compose exec backend sh -c "pip install -q -r requirements-dev.txt && python -m pytest"
docker compose exec frontend npm run typecheck
```

The backend suite runs offline with stubbed providers. See [backend/tests/README.md](backend/tests/README.md) and
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Documentation

Start at [docs/README.md](docs/README.md).

| Page | Covers |
|---|---|
| [docs/SETUP.md](docs/SETUP.md) | Run, reset, troubleshoot |
| [docs/USER_GUIDE.md](docs/USER_GUIDE.md) | Every screen and tool |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data, rules that hold everywhere |
| [docs/PIPELINE.md](docs/PIPELINE.md) | PDF to marked tags: stages, queues, settings, failure and retry |
| [docs/WALL_TAGS_AND_MATERIALS.md](docs/WALL_TAGS_AND_MATERIALS.md) | Wall tags, legend parsing, sides, heights, formulas |
| [docs/CHATBOT.md](docs/CHATBOT.md) | The QTO Assistant |
| [docs/API.md](docs/API.md) | Every HTTP route |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Code layout, tests, conventions |
| [docs/DOCUMENT_CONTEXT.md](docs/DOCUMENT_CONTEXT.md) | How page text is saved |
| [docs/PRODUCTION_CHECKLIST.md](docs/PRODUCTION_CHECKLIST.md) | Before real users |

## Security and privacy

- Keys live only in `.env`, which is git-ignored. Never commit it.
- There is no login. Put the app behind your own access control before exposing it.
- Client drawings, OCR caches and model weights stay out of the repository (`data/` and the Docker volumes).
- Page images and text are sent to the providers whose stage runs: Jev, Gemini and Claude for the analysis, the
  assistant provider for questions (text only). Use only documents you are allowed to share with them.
