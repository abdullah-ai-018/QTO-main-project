# From PDF to marked tags

This page follows one PDF from upload to a floor plan with its wall tags marked, naming the module that does each
stage, the queue it runs on, the settings that control it, and what happens when something fails. Settings are in
`backend/app/core/config.py` (environment names are the upper-case form, for example `OCR_PAGE_TIMEOUT_S`).

## Overview

```
upload ─► check ─► render ─► OCR (only pages that need it) ─┐
 (API)    (API)  (renderer)        (indexer queue)           │
                  │                                          ▼
                  ├─► page text saved ─► embeddings     classify pages ─► read legends ─► find tags on floor plans
                  │     (indexer)         (indexer)        (worker, Jev)    (worker)         (worker, Jev)
                  └─► wall analysis job is queued when the render ends
```

The analysis (classify, legends, tags) runs once per PDF for the whole project. Scale verification happens inside it
for each floor plan. Claude verification and wall annotation run per floor plan, on demand, after the scale is verified.

## Services, queues and tasks

| Compose service | Celery queue | Concurrency | Tasks (in `backend/app/worker.py`) |
|---|---|---|---|
| `worker` | `celery` (default) | 4 | `run_ai_job` (the wall analysis, tag search, rescans, reverification) |
| `renderer` | `render` | 2 | `process_file` (render pages, then queue OCR, the analysis and indexing) |
| `indexer` | `indexing` | 1, `nice -n 10` | `index_document_context`, `embed_document_context`, `purge_document_context`, `retry_page_ocr`, `read_title_corner` |

Routing is `INDEXING_TASKS` and `RENDER_TASKS` in `worker.py`. A task that reads text or runs OCR belongs on the
`indexing` queue and the indexer must stay at concurrency 1 (OCR is slow and memory hungry; pages are read one at a
time). All tasks use `acks_late` and a prefetch of 1, so a killed worker hands its task back.

`process_file_task` does, in order: `pdf_processing.process_file` (render) → `_queue_scanned_ocr` (one OCR task per
waiting page) → `_start_uploaded_wall_catalog` (queues the `wall_catalog` analysis when Jev is configured) → always
`index_document_context_task` (which queues `embed_document_context` when it ends).

## Stages in order

| # | Stage | Module | What happens |
|---|---|---|---|
| 1 | Upload | `routers/files.py` | Streams the file to disk with its SHA-256. Rejects a non-PDF, an empty file, a file over `MAX_UPLOAD_MB`, or a body whose `Content-Length` is over the limit (413, in `main.py`). If the same hash was read before in this project, the earlier copy and all its work are restored and nothing is read again (`documents/revisions.py`). |
| 2 | Check | `pdf_processing.check_pdf` | Password-protected, damaged, empty or over `MAX_PDF_PAGES` PDFs are refused with a plain message and nothing is kept. |
| 3 | Render | `pdf_processing.process_file`, `PageRenderer`, `render_worker.py` | Each missing page is rendered to PNG in an independent child process (up to `RENDER_PROCS` = min(6, CPUs); a Celery prefork worker cannot start multiprocessing children, so `render_worker.py` is started as a separate process). Each page is read once: text, links, title block, ruled tables (budget `TABLE_TIME_BUDGET_S`, 20 s). The long side of the image is capped at `MAX_RENDER_PX` (8000) at `RENDER_DPI` (150). A thumbnail is made. Sheet number, title and scale come from the title block (`guess_sheet_info`). |
| 4 | Page text | `context/extract.py`, `context/indexing.py` | Text lines, dimensions, materials, fire ratings, tags, floor/clear/ceiling heights and section references are saved per page in the context database. See [DOCUMENT_CONTEXT.md](DOCUMENT_CONTEXT.md). |
| 5 | OCR | `documents/ocr_fallback.py`, `ocr.py`, `ocria.py`, `ocr_attempts.py` | See [OCR](#ocr). |
| 6 | Classify pages | `wall_workflow._catalog_job`, `wall_pipeline_providers.classify_page` | Jev looks at every page (picture, text and what the saved context knows) and answers a page kind (`floor_plan`, `wall_schedule`, `legend`, `detail`, `other`) and whether the page defines wall types. Pages go `AI_PARALLEL` (4) at a time. Afterwards plain rules in `local_page_kind.py` only demote: no printed scale means not a floor plan (`require_printed_scale`), egress/finish/furniture titles and details sheets are not floor plans (`demote_non_wall_sheet`), electrical/mechanical/plumbing/structural sheet numbers are not (`demote_other_trade_sheet`). A kind below `POSSIBLE` (0.55) confidence becomes `unknown`. |
| 7 | Scale | `documents/scale_verification.py` | For every floor plan the printed scale is read from the PDF text (`printed_plan_scale`). One reliable plan scale gives `method: automatic`, `scale_source: detected`, `scale_verified: true`. See [Scale](#scale). |
| 8 | Read legends | `wall_pipeline_providers.extract_wall_types` | The wall-information pages (flagged by Jev, plus any floor plan that prints a "WALL TYPES" style legend) are read from their text lines into catalog entries. Details are in [WALL_TAGS_AND_MATERIALS.md](WALL_TAGS_AND_MATERIALS.md). Saved on `wall_pages.wall_types`. |
| 9 | Find tags | `wall_workflow._mark_all_floor_plans`, `ai/tag_locator.py`, `ai/drawing_area.py` | Each catalog tag is located on every floor plan, `AI_PARALLEL` plans at a time. Marks are saved as `wall_instances`. A plan already searched is not searched again (a rescan or a partial earlier run excepted). The marks are shown once the scale is verified. |
| 10 | Meaning search | `context/semantic.py` | Each page's text is cut into chunks of about 700 characters and embedded with `EMBEDDING_MODEL` (`gemini-embedding-2`, `EMBEDDING_DIMS` 768) for the assistant. Vectors are kept in the context database. |
| 11 | Annotate and verify (per floor plan, on demand) | `wall_workflow._floor_job`, `_annotate`, `_verify` | Needs a verified scale. Wall boundaries come from the PDF's vector geometry (`detection/tag_walls.py`) at no AI cost; an ambiguous tag is resolved by a cheap crop call (`ai/wall_choice.py`, Gemini then a small Claude model); scans or untraceable tags fall back to Gemini annotation. Claude verifies the marks in batches of six (`CLAUDE_MODEL`, `WALL_CHECK_TIER2`). `WALL_CHECK_MAX_WALLS` (400) caps marks per plan. |

The wall analysis does not measure wall heights. Heights are measured only when an editor asks for one wall type
(`POST /sheets/{id}/section-heights`, see [WALL_TAGS_AND_MATERIALS.md](WALL_TAGS_AND_MATERIALS.md)).

### OCR

Only pages that have a drawing but fewer than `MIN_TEXT_LINES` (8) text lines and that matter are read: floor plans,
wall-information pages, legends, schedules, and pages whose title block gave no sheet number or title
(`ocr_fallback.needs_ocr`). A page with a text layer is never sent to OCR.

| Step | Detail |
|---|---|
| Queueing | After the render ends, `queue_scanned_pages` queues one task per waiting page, in page order, on the `indexing` queue. Scanned pages get a full-page read (`retry_page_ocr`); outlined drawings get a read of the title-block corner (`read_title_corner`). The wall analysis also runs an OCR pass (`wall_workflow._ocr_pass`) for pages that became relevant after classification; pages already in the cache are free. |
| Primary engine | PaddleOCR on a copy shrunk to `OCR_MAX_SIDE_PX` (2800). It gets `OCR_PAGE_TIMEOUT_S` (600 s) per page, and its own share `OCR_PADDLE_BUDGET_S` (180 s); after the first tile it stops early if its pace shows it cannot finish. |
| Secondary engine | With `OCR_ENGINE=paddle_then_ocria` (default), if PaddleOCR raises (out of memory included), runs out of time or finds no words, OCRia-nano-1 (through LiteParse, in a child process) reads the same page with `OCR_OCRIA_TIMEOUT_S` (300 s). `paddle` uses PaddleOCR only; `ocria` and `auto` put OCRia first. |
| Task limits | Soft `OCR_TASK_SOFT_LIMIT_S` (1440), hard `OCR_TASK_HARD_LIMIT_S` (1560). `ocr_task_limits()` raises both automatically if they are too low for the page or retry timeout plus the second engine. At the soft limit the page is saved as `timed out` and the queue moves on. |
| Retry | The estimator's **Retry OCR** button (project page, Sheets tab, per page) calls `POST /sheets/{id}/ocr/retry`: 202 at once, one worker task with `OCR_RETRY_TIMEOUT_S` (900 s). 409 when OCR is off or the page is already being read. The cached result is replaced only when the new read finds words. The rest of the PDF keeps processing while the page is read. |
| Crash safety | A native crash or out-of-memory kill takes the worker process down. Before each engine call a note is written beside the sheet image (`*_ocr_try_*.json`). The task is redelivered (`reject_on_worker_lost`), skips the engine that crashed, and after `MAX_DEATHS` (3) marks the page failed. |
| Cap | `OCR_MAX_PAGES_PER_PDF` (0 = no cap). With a cap the pages past it are marked `skipped: over the per-PDF limit`. `OCR_ENABLED=false` turns OCR off. |
| Storage | Words are cached next to the sheet image as `*_ocr.json`, with the engine in `*_ocr_engine.json`. The state is saved on `wall_pages.ocr`: `status`, `reason`, `seconds`, `engine`, `at`, and a `pending_until` while a task is queued. |
| Setup | The backend image installs `requirements-ocria.txt` and pulls the weights (about 60 MB) with `lit models pull ocria-nano`; neither step fails the build. The `ocria_models` volume (worker, indexer) holds them. If the pull failed: `docker compose exec indexer lit models pull ocria-nano`. Until then OCR works with PaddleOCR alone. |
| Licence | The OCRia-nano-1 weights are under a modified Open RAIL-M licence (free only under $2M revenue and funding, never for a product competing with LlamaParse or LlamaCloud). The owner approved it for this project; read it before using it elsewhere. |

### Scale

`printed_plan_scale` reads the scales printed on the sheet and the drawing titles around them. A scale under an
enlarged plan counts as a plan scale; under a detail, section or elevation it does not. Scales larger than 1" = 1'-0"
(`PLAN_MAX_INCHES_PER_FOOT`) are ignored. A full-page picture (a scan), "not to scale"/"as indicated", no scale, or two
different plan scales gives `method: unresolved` and the estimator sets it by hand. A scale already settled by the PDF
or the estimator is never read again. Manual ways (`PATCH /sheets/{id}`, `scale_source`): `preset` (a standard scale
from the Scale menu) and `calibrated` (two clicks on a known length with the Set scale tool); both are verified at once.
Changing a scale recomputes every traced quantity on the sheet.

## Status values

| Where | Values |
|---|---|
| `plan_files.status` | `uploaded`, `processing`, `ready`, `failed` |
| `ai_runs.status` | `queued`, `running`, `paused` (waiting for a scale), `done`, `failed`, `applied`, `dismissed` |
| `ai_runs.kind` | `wall_catalog` (per PDF), `wall_workflow` (per floor plan), `wall_reverify`, `section_heights`, `assistant`, `room_detect` (room detection) |
| File workflow state (`GET /projects/{id}/wall-workflow`) | `rendering`, `queued`, `running`, `done`, `failed`, `idle` |
| Sheet workflow state | `idle`, `queued`, `running`, `waiting_scale`, `done`, `failed`; stage `pdf_upload`, `page_classification`, `wall_information`, `wall_identification`, `scale_verification`, `red_detection`, `gemini_annotation`, `claude_verification`, `estimator_review`, `final_results` |
| Page `catalog_stage` | `page_classification`, `wall_information`, `ready` |
| Mark `review_status` | `pending`, `kept`, `removed` |
| OCR state | `read`, `read from cache`, `skipped: over the per-PDF limit`, `timed out`, `could not read`, `ocr pending` (waiting for its task), and `pending: true` on the API while a retry is queued |
| Context page status | `ok`, `needs_ocr`, `no_text`, `failed`, pending |

## The processing gate

`pdf_processing.processing_state` gives each PDF six steps, in order, each `done`, `running` or `failed` with a message:
`render`, `page_text`, `title_block`, `classify`, `ocr`, `wall_tags`. `GET /projects/{id}/processing` and the `processing_*`
fields of `GET /projects/{id}/files` return them; the upload popup (`ProcessingPopup.tsx`) draws them.

- `processing_done` is true when no step is `running`, except `title_block` and `ocr`, which are background steps that
  never lock the PDF (they still say how many pages are left).
- A `failed` step does not lock the plans; it shows a warning and the sheets open without its result. The only
  refusal is a PDF whose render failed with no page at all.
- `GET /sheets/{id}`, the sheet image, wall-takeoff runs and the sheet workflow answer **409** until the gate is done.

## Settings that control the pipeline

| Setting | Default | Effect |
|---|---|---|
| `RENDER_DPI`, `MAX_RENDER_PX` | 150, 8000 | Page image resolution and size cap |
| `TABLE_TIME_BUDGET_S` | 20 | One page's ruled-table search |
| `MAX_UPLOAD_MB`, `MAX_PDF_PAGES` | 300, 600 | Upload limits |
| `AI_PARALLEL` | 4 | Pages sent to a model at once in classification and tag search |
| `WALL_CHECK_MAX_WALLS` | 400 | Marks per floor plan before the plan is refused |
| `RENDER_TASK_SOFT_LIMIT_S` / `_HARD_LIMIT_S` | 5400 / 6000 | Render task limits |
| `AI_JOB_TASK_SOFT_LIMIT_S` / `_HARD_LIMIT_S` | 5400 / 6000 | Analysis task limits |
| `CONTEXT_TASK_SOFT_LIMIT_S` / `_HARD_LIMIT_S` | 600 / 720 | Page-text indexing and embedding limits |
| `OCR_ENABLED`, `OCR_THREADS`, `OCR_ENGINE` | true, 4, `paddle_then_ocria` | OCR on/off, threads, engine order |
| `OCR_MAX_SIDE_PX`, `OCR_PAGE_TIMEOUT_S`, `OCR_PADDLE_BUDGET_S`, `OCR_OCRIA_TIMEOUT_S`, `OCR_RETRY_TIMEOUT_S`, `OCR_TASK_SOFT_LIMIT_S`, `OCR_TASK_HARD_LIMIT_S`, `OCR_MAX_PAGES_PER_PDF` | 2800, 600, 180, 300, 900, 1440, 1560, 0 | OCR budgets, see above |
| `AI_DAILY_BUDGET_USD` | 0 | New jobs are refused (HTTP 402) once the company's spend today (UTC) reaches it |
| `DB_IDLE_IN_TRANSACTION_TIMEOUT_S`, `DB_STATEMENT_TIMEOUT_S`, `DB_LOCK_TIMEOUT_S`, `CONTEXT_DB_STATEMENT_TIMEOUT_S` | 900, 120, 5, 15 | Postgres session limits on every connection (`core/pg_session.py`) |
| `MIGRATE_STATEMENT_TIMEOUT_S`, `MIGRATE_MAX_RETRIES`, `MIGRATE_RETRY_DELAY_S` | 600, 120, 3 | Startup migration |

## Failure and retry behaviour

| Case | What happens |
|---|---|
| Password-protected, damaged, empty or over-long PDF | Refused at upload with a plain message; nothing is stored |
| One page cannot be rendered or read | The page is left out, the others are kept; the file is `ready` with a note; the `render` step is `failed` and names the page. A PDF fails only when no page is readable |
| Render task passes its time limit | The PDF is `failed` with "took too long"; pages already saved, with their text, are kept |
| The worker stops half way | The upload is resumed: saved pages are kept and only the missing ones are made |
| Replacement PDF fails | The PDF it replaces stays in use; nothing is hidden (`replaces_id`, `archive_replaced`). The old copy is archived only when the new one is ready |
| The same plan is uploaded again | Same hash: the earlier copy is restored with its work. Otherwise the new one is processed and the old one archived |
| A model call fails, or the daily budget is used up | The page gets a warning; the other pages go on. A page that fails classification is `other` (nothing saved for it). The failure is raised at the end of the run, and "Retry analysis" classifies only the missed pages |
| Analysis job passes its soft time limit | What was saved is kept and the job is queued again, up to `MAX_RESUMES` (4) times (`ai_tasks.py`); then it is `failed` ("Run it again") |
| A job is lost (worker killed) | `clear_stuck` (`routers/ai.py`) marks a run `running` with no update for 30 minutes, or `queued` for 6 hours, as failed. The gate treats work that should have started or finished 30 minutes ago (`STUCK_GRACE_S`) as lost: the step shows `failed` and no longer locks the PDF |
| Page-text indexing past its hard limit | Reported failed after the hard limit plus 120 s; "Retry indexing" is `POST /files/{id}/document-context/retry` |
| Meaning-search embedding fails | The assistant uses keyword search alone; the next run embeds what is missing |
| A scanned page no engine can read | The page still opens; its OCR state says why; **Retry OCR** reads it again with the longer limit |
| Tag search fails on one floor plan | That plan gets a warning ("Wall tags could not be marked on this floor plan: ..."); the others go on; "Retry wall tags" searches only the missed plans |
| A legend is in another PDF of the project | Floor plans searched before the legend existed stay unsearched; a later PDF that brings the legend searches them (`_waiting_elsewhere`) |
| Concurrent jobs of the same kind on one sheet or PDF | 409 "already running" (`routers/ai.enqueue`) |

## Rescan

`POST /sheets/{id}/wall-workflow/rescan` looks for the tags on one plan again. It retires marks nobody reviewed whose
tag left the wall-type list or that the text no longer shows (they stay in the history and return if read again), takes
a changed legend definition for unreviewed marks, and asks Claude only about marks it added or changed. Nothing is
retired when the search was incomplete, when a callout was dropped only by a score within 0.2 of its floor, or before the
whole run has succeeded (the list waits in the page coverage as `rescan_pending` and is applied at the end).

## Where data is stored

| Data | Place |
|---|---|
| Projects, PDFs, sheets, wall types, traced walls, jobs, tag marks | Application PostgreSQL (`db`): `projects`, `plan_files`, `sheets`, `wall_pages`, `wall_instances`, `classifications`, `takeoff_items`, `ai_runs`, `section_height_results`, `sheet_markups`, `wall_type_colors`, `wall_labels`, `document_context_deletions` |
| Page text, entities, references, embeddings | Context PostgreSQL (`context-db`), a separate database so it can be rebuilt without touching the takeoff |
| PDFs | `/data/storage/projects/<project>/files/<file id>.pdf` (Docker volume `storage`) |
| Page images, thumbnails, OCR caches and attempt notes, compare images | `/data/storage/projects/<project>/sheets/` |
| OCR model weights | Volumes `ocr_models` (PaddleOCR) and `ocria_models` (OCRia) |
| Queue | Redis |

## Checking a plan set without spending anything

The text rules run offline:

```
docker compose exec backend python scripts/check_page_rules.py PDF [--pages 1-12] [--json out.json]
```

It prints each page's sheet number and title, what the plain text rules say about the page kind, and the wall types the
legend readers find (no model call). The text rules are only a pre-check: in a real run Jev decides the page kind.
`backend/tests/regression/run_regression.py` compares the same offline rules with `expected.json` for known plan sets
(skipped unless `PLAN_DIR` is set; see `backend/tests/README.md`).
