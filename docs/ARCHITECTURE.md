# Architecture

Protake keeps the original PDF, renders each page as an image, saves the page text in a separate database, reads
the wall legends into a catalog, marks every catalog tag on the floor plans, and lets the estimator trace walls
whose materials the server counts. A chatbot answers from the saved evidence only.

```
 Browser (Next.js, react-konva)
        │  HTTP, HttpOnly session cookie
        ▼
 FastAPI backend ──── PostgreSQL (application data)
        │      └───── PostgreSQL "context-db" (page text, entities, references)
        │
        └── Redis ── Celery worker ── PyMuPDF, OCR, Jev / Gemini / Claude / DeepSeek
                          │
                  /data/storage (PDFs, page images, thumbnails)
```

## Components

### Backend (`backend/app`)

| Path | Responsibility |
|---|---|
| `core/` | Settings (`config.py`), database sessions, auth, dependencies that check who may open a project, startup migrations (`migrate.py`) |
| `routers/auth.py`, `team.py`, `projects.py` | Accounts, password reset, project teams, projects |
| `routers/files.py`, `sheets.py` | Upload (checked, hashed, replaced copies archived), page images and thumbnails, sheet settings, text search |
| `routers/walls.py` | Start or resume the analysis of a PDF or one sheet, review a wall mark, progress |
| `routers/wall_takeoff.py`, `items.py`, `classifications.py` | Tracing: wall runs, wall build per side, double trace, copy, undo, wall types |
| `routers/reports.py` | Totals, Excel, CSV, annotated PDF, AI cost |
| `routers/assistant.py`, `document_context.py` | Chatbot and the saved page text |
| `routers/ai.py`, `rooms_doors.py`, `training.py` | AI run records, room detection, labelled training export (not used by the screens) |
| `services/documents/` | PDF checks, parallel rendering, sheet number, title and scale, scanned-page OCR, scale verification, search, sheet compare |
| `services/context/` | Page text, entities and references per page (`extract.py`), saving and cleaning (`store.py`, `indexing.py`) |
| `services/ai/wall_workflow.py` | The analysis job: classify pages, read legends, mark tags on floor plans; progress and audit trail |
| `services/ai/local_page_kind.py` | Classifies a page from a drawing title with its scale beside it, without a model call; weak evidence is left to the model |
| `services/ai/page_analysis.py` | A small, cheap Gemini model reads what each unsettled page is from its saved text (its drawings, their titles and scales, wall types). Jev keeps the walls and their tags |
| `services/ai/wall_pipeline_providers.py` | Jev, Gemini and Claude inputs and outputs, and the catalog extraction |
| `services/ai/tag_locator.py` | Finds each catalog tag callout on a floor plan: PDF text layer, then cached OCR, then Jev on the image |
| `services/ai/qto_assistant.py`, `assistant_retrieval.py`, `assistant_traced.py`, `assistant_guard.py` | The chatbot: analysis of the question, evidence, verified answers |
| `services/ai/vision_providers.py`, `llm.py`, `pricing.py` | Provider clients (retrying), shared errors, cost estimates |
| `services/takeoff/` | `materials.py` (board, studs, track, screws, tape, mud; legend per side), `wall_runs.py` (traced walls and their takeoff), `markup_pdf.py` (annotated PDF), `export.py` (the QA Excel template), `geometry.py` |
| `assets/` | Pictures the backend prints on exports (the logo) |
| `services/detection/` | Vector wall geometry (`tag_walls.py`, `floor_walls.py`), tag symbol filter (`tag_symbols.py`), raster and room detection |
| `worker.py` | Celery tasks: process a file, run an AI job (queue `celery`); index a file's text and embed it (queue `indexing`, its own `indexer` worker) |

### Frontend (`frontend`)

| Path | Responsibility |
|---|---|
| `app/login`, `register`, `forgot-password`, `reset-password` | Account screens (`components/layout/AuthForm.tsx`) |
| `app/projects/page.tsx` | Project list and the new-project form |
| `app/projects/[id]/page.tsx` | Project page: sheets, upload, wall types, quantities, people |
| `app/projects/[id]/sheets/[sheetId]/page.tsx` | The plan viewer: state, tracing, copy and paste, undo, exports, menus |
| `components/viewer/` | `Viewer` (canvas), `ToolRail`, `ContextMenu`, `DownloadMenu`, `HeightPanel`, `TakeoffPanel`, `TagPicker`, `WallBuildPopup`, `MaterialsPopup` |
| `components/project/` | Upload progress popup, PDF rows, text search, conditions, summary, team |
| `components/assistant/` | The chatbot panel |
| `lib/` | API client, shared types, geometry, floor fill (`floorfill.ts`) |

## Data

Application database (PostgreSQL): `organizations`, `users` (roles owner, admin, estimator, viewer, member),
`projects`, `project_members`, `password_resets` (hashed one-time tokens), `plan_files` (with a content hash and an
`archived_at`), `sheets` (page image, scale, verified scale, wall height, `archived_at`), `classifications` (wall
types and conditions), `takeoff_items` (traced walls and areas; deleted rows keep their proof and history),
`wall_pages`, `wall_instances`, `wall_type_colors`, `wall_labels`, `ai_runs` (cost and result of every job) and
`document_context_deletions` (pending cleanups).

Context database: documents, pages, text lines, entities (dimensions, materials, fire ratings, floor heights,
clear heights, ceiling heights, tags), categories and references between pages. See
[DOCUMENT_CONTEXT.md](DOCUMENT_CONTEXT.md). It is a separate database on purpose so it can be rebuilt without
touching the takeoff.

Files: `/data/storage/projects/<project>/files` (the PDFs) and `.../sheets` (page images and thumbnails).

### Database sessions and migrations

Every connection to both databases carries Postgres limits (`core/pg_session.py`, values in `config.py`): an idle
transaction is ended after 15 minutes (long enough for a model call), a statement after 120 s (15 s on the context database), a lock wait after 5 s. The
startup migration (`core/migrate.py`) runs each step in its own transaction with a 600 s statement limit, logs every
step, and retries a step that waits on a lock or loses its connection; after `MIGRATE_MAX_RETRIES` attempts the start
stops with a message that names the step.

Known: migrations are ad-hoc; Alembic is planned. Until then the `STATEMENTS` list in `core/migrate.py` is the schema
history, every statement uses `IF NOT EXISTS`, and a new column or index is added there rather than edited in place.

## Accounts and teams

Login sets an HttpOnly session cookie. An owner can add up to three `member` accounts to a project; a member sees
only the projects they were added to and cannot create or delete projects or change the team. Password reset stores
only a hash of a one-time token (valid `PASSWORD_RESET_MINUTES`, one link a minute) and gives the same reply
whether or not the email exists; mail goes through `services/mailer.py`, which never raises.

## Uploading, replacing and archiving

An upload is checked with `pdf_processing.check_pdf` before it is kept: password-protected, damaged, empty or over
`MAX_PDF_PAGES` files are refused. The content hash and the file name are compared with the project's live files:
a match is the same plan uploaded again, and the older copy and its sheets get `archived_at`. Archived rows stay in
the database with their traced walls but are skipped by every list, total, export, retrieval and the analysis.

## The takeoff model

A traced wall is a `takeoff_items` row of kind `linear` that points at a wall type (`classifications`). The length
comes from the points and the sheet scale, the area from the floor's wall height. `materials.build_of` decides what
goes on each side: the wall's own choice, else the wall type's, else what the legend prints (`legend_sides` reads
"on each side" and "one side" statements and the layers). `materials.summarize` counts a double-traced wall once
(length, area and studs from face A, board from each face, both faces at face A's length and height), so one trace and
two give the same board. A face's own build is kept even when it is empty. `wall_runs.sheet_takeoff` returns the floor and project
totals, and for each wall `needs_double` (different board per side, not yet double traced) and `needs_material`
(a side takes board but no material is known).

## The chatbot

A question is analysed first (typos repaired, tags resolved against the catalog, other trades and off-topic
questions answered with a fixed message). Evidence is then read live: page text, entities, the wall catalog, the
tag marks, the traced walls (`assistant_traced.py`) and, for floor questions, the floor-to-floor, clear and ceiling
heights found on the section sheets the plan points at. A DeepSeek or Gemini model (`ASSISTANT_PROVIDER`) answers
from that text only. The server rejects any answer whose quotes are not in the evidence or whose numbers and tags
are not printed there; if a summary fails twice it shows the app's own project outline.

## Design rules that hold everywhere

- The estimator decides; every mark and decision is saved with who and when.
- Geometry measures, models only judge. Wall boundaries come from the PDF's vector geometry at no AI cost.
- AI calls are recorded with their cost; `AI_DAILY_BUDGET_USD` stops new jobs.
- Nothing is deleted when work is replaced; it is archived and hidden.
