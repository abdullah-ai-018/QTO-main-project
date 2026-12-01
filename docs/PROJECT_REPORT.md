# Protake: full project report

Date: 2026-11-30. Branch `abdullah`; the same code is on `dev` and `main` (commit `ef1a5b1`).
Written from the code, the automated tests and the test runs on the Queens Blvd plan set. Where a number comes from a
run, the run and its date are named.

---

## 1. Summary

| Question | Answer |
|---|---|
| What is it? | A web app that reads architectural PDF plan sets, finds the wall types and the wall tags, and lets the estimator trace walls. Everything else is counted by the app: lengths, areas, board, studs, track, screws, tape, mud, sheets, totals, Excel and PDF files, and an assistant that answers questions from the project. |
| Where are we? | A working drywall takeoff for one trade. Tested end to end on one real 34-page plan set (Queens Blvd). Runs locally in Docker. Not yet deployed for a team. Not yet tested on other plan sets. |
| What is achieved? | Section 9. The main parts work: upload and checks, rendering, page text, legend reading, tag marking on the floor plans, scale reading, tracing with a height per wall, one-sided and two-sided materials, totals, Excel and PDF export, the assistant (with checks), revisions, light and dark themes, 419 automated tests. |
| What remains? | Section 10. Main items: prove the tag marking on more plan sets, scale regions, the team setup (server, HTTPS, backups), the other trades, and making the system work on any PDF layout. |
| When will it be finished? | Going by the owner's estimates: the drywall takeoff alone needs about 2 to 3 weeks to be ready for a pilot, then about 2 weeks more to make it work on any PDF layout. Other trades take longer, each on its own. Section 11 gives the breakdown and what it depends on. |

---

## 2. Goal and principles

- **Goal:** the estimator's own time goes into tracing walls. The app does everything else on its own: finding the wall
  types, their sides and materials, the tags on the plans, the scale and the heights it can read, the quantities, and
  the files (Excel, PDF, chat answers).
- **Principle 1: geometry measures, models only judge.** A model never writes a number into the takeoff. Lengths and
  areas come from the drawn points and the scale. Models answer yes or no questions (is this a wall tag, which page is
  a floor plan). Those answers are checked in code.
- **Principle 2: nothing is deleted.** Replaced or removed PDFs, sheets and walls are archived (hidden, kept), so work
  can come back.
- **Principle 3: the assistant answers only from the project.** Every answer quotes the saved PDF text or the traced
  walls, and every number must appear in that evidence.
- **Principle 4: the cost is visible.** Every model call is booked (model, tokens, price). A daily budget can stop new
  AI work.

---

## 3. Technology stack (every component, and why it is there)

### 3.1 Application

| Part | Technology | Version | Why this one |
|---|---|---|---|
| Backend API | FastAPI | 0.115.6 | Typed request and response models, automatic API docs. |
| Web server | Uvicorn (standard) | 0.32.1 | The server FastAPI runs on. |
| Database access | SQLAlchemy | 2.0.36 | Models and queries in Python; works with PostgreSQL and, in tests, SQLite. |
| Migrations | Written by hand, safe to run again (`core/migrate.py`) | - | Adds missing columns when the backend starts, so no separate migration step is needed. |
| Main database | PostgreSQL | 16 (Alpine image) | Projects, sheets, walls, takeoff items, AI runs; JSON columns for evidence. |
| Database driver | psycopg (binary) | 3.2.3 | PostgreSQL driver. |
| Context database | PostgreSQL 16, a separate instance | 16 | Saved page text, entities and embeddings, kept apart from the projects. |
| Background jobs | Celery | 5.4.0 | Rendering, analysis and indexing run after the upload request returns. |
| Job broker | Redis | 7 (Alpine) | The Celery queue. |
| Validation and settings | Pydantic | 2.10.3, pydantic-settings 2.6.1 | Request bodies; settings read from `.env`. |
| Login | bcrypt 4.2.1, PyJWT 2.10.1, session cookie | - | Password hashes, signed tokens, an HttpOnly cookie in the browser. |
| Email | Python `smtplib` (`mailer.py`) | - | Password reset. Without SMTP settings the link goes to the log. |
| PDF reading and drawing | PyMuPDF (fitz) | 1.25.1 | Reads PDF text with positions, renders pages, finds images and tables. |
| Images | Pillow 11.0.0, numpy 2.2.6, OpenCV headless 4.12.0 | - | Thumbnails, crops for the models, image checks. |
| Geometry | Shapely 2.1.1 | - | Lengths, areas net of cutouts, self-crossing outlines, unions. |
| Excel | openpyxl 3.1.5 | - | The takeoff workbook. |
| Uploads | python-multipart 0.0.19 | - | File uploads. |
| Frontend framework | Next.js (App Router) | 15.3.2 | Pages, routing, the production build. |
| UI library | React and React DOM | 19.1.0 | Components. |
| Plan canvas | Konva 9.3.18, react-konva 19.0.3 | - | The drawing surface: pan, zoom, shapes, clicks on lines. |
| Types | TypeScript | 5.8.3 | Checked with `tsc --noEmit`. |
| Fonts and styling | Archivo (Google Fonts), plain CSS with variables | - | One stylesheet with theme variables, plus a theme stylesheet for dark mode. |
| Containers | Docker Compose | - | Six services and two volumes run together (section 4). |

### 3.2 Model providers (what each one is used for)

| Provider | Model | Used for | Notes |
|---|---|---|---|
| TypeSafe (Jev) | `jev-latest` (price $0.042 per million input tokens) | Page classification (floor plan, legend, schedule, detail, other); wall-tag presence and callout boxes; verification of each tag callout | The main vision model of the analysis. Its answers are yes or no with a probability; the code decides what to do with them. |
| Google Gemini | `gemini-4-hydrogen` (wall annotation step, older pipeline); `gemini-3.6-flash` (the assistant, set in the local `.env`) | Annotating wall instances that Jev identified; answering the chatbot | The code default for the chatbot is DeepSeek; the local `.env` sets Gemini. |
| Google Gemini embeddings | `gemini-embedding-2` (768 numbers) | Meaning search for the chatbot | About $0.20 per million input tokens. |
| Anthropic Claude | `claude-opus-5-5`; verification model `claude-sonnet-5-5` | Optional verification step of the wall pipeline, when a key is set | Configured in the code; not the main path in the Queens run. |
| DeepSeek | `deepseek-flash` | The chatbot, when `ASSISTANT_PROVIDER=deepseek` (the code default) | Alternative to Gemini for the chatbot. |
| PaddleOCR | PP-OCRv5 (Apache-2.0), runs locally | Reading text on scanned sheets that have no text layer | Runs in the worker; cached per sheet. |
| Kreo | - | Evaluation scripts only (`scripts/kreo_probe.py`) | The app does not call Kreo. |

All model calls go through `services/ai/llm.py` and the provider modules. Prices are in `services/ai/pricing.py`, taken
from the providers' published price pages (checked 2026-11-17 and 2026-11-30).

---

## 4. Services that run (Docker Compose)

| Service | Port | What it does |
|---|---|---|
| `frontend` | 3000 | The Next.js app: login, projects, project page, plan viewer, chatbot. |
| `backend` | 8000 | The FastAPI API. Interactive docs at `/docs`. |
| `worker` | none | Celery: renders pages, saves page text, runs the analysis and the indexing. |
| `db` | 5432 | PostgreSQL for projects, sheets, walls, takeoff and AI runs. |
| `context-db` | internal | PostgreSQL for page text, entities and embeddings. |
| `redis` | internal | Celery broker. |
| Volumes | - | `pgdata` (databases) and `storage` (uploaded PDFs, page images, OCR cache) at `/data/storage`. |

The code is mounted into the backend and frontend containers, so edits reload. The worker does not reload: restart it
after backend changes. Settings come from `.env` (never in git). `.env.example` lists every setting.

---

## 5. How the system works, step by step

| # | Step | Code | What is saved | Time (Queens run) |
|---|---|---|---|---|
| 1 | Upload. The file is streamed to disk while its SHA-256 is computed. It must start with `%PDF`. | `routers/files.py` | PDF, hash, size | seconds |
| 2 | Check. Password, damage, empty file, more than 600 pages are refused with a plain message. | `pdf_processing.check_pdf` | nothing stored when refused | seconds |
| 3 | Earlier copy. An identical PDF in the project is restored with its work, not read again. | `services/documents/revisions.py` | restored sheets and walls | instant |
| 4 | Render. Pages are rendered in separate processes, eight at a time, while the previous batch is saved. A thumbnail is made from the same image. | `pdf_processing.process_file`, `render_worker.py` | page image and thumbnail per sheet | part of the 252 s below |
| 5 | Sheet information. Sheet number, title and a scale guess from the title block. Scanned pages go through OCR. | `guess_sheet_info`, `documents/ocr.py` | sheet number, title, scale text | included above |
| 6 | Page text. Every text line with its position, plus entities: dimensions, heights, materials, fire ratings, tags, section references, levels. | `services/context/extract.py` | context database | included above |
| 7 | Embeddings (meaning search). Text is cut into chunks of about 700 characters and embedded. | `services/context/semantic.py` | `context_chunks` | about 20 s, about $0.03 |
| 8 | Classify pages. A printed title settles most pages. Jev classifies the rest from the image and text. | `wall_workflow._catalog_job`, `local_page_kind.py`, `wall_pipeline_providers.classify_page` | page kind, has wall types | about 100 s |
| 9 | Read legends. Wall-type rows are read from the text of the wall information pages: tag, description, materials, thickness, assembly, kind of wall. One definition per tag. | `wall_pipeline_providers.extract_wall_types`, `wall_workflow.catalog` | catalog (21 types on Queens) | about 5 s |
| 10 | Sides. From the description: one face, both faces with the same board, or a different board on each face. | `materials.legend_faces` | worked out when needed | instant |
| 11 | Mark tags. Each catalog tag is searched on every floor plan: text layer first, then OCR, then the image for what the text missed. Jev confirms each callout. A bare number needs a sure answer. The right-hand notes column and the sheet's own legend rows are never marked. | `tag_locator.locate_tags` | wall instances (marks) per sheet | about 140 s for 15 plans |
| 12 | Scale. The printed plan scale is read from the PDF text. Scales bigger than 1" = 1'-0" (details) are ignored. The estimator confirms it. | `scale_verification.printed_plan_scale` | scale and its verification record | instant |
| 13 | Trace (estimator). The estimator sets and verifies the scale, then traces walls. After each trace the picker asks for the colour, the wall type and the wall's height. | `routers/wall_takeoff.py`, `TagPicker.tsx` | takeoff item (points, quantity, evidence) | the estimator's time |
| 14 | Quantities. Length from the points and the scale. Area = length × the wall's own height. Board per face from its materials and layers. Studs, track, screws, tape, mud and sheets from the rules in the project settings. | `takeoff/materials.summarize`, `wall_runs.sheet_takeoff`, `geometry.py` | worked out on every view | instant |
| 15 | Outputs. Excel workbook, CSV, annotated PDF, summary, and the assistant. | `takeoff/export.py`, `markup_pdf.py`, `routers/reports.py`, `routers/assistant.py` | files built on request | seconds |

The analysis (steps 8 to 11) runs once per PDF for the whole project. Other people in the same project see its progress
and then its result.

The 252 s for rendering and page text is the time for 34 pages in the 2026-11-25 run, which included the analysis.
The 494 s (2026-11-25) and 553 s (2026-11-30) are the whole upload-to-ready times.

---

## 6. Every feature: how it works and why it is built this way

### 6.1 Accounts, companies and people

- **How:** a company is created with its first person (the owner). The owner adds up to three people per project, each
  with an email and a password the owner sets. Those people see only that project.
- **Login:** an HttpOnly session cookie in the browser; a bearer token also works for scripts.
- **Reset password:** a one-time link by email. Without SMTP settings the link is written to the backend log. Tokens
  are stored hashed.
- **Roles:** owner, admin, estimator, viewer, member. Project membership decides what each person can open.
- **Why:** a small estimating team needs simple access, and nobody outside a project should see its drawings.

### 6.2 Projects, files, replace, delete and revisions

- **Projects:** name, client, address, bid due date, up to three people. The project page lists its PDFs with their
  status, the analysis progress and the sheets.
- **Upload:** drop or choose PDFs. A popup shows the steps; other people see a slim notice.
- **Replace PDF:** the new PDF is read first. Only when it is ready is the old one hidden. A failed replacement hides
  nothing.
- **Delete:** a PDF is archived (hidden, kept), not erased. Uploading the same PDF again brings its work back.
- **Same PDF again:** an identical PDF (same hash) in the project is restored with its sheets, analysis, marks, scales,
  heights and walls. Nothing is rendered or analysed again.
- **Revisions:** when a revised PDF is ready, each of its sheets takes over the floor height, the scale and the traced
  walls of the earlier sheet with the same number. Walls are carried over only when the sheet has the same size;
  carried walls are marked "check it against this revision".
- **Why:** revisions are constant on real jobs, and redoing work on every revision is the largest waste of time.

### 6.3 PDF checks, rendering and page text

- **Checks:** password, damage, empty file, page limit (600 pages). A refusal gives a plain message and stores nothing.
- **Rendering:** PyMuPDF renders each page at 150 dpi, longest side up to 8000 px. Eight pages at a time run in
  separate processes, because a Celery worker cannot start its own child processes (so `render_worker.py` does it).
  The next batch renders while the current one is saved.
- **Per-page recovery:** a page that cannot be read is left out, the others are kept, and the PDF row names the page.
- **Page text:** every line with its box. Some CAD exports have shifted fonts; the code detects and fixes that.
- **Scans:** a page with no text layer is read with PaddleOCR, cached, and used for tags and room names.
- **Why:** the costly steps run once per PDF, and one bad page never costs the whole set.

### 6.4 Sheets and the gallery

- Each page is a sheet with its number, title, scale and a flag for whether the scale is verified.
- Filters: All, Floor plans, Ceiling plans, Other. Search by sheet number or title. Text search over all sheets.
- The gallery in the viewer shows every sheet as a thumbnail.
- **Compare:** `routers/sheets.py` has compare endpoints that show two sheets side by side (used for revisions).

### 6.5 Page classification

- **How:** a printed title (FLOOR PLAN, WALL TYPES, DETAIL, and similar) settles most pages without a model. Jev answers
  the rest with one question for the kind (floor plan, wall schedule, legend, detail, other) and one yes or no for
  "does this page define wall types".
- **Why:** a printed title is exact and free; the model is used only where the text is not enough.

### 6.6 Wall legends and the wall-type catalog

- **How:** wall-type rows are read from the text of the wall information pages. One definition per tag: a row of the
  printed legend wins over notes and sections; the same PDF wins over other PDFs; among equals, the row that prints the
  most (board, studs, thickness) wins. Conflicting sources are flagged.
- **Saved per type:** tag, full printed description, materials, thickness, assembly, kind of wall, the page and the
  lines it came from, and a confidence.
- **Layers, sides and framing** come from the description: "two layers of", "each side", "one side", "exterior side
  only", "dry side", "wet side", "shaftliner", "furring", "chase". The words after each board decide its face.
- **Concrete and masonry** types are measured (length and area) but take no board.
- **Why:** the estimator should not re-type what the legend already says, and every value must trace back to a printed
  line.

### 6.7 Sides: one-sided, two-sided and double sided

- **Definitions used in the app (agreed with the owner):**
  - *One-sided:* board on one face only. No signal.
  - *Two-sided, same board:* the same board on both faces. Counted as one wall with two faces. No signal.
  - *Double sided:* a different board on each face. A red "double sided" signal.
- **Counting:** a wall's board is the sum over its faces. One-sided counts one face; two-sided with the same board counts
  two faces; double sided counts each face with its own board.
- **Double trace:** the wall becomes two traces, one per face, each with its own material. The length and studs are
  counted once; the second trace carries only its face's board.
- **Right-click options:** "Make it one-sided (board on one side only)" and "Make it two-sided (board on both sides)"
  for any traced wall that is not double traced.

### 6.8 Tag marking on the floor plans

- **Scope:** only wall tags. The right-hand notes and title-block column is never marked. Tags in the sheet's own legend
  are definitions, not callouts, and are not marked. A bare number (1, 4, 10) is marked only where it is printed alone
  and Jev is sure it is a wall tag.
- **Fallback (added 2026-11-30):** a lettered tag the text layer did not find is searched on the image, so one missing
  tag no longer leaves the page unmarked. Built and tested with stubs; not yet proven on the real set.
- **Review:** marks Jev is less sure about are orange ("to review") and need a look.
- **Status:** see section 8.2, item 1.

### 6.9 Scale

- **Reading:** the printed scale ("3/16" = 1'-0"", "1 : 48", engineering "1" = 20'") is read from the PDF text with its
  box. Scales bigger than 1" = 1'-0" (detail scales) are ignored. Two different plan scales on one sheet are left for
  the estimator.
- **Verification:** the estimator presses "Verify scale" in the top ribbon, or sets the scale by drawing a line of
  known length.
- **Set scale:** after the line is drawn, the app's own box asks for its real length (10', 12'6", 24.5) and computes the
  scale. A bad value shows an error in the box. (Replaced the browser's prompt on 2026-11-30.)
- **Scale regions** (different scales on one sheet) are not built.

### 6.10 Tracing and wall types

- **Wall tool:** click along the wall, double-click or Enter to finish. The straight-line lock (O) keeps new lines
  horizontal or vertical.
- **The picker (three steps after each trace):**
  1. **Colour:** one colour per wall type; a wall type keeps its colour.
  2. **Wall type:** from the legend. Chosen from the tag printed nearest to the wall (within 15 ft), or the type traced
     last. A wall type that the legend does not have can be added by the estimator.
  3. **Height:** the heights the drawings print for this floor, grouped (floor to floor, floor to deck, floor to
     ceiling, heights the drawing names itself such as deck to deck or floor to high roof, ceiling notes), or a typed
     height.
- **Per-wall height:** each wall keeps its own height and its label (for example "Floor to ceiling"). Area and materials
  use it. There is no single floor height to type.
- **Materials form:** opens filled from the legend (board and layers per side) and shows the legend line. Common boards
  are one click away. A side saved blank takes the legend's board, so a wall never shows "material not chosen" when the
  legend says what it is.
- **Right-click on a wall:** show or change materials, double trace, one-sided or two-sided, copy, duplicate, bigger,
  smaller, resize to a percent, fill floor here, delete.
- **Fill floor:** finds the room around a point (plan lines and traced walls are the barriers) and measures it.
- **Undo and redo:** in the top ribbon and with Ctrl+Z and Ctrl+Shift+Z.

### 6.11 Quantities (the takeoff)

- **Per wall:** length (ft), height (ft), area (sq ft), board per face (sq ft), sheets (4 × 12 with waste), studs (the
  spacing rule, plus one closing stud), track (top and bottom), screws, tape, mud.
- **"How this wall is counted":** each wall shows its formulas with the numbers, written the way an estimator would.
- **Per wall type and per floor:** totals for the floor and for the project.
- **Doors and windows:** counted, but never cut out of the wall board (the estimator's rule). The header above a door is
  not added either.
- **Project settings:** screws per sq ft, tape per 1000 sq ft, mud buckets per 1000 sq ft, waste percent, stud spacing,
  board size. Defaults are in `models.DEFAULT_PROJECT_SETTINGS`.
- **Why:** the estimator's job is the tracing; the arithmetic must be exact and visible.

### 6.12 Exports

- **Excel workbook** (`export.xlsx`): one row per wall type with the quantities and materials, and a total row.
- **CSV** (`export.csv`): one row per condition, for estimating software.
- **Annotated PDF** (`export.pdf`): the plans with the traced walls drawn on them and a legend.
- **Summary** (`/summary`): the totals as JSON.
- **Why:** an estimating office works in Excel and PDF; those are the files the customer sees.

### 6.13 The assistant (chatbot)

- **What it is:** question answering with retrieval. It finds evidence in the project, and the model answers only from
  that evidence.
- **Retrieval (hybrid, from 2026-11-25):**
  1. Keyword search over the saved page text (PostgreSQL full text, and exact match for IDs such as 2A or A-401).
  2. Meaning search: each page's text is embedded (Gemini Embedding 2, 768 numbers). The closest chunks are found by
     cosine similarity (threshold 0.45). A page found only by meaning adds its closest text.
  3. Fixed evidence from the catalog and the takeoff: each wall type's definition, its marks per sheet, its sides, the
     traced walls with their heights and counted quantities, the heights of the floor from the sections, and a project
     outline for summary questions.
- **Answer shape (agreed with the owner, 2026-11-30):** line 1 is the answer in bold; then "Where" (sheet and page);
  "Why" (one printed line or the traced figure); "Goes to" (floor, deck or ceiling, if the evidence says so).
- **Checks in code (the model does not decide them):**
  - every quote must be copied word for word from the evidence;
  - every number must be printed in the evidence as the same whole value, with the same kind of unit (so "2 ft" is
    never backed by "12 ft"; "20" matches "20.0");
  - drywall words in the answer (one-sided, double sided, Type X, cement board, shaftliner, CMU, concrete, a fire
    rating, insulation) must have the same fact in the evidence; a denied fact ("not double sided") needs no evidence;
  - one retry, then "I'm not sure" with the closest sheets.
- **Plain cases:** no wall traced yet gives a direct answer saying so and what to do; a greeting, an off-topic question
  and another trade's question get short fixed replies.
- **Cost:** each question's model calls are booked in `ai_runs` (kind `assistant`) and count toward the daily budget.
  About one cent per question on the Queens set.
- **Limits:** it reads text only, not the drawing. Wording outside the checked list is not checked. Answers are not
  always as short as wanted.

### 6.14 Heights from the sections

- **How:** section sheets print level marks (1ST FL., 2ND FL., CELLAR, ROOF), dimensions between them, clear heights
  inside rooms, ceiling notes (A.F.F.), and named height labels (F.F. TO DECK, FLOOR TO HIGH ROOF). The extraction reads
  them into entities. `GET /sheets/{id}/heights` lists them for a floor, grouped, with their sheets. No model call.
- **Why:** the floor plans print no heights; the sections do. The estimator chooses the right one for each wall.

### 6.15 Themes, loading screen and the interface

- **Light theme:** blue (#1e4d78) and white. **Dark theme:** black, dark yellow (#d4a017) and white. A sun/moon switch in
  the top bar and on the login page; the choice is remembered.
- **Loading screen:** plays once per browser session: a ring draws itself, the logo rises into it, the name is written
  out, a light sweeps over, and the screen lifts away. Pure CSS, so it does not wait for scripts.
- **Viewer layout:** top bar (logo, plan name, theme, download); top ribbon (Navigate, Edit, Scale, Measure, Takeoff,
  View); side rail (gallery and the estimator's own tools); the sheet; the right panel (scale and the wall types with
  their materials).
- **Chatbot launcher:** a movable round button; its logo follows the theme.
- **Why:** a new estimator must find the tools at once, and every page keeps the same look.

### 6.16 Cost, budget and logs

- Every AI call is booked: provider, model, input and output tokens, cost in USD, and the kind of job.
- `GET /projects/{id}/ai/cost` reports the totals by kind, model and day. A call whose price is not listed is counted as
  "unpriced", not guessed.
- `AI_DAILY_BUDGET_USD` (default 0, no limit) stops new AI jobs and chat questions when the day's spend is reached.
- **Why:** the owner must know what a takeoff costs in AI, and a team must not overspend by accident.

### 6.17 Tests, evaluation and documentation

- **Automated tests:** 419 backend tests in 51 files (pytest). They run offline with the model providers stubbed. They
  cover the math, sides, the tracing API, the tag rules, the assistant checks, revisions, search, scale reading and
  costs. Frontend: TypeScript type check (`tsc --noEmit`). Screen checks were done by hand with the browser tool.
- **Evaluation:** `backend/evals` holds markup fixtures and thresholds; `scripts/eval_walls_vs_markups.py` compares
  detected walls with estimator-marked plans (this needs marked plans from estimators).
- **Benchmark:** `scripts/benchmark_plansets.py` times the pipeline on a plan set.
- **Documentation in `docs/`:** README (index), SETUP (run and reset), USER_GUIDE (the screens in order), ARCHITECTURE,
  PIPELINE (stages, timings, failures), API (endpoints), DEVELOPMENT (layout, tests, UI rules, branches),
  DOCUMENT_CONTEXT (what is saved for the assistant), PRODUCTION_CHECKLIST, SYSTEM_REVIEW (how the analysis and the
  assistant work, and the open risks), TEST_REPORT (runs and results), FLOWCHART.html (a one-page picture), and this
  report.

---

## 7. API and code size

- **Endpoints:** 66, in 15 routers: auth, projects, files, sheets, walls, wall_takeoff, items, classifications, reports,
  ai, assistant, document_context, rooms_doors, training, team. Listed in `docs/API.md`.
- **Backend code:** about 12,800 lines of Python in `backend/app` (services, routers, models, worker).
- **Frontend code:** about 6,600 lines of TypeScript and TSX in `frontend/app`, `components` and `lib`, plus the two
  stylesheets.
- **Git:** the `abdullah` line has 15 commits in the history shown; `dev` and `main` are kept at the same commit.

---

## 8. Where we are: what is proven and what is not

### 8.1 Proven on the Queens Blvd set (34 pages, 25 MB, one drywall set)

| Check | Result (date) |
|---|---|
| Upload to ready | 494 s (2026-11-25); 553 s on a fresh project (2026-11-30) |
| Pages | 34 read: 15 floor plans, 2 wall schedules, 7 details, 10 other |
| Wall types read | 21, each with a definition; 19 of them have a mark on some plan |
| Scale | 3/16" = 1'-0" on all A-plans, read and verified automatically (2026-11-30) |
| Tag marks | 324 marks on 10 A-plans (2026-11-30); 2A on 10 of 15 floor plans; 17 and 3B on none |
| Sides | One-sided, two-sided and double sided read from the legend as designed (2026-11-25 and 2026-11-30) |
| Hand checks | Length, area, board, studs, track, sheets and screws matched the hand calculation on test walls (2026-11-25) |
| One trace vs double trace | Same board, length, area and studs (2026-11-25) |
| Heights from the sections | 2nd floor: floor to floor 10'-0", deck 8'-10" (bath), ceiling 8'-0" (2026-11-30) |
| Same PDF again | Restored with all 34 sheets, not read again (2026-11-30) |
| Meaning search | "What sheetrock goes on the stair walls?" found wall type 4 by meaning (2026-11-25) |
| Cost of a whole run | Analysis $0.043, embeddings $0.029, chat about $0.01 per question (2026-11-30) |
| Automated tests | 419 passing (2026-11-30) |

### 8.2 Known weak points (honest list)

1. **Tag marking is not yet proven complete.** The last run (2026-11-30) was before the fallback that searches missing
   tags on the image. 2A is on 10 of 15 floor plans in that run. The fallback is built and tested with stubs, not yet on
   the real set. Until a new run shows every catalog tag on every plan where it appears, this cannot be claimed.
2. **Two tags were never found** (17 and 3B). Either they are not on the plans or the marking missed them. An estimator
   must check.
3. **Only one plan set has been run end to end.** Other architects' layouts, scanned sets and metric sets are untested.
4. **Scale regions** (more than one scale on one sheet, such as an enlarged plan) are not supported. A wrong scale
   region gives wrong lengths there.
5. **Heights are chosen per wall by the estimator.** The app lists the floor's heights, but does not decide from the
   drawing which walls go to the deck or the ceiling.
6. **Tracing is manual.** The app does not find wall lines from the drawing.
7. **Doors and windows** are not cut out of the board (an agreed rule), so the board is a little high where there are
   openings.
8. **The chatbot** reads text only. Its answers are checked, but they are not always as short as wanted, and a question
   worded far from the drawings can still miss.
9. **Revisions** carry work by sheet number and sheet size only. A sheet renumbered in the revision is not matched.
10. **Team use** is on one laptop only: no HTTPS, no backups, no hosted server. Two people editing the same wall: the last
    save wins; the screen refreshes every few seconds.
11. **No automated browser tests.** Screens were checked by hand with the browser tool, so a screen can break unnoticed.
12. **From the PlanSwift screenshot, not built:** markup colour, highlighter, notes, overlays, the digitizer record,
    single-click and send-data.
13. **The counting rules are drywall rules** (board, studs, track, screws, tape, mud). Other trades need their own rules.
14. **A test wall left in the demo project** may show up in its totals. Test data is in the "fresh run 2" project.

---

## 9. What is achieved

- The full pipeline from upload to takeoff and export (sections 5 and 6), running locally in Docker.
- The drywall takeoff rules: sides, layers, double sides, framing, screws, tape, mud, waste, sheets; each wall's formulas
  are shown.
- A height per wall, from the drawings, chosen by the estimator after each trace.
- Automatic reading of the scale, the legend, the wall types and the tag marks; the estimator reviews what the app is
  unsure of.
- Revisions, replace and restore of PDFs, with nothing deleted.
- The assistant with hybrid search, checks on numbers and drywall facts, a short fixed answer shape, and cost booking.
- Excel, CSV, annotated PDF and summary outputs.
- Team access per project, password reset, roles.
- Light and dark interface, the loading screen, the top ribbon and side rail, the set-scale box, right-click wall options.
- 419 automated tests, a documentation set, and the code on GitHub (`abdullah`, `dev`, `main` at one commit).

---

## 10. What is to be achieved

### 10.1 For the drywall trade (the current trade)

1. Prove tag marking on the Queens set and on at least three more plan sets, against estimator-marked plans: every
   catalog tag on every plan where it appears, and no mark in a note or a title block.
2. Give the estimator a short review list: the orange marks, the tags not found on a plan, and the sides not printed.
3. Scale regions: one sheet with more than one scale.
4. Height suggestions from the drawing for walls that obviously go to the deck or the ceiling (the estimator confirms).
5. Team pilot setup: a server with HTTPS, a nightly backup of the database and files, SMTP for password reset, a daily
   AI budget, and the checklist in `docs/PRODUCTION_CHECKLIST.md`.
6. Automated browser tests for login, upload, trace, takeoff and export.
7. A test set of about 50 real assistant questions with known answers, run after every change.

### 10.2 Making it work on any PDF layout and any architect

- Run the pipeline on at least five different plan sets: different architects, scanned sets, metric sets, detail-heavy
  sets.
- Make the page and legend rules tolerant of other layouts; keep the model for what the text cannot decide.
- Keep every decision with its evidence, so the estimator can see why a mark or a side was chosen.

### 10.3 Other trades, one at a time

Each trade is added as its own rules (legend fields, measurement type, materials and labour rules, review), on the same
base: upload, pages, legend, marks, tracing, export and the assistant. Candidate trades (the owner decides the list and
the order): painting, flooring, acoustic and drywall ceilings (as area), insulation, plaster, tiling, roofing, masonry,
concrete, doors and frames, windows, hardware, metals, carpentry, plumbing fixtures, HVAC items, electrical counts.

---

## 11. When will it be finished

The timeline uses the owner's estimates as its basis. Each figure assumes a full-time developer and an estimator
available for review. These are estimates, not promises. They depend on the test plan sets and on the estimator's time.

| Phase | Scope | Estimate (owner's figure in brackets) |
|---|---|---|
| A. Drywall to pilot-ready | 10.1, items 1 to 7 | 2 to 3 weeks [owner: 2 to 3 weeks for the drywall project alone] |
| B. Any PDF layout | 10.2 | about 2 weeks more [owner: about 2 weeks more] |
| C. Each further trade | 10.3, one trade at a time | [owner: longer than B]. Planning figure: a first trade about 2 to 4 weeks, each further trade about 1 to 3 weeks, depending on its rules and its test data |

Phases A and B together: roughly 4 to 5 weeks (the owner's 2 to 3 plus about 2). Then the trades one by one. The full
finish date is set once the trade list and its order are agreed.

**What the timeline depends on:**
- Plan sets for testing (at least five for B, and estimator-marked plans to prove the marks).
- The estimator's time to review marks and to say which answers are right.
- A decision on the server and hosting for the team pilot.
- The trade list and the order.

---

## 12. Risks and open decisions

| Risk or decision | Why it matters | Proposed handling |
|---|---|---|
| Tag marks may miss tags | A missed wall is a missed cost | Proof on several plan sets; the review list |
| A model can be wrong on a yes or no | A wrong yes could mark a note as a wall tag | Thresholds, verification, estimator review |
| Doors and windows not cut out | Board a little high | The owner's rule; can become a visible project setting |
| Heights chosen per wall by the estimator | Extra clicks per wall | Suggestions from the drawing (10.1 item 4) |
| Cost per project | About $0.08 per run plus chat on Queens; grows with more plans | Daily budget; cost report |
| Hosting | Local only today | Server, HTTPS, backups (10.1 item 5) |
| Client drawings | Confidential data | Access per project; keys only in `.env`; nothing committed |
| Open: which trades and in what order | Sets the timeline | The owner decides |
| Open: which chat model | Cost and answer quality | The owner confirms (Gemini in the local setup; DeepSeek is the code default) |

---

## 13. How to run it (short)

- Copy `.env.example` to `.env`, set the secret, add the keys you have, then `docker compose up -d --build`.
- Open http://localhost:3000. The API is on http://localhost:8000 (docs at /docs).
- Tests: `docker compose exec backend python -m pytest -q` (after `pip install -r requirements-dev.txt` in the container).
- Type check: `docker compose exec frontend npx tsc --noEmit`.
- Branches: `abdullah` (work); `dev` and `main` kept at the same commit, moved by fast-forward.
- Full steps: `docs/SETUP.md`.

---

## 14. API status: endpoints the screens do not use

The backend has 71 routes (66 API endpoints plus health, the API docs and the schema). The list below was made by
comparing every route with the paths the frontend calls, then calling the read-only ones on the demo project
(2026-11-30). Nothing was changed by these checks.

### 14.1 Called and working (tested, HTTP 200)

| Endpoint | What it returns | Used by the screens |
|---|---|---|
| GET /health | Service is up | No (for monitoring) |
| GET /projects/{id}/ai/cost | Total AI spend: $0.32 across 27 runs on the demo project | No (no screen shows it yet) |
| GET /projects/{id}/ai/runs | AI run history | No |
| GET /projects/{id}/assistant/start | Chatbot greeting and suggestions | Yes (chatbot) |
| GET /projects/{id}/document-context/search?q= | Search in the saved page text | No (the search box uses /projects/{id}/search) |
| GET /projects/{id}/export.csv | CSV of the takeoff | No (the screen offers Excel and PDF only) |
| GET /sheets/{id}/document-context | Saved context of one sheet | No |
| GET /files/{id}/document-context | Saved context of one PDF | No |
| GET /projects/{id}/document-context | Saved context of all PDFs (processing overlay) | Yes |
| GET /projects/{id}/training/stats | Counts for training data | Yes (training panel) |
| GET /projects/{id}/summary | Totals per wall type | Yes (summary table) |
| GET /sheets/{id}/items | Items on one sheet | Yes |

### 14.2 Exists in the code, no screen calls it (not tested with a call)

| Endpoint | What it would do | Status and note |
|---|---|---|
| GET /ai/runs/{run_id} | Read one AI run | Unused |
| PATCH /projects/{id}/wall-tags/{tag}/color | Change the colour of a wall type | Unused: colours are now picked in the wall picker |
| POST /sheets/{id}/wall-workflow/rescan | Search a floor plan for tags again | Unused: the screen has no rescan button |
| POST /sheets/{id}/walls/{wall_id}/review | Accept or reject one marked tag | Unused: the review panel only displays marks |
| POST /files/{id}/document-context/retry | Index the saved text of a PDF again | Unused: the retry button in the chatbot is for chat errors |
| POST /sheets/{id}/detect-rooms | Find rooms on a sheet | Unused; room detection is not part of the current workflow |
| POST /ai/runs/{run_id}/apply-rooms | Apply the rooms found | Unused, with the room detection above |
| GET /docs, /redoc, /openapi.json | API documentation for developers | Developer tools |

### 14.3 Older pipeline steps that still exist

- `wall_choice.py` and `wall_judge.py` call Gemini for wall annotation and judging. They belong to the older wall
  pipeline. The current analysis (Jev for pages and tags, code for legends and marks) does not need them for the
  Queens result. They run only where the older path is still switched on.
- Gemini annotation in `wall_pipeline_providers.py` is part of the same older path.

### 14.4 What to decide

1. Keep the unused endpoints for later, or remove them to keep the code smaller. Recommendation: keep the read-only
   ones (they are cheap and useful for an admin view) and remove or hide the room detection and the old annotation path
   after the other trades are planned.
2. Show the AI cost on the project page (the endpoint already works).
3. Offer CSV next to Excel and PDF, if the estimating software needs it.
