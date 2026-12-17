# Architecture

Protake keeps the original PDF, renders each page as an image, saves the page text in a separate database, reads the
wall legends into a catalog, marks every catalog tag on the floor plans, and lets the estimator trace walls whose
materials the server counts. A chatbot answers from the saved evidence only.

```
 Browser (Next.js, react-konva)
        │  HTTP (NEXT_PUBLIC_API_URL)
        ▼
 FastAPI backend ──── PostgreSQL "db"          (application data)
        │      └───── PostgreSQL "context-db" (page text, entities, references, embeddings)
        │
        └── Redis ──┬─ worker   (queue celery)    wall analysis, tag search, reverify
                    ├─ renderer (queue render)    render pages of an uploaded PDF
                    └─ indexer  (queue indexing)  page text, OCR, embeddings
                          │
                  /data/storage (PDFs, page images, thumbnails, OCR caches)
```

External providers: Jev (TypeSafe) reads pages and tags, Gemini does smaller judgements, section measuring and
embeddings, Claude verifies marks, DeepSeek or Gemini answers the chatbot (`ASSISTANT_PROVIDER`). PyMuPDF reads PDFs;
PaddleOCR and OCRia-nano-1 read scanned pages.

## Components

### Backend (`backend/app`)

| Path | Responsibility |
|---|---|
| `main.py` | App setup, CORS, the 413 body-size guard, router registration, startup migration, liveness `/health`, dependency readiness `/ready` |
| `core/` | `config.py` (all settings), `db.py`, `context_db.py`, `pg_session.py` (Postgres session limits), `migrate.py` (startup migration), `auth.py` (the one seeded account), `deps.py` (lookups that check a record belongs to the account's organization) |
| `models.py` | Application tables (below) |
| `routers/projects.py`, `dashboard.py` | Projects; `GET /dashboard` for the home, projects, takeoffs and quantities screens |
| `routers/files.py`, `sheets.py`, `ocr.py` | Upload and the processing gate; sheets, page images, scale and wall height, text search, sheet compare; per-page OCR state and retry |
| `routers/walls.py` | Start or resume the analysis of a PDF or one sheet, rescan, review a tag mark |
| `routers/wall_takeoff.py`, `items.py`, `classifications.py`, `markups.py` | Tracing: wall runs, wall build per side, split heights, double trace, copy, undo, wall types and conditions, material options, pen/highlight/note/image markups |
| `routers/reports.py` | Totals, by-sheet totals, Excel, CSV, annotated PDF, AI cost |
| `routers/assistant.py`, `document_context.py` | Chatbot; heights endpoints (floor heights, section heights, named section); saved page text |
| `routers/ai.py`, `rooms_doors.py`, `training.py`, `auth.py` | AI run records and stuck-job cleanup, room detection, labelled training export, `GET /auth/me` |
| `services/documents/` | PDF checks and parallel rendering (`pdf_processing.py`, `render_worker.py`), sheet number/title/scale, OCR engines and fallback (`ocr.py`, `ocria.py`, `ocr_fallback.py`, `ocr_attempts.py`), scale verification, search, sheet compare, revisions |
| `services/context/` | Page text, entities and references per page (`extract.py`), saving and cleaning (`store.py`, `indexing.py`), meaning search (`semantic.py`) |
| `services/ai/wall_workflow.py` | The analysis job: classify pages, read legends, mark tags; progress, coverage, rescan, audit trail |
| `services/ai/wall_pipeline_providers.py` | Jev, Gemini and Claude inputs and outputs, tag patterns, and the legend readers |
| `services/ai/tag_locator.py`, `drawing_area.py` | Find each catalog tag callout on a floor plan (text, OCR, then image) and keep title blocks, notes and side panels out |
| `services/ai/wall_decision.py` | Gemini decides sides and boards for a wall type whose legend is silent (confidence threshold 0.7) |
| `services/ai/section_heights.py` | Wall heights from the sections: printed, computed from level marks, or one measured crop on request |
| `services/ai/local_page_kind.py` | Plain page-kind rules. Jev decides a page's kind; these rules only demote (no printed scale, egress or other-trade sheets) and supply the plan-title and scale patterns |
| `services/ai/page_analysis.py` | Cheap Gemini reading of what a page's drawings are from its saved text; used by `section_heights.py` |
| `services/ai/wall_choice.py` | Cheap crop call that picks which candidate wall a tag names |
| `services/ai/qto_assistant.py`, `assistant_retrieval.py`, `assistant_traced.py`, `assistant_guard.py` | The chatbot, see [CHATBOT.md](CHATBOT.md) |
| `services/ai/budget.py` | Per-company spending lock shared by capped chat, wall analysis, section measurement and embeddings; unknown-price checks |
| `services/ai/vision_providers.py`, `llm.py`, `pricing.py`, `ai_tasks.py` | Provider clients (retrying), shared errors, cost estimates, the job runner |
| `services/takeoff/` | `materials.py` (legend to faces and boards, quantities), `wall_runs.py` (wall types, heights, run totals and formulas), `export.py` (the QA Excel workbook), `markup_pdf.py` (annotated PDF), `geometry.py` |
| `services/units.py` | Feet-and-inches text shared by exports, section heights and the assistant |
| `services/detection/` | Vector wall geometry (`tag_walls.py`, `floor_walls.py`), tag symbol filter, raster and room detection |
| `assets/` | The logo printed on exports |
| `worker.py` | Celery app, queue routing, task time limits, and the tasks (see [PIPELINE.md](PIPELINE.md)) |
| `seed.py` | Optional demo project |

There is no mailer, no team or invitation router and no password or session code.

### Frontend (`frontend`)

| Path | Responsibility |
|---|---|
| `app/page.tsx`, `app/home/page.tsx` | `/` redirects to `/home`: start a project and upload plans |
| `app/projects/page.tsx`, `app/takeoffs/page.tsx`, `app/quantities/page.tsx` | Project list; per-project progress; per-project quantities with downloads. All use `components/dashboard/HomeShell.tsx` and `GET /dashboard` |
| `app/projects/[id]/page.tsx` | Project page: Sheets, Wall types & conditions, Quantities & export |
| `app/projects/[id]/sheets/[sheetId]/page.tsx` | The plan viewer: state, tracing, tag suggestion, copy and paste, undo and redo, exports, menus |
| `app/projects/[id]/compare/page.tsx` | Compare two versions of a drawing |
| `components/viewer/` | `Viewer` (canvas), `LeftPanel` (rail and lists), `ToolsBar`, `RightPanel` (Takeoff and Walls tabs), `TakeoffPanel`, `QuantityDrawer`, `TagPicker`, `WallBuildPopup`, `WallHeightsPopup`, `MaterialsPopup`, `SectionHeights`, `Calculators`, `PlanGallery`, `TopRibbon`, `ContextMenu` |
| `components/project/` | Upload progress popup (`ProcessingPopup`), PDF rows and per-page OCR retry (`WallDocuments`), conditions, summary |
| `components/dashboard/` | Home frame, new-project form, upload pill, project list pieces |
| `components/assistant/` | The chatbot panel |
| `lib/` | `api.ts` (fetch wrapper, `downloadFile`), `types.ts`, `geometry.ts` (feet-inches, scale presets), `calculators.ts` (the 22 calculators and the estimator rules the Calculators window shows), `floorfill.ts` (fill floor), `assistant.ts` |

The Calculators window (left rail, `components/viewer/Calculators.tsx`) is pure client code: each calculator in
`lib/calculators.ts` is a formula, its inputs and a `run` function, in five groups (Length and area, Walls and drywall,
Finishes, Concrete and structure, Cost and markup). It never calls the backend and never changes the takeoff.

## Data

Application database (PostgreSQL):

| Table | Holds |
|---|---|
| `organizations`, `users` | The one seeded organization and account (`APP_USER_EMAIL`). `users.password_hash` is unused; the `role` column exists (`owner`, `admin`, `estimator`, `viewer`) and `require_editor` blocks `viewer` |
| `projects` | Name, client, address, bid date, status (`draft`, `in_progress`, `submitted`, `won`, `lost`), `settings` (screws, tape, mud rates, cement board size) |
| `plan_files` | A PDF: status, page counts, SHA-256, `archived_at`, `replaces_id`, indexing markers |
| `sheets` | One page: image, scale (`scale_source`, `scale_verified`, `scale_verification`), `wall_height_ft`, sheet number and title, `archived_at` |
| `wall_pages` | Per page: classification, catalog (`wall_types`), stage, warnings, detection coverage, OCR state |
| `wall_instances` | A tag mark with its detection, annotation, verification, review status and history |
| `wall_type_colors`, `wall_labels` | Colour per tag per project; training labels |
| `classifications` | A wall type or condition: tag, notes (the legend text), sides, layers, board size, waste, stud spacing, `build`, `is_drywall`, `drywall_proof` (including `decision`) |
| `takeoff_items` | Traced walls, areas and counts; `evidence` holds the wall's own build, height, parts, face, legend and history; deleted rows keep their proof (`deleted_at`) |
| `sheet_markups` | Pen, highlight, note and image markups (soft deleted) |
| `section_height_results` | Saved section-height answers per sheet and tag |
| `ai_runs` | Every background job and its cost, status, stage and result |
| `document_context_deletions` | Pending cleanups of the context database |

Context database: documents, pages, text lines, entities (dimensions, materials, fire ratings, floor heights, clear
heights, ceiling heights, tags), categories, references between pages, and embedding chunks. See
[DOCUMENT_CONTEXT.md](DOCUMENT_CONTEXT.md). It is a separate database on purpose so it can be rebuilt without touching the
takeoff.

Files: `/data/storage/projects/<project>/files` (PDFs) and `.../sheets` (page images, thumbnails, OCR caches).

### Database sessions and migrations

Every connection to both databases carries Postgres limits (`core/pg_session.py`, values in `config.py`): an idle
transaction ends after 15 minutes (long enough for a model call), a statement after 120 s (15 s on the context database),
a lock wait after 5 s. The startup migration (`core/migrate.py`) runs each step in its own transaction with a 600 s
statement limit, logs every step, and retries a step that waits on a lock or loses its connection; after
`MIGRATE_MAX_RETRIES` attempts the start stops with a message that names the step.

Known: migrations are ad hoc; Alembic is planned. Until then the `STATEMENTS` list in `core/migrate.py` is the schema
history, every statement uses `IF NOT EXISTS`, and a new column or index is added there rather than edited in place.

## The account

There is no login, no registration, no session and no team feature. `core/auth.py` returns the one seeded account
(`APP_USER_EMAIL`, default `demo@example.com`, created with an organization on first use) for every request, so every
route and test uses the same `get_current_user` dependency. `core/deps.py` still checks that a record belongs to that
account's organization. The `/auth/me` route only reports the account.

## Uploading, replacing and archiving

An upload is checked with `pdf_processing.check_pdf` before it is kept: password-protected, damaged, empty or over
`MAX_PDF_PAGES` files are refused. The content hash is compared with the project's PDFs: a match brings the earlier copy
back with its work (`documents/revisions.py`). A new copy of the same plan, or the PDF picked for "Replace PDF", archives
the older copy once the new one is ready: archived rows get `archived_at`, stay in the database with their traced walls,
and are skipped by every list, total, export, retrieval and the analysis. A revised PDF takes over heights, scale and traced
walls by sheet number.

## The takeoff model

A traced wall is a `takeoff_items` row of kind `linear` that points at a wall type (`classifications`). Its length comes
from the points and the sheet scale, its area from the wall's height (see [WALL_TAGS_AND_MATERIALS.md](WALL_TAGS_AND_MATERIALS.md)).
`materials.build_of` decides what goes on each side: the wall's own choice, else the wall type's, else what the legend
prints (`legend_sides`), else a sure Gemini decision (`wall_decision`), else the type's layers and sides.
`materials.summarize` counts a double-traced wall once (length, area and studs from face A, board from each face).
`wall_runs.sheet_takeoff` returns the floor and project totals and, for each wall, `needs_double`, `needs_material`,
`input_needed`, and the formulas with the numbers (`calc`).

## The chatbot

A question is analysed first (typos repaired, tags resolved against the catalog, other trades and off-topic questions
answered with a fixed message). Evidence is then read live: page text, entities, the wall catalog, the tag marks, the
traced walls and, for floor questions, the heights found on the sections. A DeepSeek or Gemini model
(`ASSISTANT_PROVIDER`) answers from that text only. The server rejects any answer whose quotes are not in the evidence or
whose numbers and claims are not printed there. Details: [CHATBOT.md](CHATBOT.md).

## Design rules that hold everywhere

- The estimator decides; every mark and decision is saved with who and when.
- Geometry measures, models only judge. A model never writes a number into the takeoff; a measured height is used only
  when the estimator chooses it.
- When the printed text is silent the app either asks the estimator or records a model's decision with its confidence.
- AI calls are recorded with their cost; `AI_DAILY_BUDGET_USD` stops new jobs and chat answers.
- Nothing is deleted when work is replaced; it is archived and hidden.
