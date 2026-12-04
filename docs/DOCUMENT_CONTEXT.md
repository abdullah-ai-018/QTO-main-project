# Document context storage

An upload keeps its original PDF and rendered page images in the existing QTO storage volume. Each completed render also writes that page's context to `drywall_context`, a separate PostgreSQL database on the private Compose network. The context service has its own `context_pgdata` volume.

## What gets saved

| Record | Saved fields and links |
|---|---|
| Document | Existing upload UUID, project UUID, original filename and file reference, page count, and PDF metadata |
| Asset | Stable ID for the original PDF, page image or thumbnail, linked to its source document or page |
| Page | Existing sheet UUID, document UUID, PDF page number, sheet number and title, page and thumbnail references, dimensions, DPI, scale and extraction status |
| Text | Stable text IDs, page UUID, original text, pixel bounding boxes, source and OCR confidence when available |
| Category | Category ID and a separate link ID for each category attached to a page |
| Entity | Stable entity ID, page UUID, kind, label, normalized value and source evidence |
| Reference | Stable reference ID, source page UUID, printed or native link evidence, and target page or entity ID when one target can be identified |

Coordinates use the rendered page's pixel dimensions. Original text and OCR evidence remain separate from the normalized search values. Text indexes support lookup by phrase, and document relationship records use source IDs from the current PDF. Missing and ambiguous references retain their evidence and status.

## One read per page

Each page is read once, and every stage uses that read (`pdf_processing.PageRead`):

- The render process (`render_worker.py`, up to six at once) renders the page image and reads the page: decoded text
  blocks, words, pictures, drawing-stream size, links, annotations, the page label and whether it has vector drawings.
  The read travels back to the upload as JSON.
- The same process finds the page's ruled tables, within `TABLE_TIME_BUDGET_S` (`table_time_budget_s`, default 20 s).
  Tables are searched on every page, inside the page's own document: the search has finished (or stopped) before the
  document is closed, so no search ever touches a closed page. A page with no ruled tables records `tables: no tables`
  in `metadata.tables.note` as soon as the search returns. A search that runs past its budget stops itself, the page
  keeps its text, and its context records `tables skipped: time limit`. A search that fails records
  `tables skipped: search failed`. The note is never silent and a table search never fails a page.
- The upload collects every page's read before it writes the set-wide title context (repeated title block text, the
  drawing list). Then it saves each page's context from the read. A page no render process read is read once in the
  upload, and its tables are searched within the same budget.
- Shifted fonts are decoded per font and per page (`font_shift`): a font whose text decodes to dictionary words
  (WALL, TYPE, PARTITION, FLOOR, ...) after one constant shift is shifted back, and a font with only callouts (2A, 3B) is
  decoded when its codes are mostly outside the printable range. The decoded fonts are listed in `metadata.fonts_decoded`.

Each PDF page has one context row, whatever happens to it. Its `status` is one of:

| Status | Meaning |
|---|---|
| `ok` | The page's text, tables (when found), title block, scale and entities are saved. |
| `needs_ocr` | The page has no text layer, or its text layer is not all there. Its OCR is queued or was not readable; `error` says which. |
| `no_text` | The page has no text at all (no text layer, no OCR text). Its `text_source` is empty and `error` says so. |
| `failed` | The page could not be saved. Its `error` gives the reason and the retry button saves it again. |
| `pending` | The indexing run reached its time limit before this page was saved. The next run (or the retry) saves it; until then the page's `page_text` step is not done. |

A page with no text is never dropped. `GET /files/{id}/document-context` lists the status of every page. Older releases
wrote `ready` for a fully saved page; it is still read as saved, so projects analysed before the rename do not stay
locked. A page saved again gets one of the names above.

## Processing gate

A PDF is ready to open only when its processing is done. `processing_state` (`services/documents/pdf_processing.py`)
computes the gate from the saved records; nothing is stored separately, so it cannot go stale. Its steps:

| Key | Done when | Message while not done |
|---|---|---|
| `render` | The PDF is `ready` and every page has a sheet | Rendering pages: n of m |
| `page_text` | Every page's context row has status `ok`, `needs_ocr`, `no_text` (or the legacy `ready`) | Saving page text: n of m (failed: names the pages) |
| `title_block` | No sheet is waiting for its title block corner to be read | Reading sheet numbers and titles: n left |
| `classify` | Every page has its page classification | Classifying pages: n of m |
| `ocr` | No scanned page is waiting for OCR (pending count 0) | Reading scanned pages with OCR: n left |

A sixth step, `wall_tags`, is the tag search (see `PIPELINE.md`).

Each step is `done`, `running` or `failed`. Only a `running` step keeps the PDF locked: a `failed` step, including one
that is stuck (a lost or killed task), is settled and shown as a warning, and the sheets open without its result. The
exception is a render that failed with nothing to open, which stays refused. A page that could not be rendered is left
out; unclassified pages of a failed analysis are shown as `other` and "Retry analysis" classifies only those. Work that
never started counts as lost 30 minutes after the pages were saved; a queued OCR page when its pending time lapses.
`GET /projects/{id}/processing`
returns the project's `processing_done` and, for each PDF, `processing_done`, `steps` (key, label, state, message) and
`blocking` (the message of the first step that locks it). The file list (`GET /projects/{id}/files`) carries the same
`processing_done` and `processing_steps` on each PDF. While the
gate is closed, `GET /sheets/{id}`, `GET /sheets/{id}/image`, `POST /sheets/{id}/wall-runs` and
`POST /sheets/{id}/wall-workflow` answer 409 with `Processing is not finished yet: <step message>`. OCR runs only on a page
with no text layer; a page that has text is never sent to OCR.

## Rendering and retries

The renderer commits each sheet and its image artifacts before saving native and cached text in a separate transaction. Once rendering completes, each scanned page is queued as its own OCR task on the `indexing` queue, one page at a time, in page order (a timed-out page is saved as "timed out" and the queue moves on; the retry endpoint is described in `PIPELINE.md`). Existing upload size settings determine which files the server accepts. Context extraction runs locally, from the page reads above.

The saved text is not shown as a screen: the chatbot and the plan viewer read it. A retry runs from `POST /files/{id}/document-context/retry`, and a page whose text could not be saved can be indexed again without rendering.

The source project governs access. Deleting a PDF or project records a cleanup request for its context graph. Context browsing and search require the same project access as the source files.

## Local deployment

`docker compose up --build -d` starts the private `context-db` service alongside the existing app. Use `CONTEXT_DATABASE_URL` to connect the API and worker to your provisioned PostgreSQL database, or use the local Compose defaults. Set `CONTEXT_DB_PASSWORD` and a matching URL-encoded database URL when overriding the bundled database credentials.

Future estimator questions can retrieve source excerpts and resolved references from the saved records. The search API returns source IDs, page numbers and evidence coordinates for citations.

## Verification

| Check | Observed result |
|---|---|
| Existing plan set in the running Docker stack | All 34 pages ready in `drywall_context`. The upload record is in `drywall`, and the original PDF is on the app's storage volume. |
| Live context data | 18,636 text records, 5,675 entities, 52 page-category links, 12 reference candidates and 69 asset records. |
| Live search | `cellar plan` returned coordinate-linked evidence on page 10, among other pages. |
| Generated 128-page PDF through the renderer in isolated databases | All 128 context pages ready. Page 128 text and the page 1 → 128 link were both verified. |
| Upload-side time of a 39-page CAD set (616 Hartman Lane), render processes plus context extraction, no database or AI | Before: 276 s render (every page's tables searched in full, about 37 s a page) + 44 s extraction = 320 s. After: 229 s render (28 of 39 pages hit the 20 s table budget and say so) + 6 s extraction = 235 s. |

The live plan's 12 reference candidates had no confirmed target at verification time. The generated PDF verified explicit source-to-target links with matching page IDs.

## Entity kinds the chatbot uses for heights

Floor plans print no heights, so the section sheets they point at are read (`extract._floor_heights`): `floor_level`
(level marks such as 1ST FL.), `floor_height` (the floor-to-floor dimension between two marks), `clear_height` (a
vertical dimension drawn inside the building between two marks, with the room name beside it), `floor_dimension`
(other tall dimensions near the marks) and `ceiling_height` (a ceiling or "A.F.F." note, joined with the line
before it). The chatbot groups them into floor, deck and ceiling heights. `EXTRACTOR_VERSION` (now 11) is raised
whenever extraction learns something new, and older saved pages are indexed again.
