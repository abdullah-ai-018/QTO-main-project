# From PDF to marked tags

## Stages

```
upload ─► check ─► render pages ─► save page text ─► classify pages ─► read legends ─► mark tags ─► ready
 (API)    (API)     (worker)         (worker)           (worker)         (Jev)          (Jev)
```

| # | Stage | Where | What happens |
|---|---|---|---|
| 1 | Upload | `routers/files.py` | The file is streamed to disk with its SHA-256. The copy it replaces (same content, same name, or the PDF picked for Replace PDF) is archived only once the new one is ready (`pdf_processing.archive_replaced`). |
| 2 | Check | `pdf_processing.check_pdf` | Password, damage, empty and page-count limits; a clear message on refusal |
| 3 | Render | `pdf_processing.process_file`, `pdf_processing.PageRenderer`, `render_worker.py` | Every missing page starts rendering at once in up to six background processes (`RENDER_PROCS`), on the `render` queue (its own `renderer` worker). Each process also finds the page's ruled tables. The analysis takes each page when it is ready. The thumbnail is made from the page image. The PDF's status is `processing` while it is read; the wall workflow reports `rendering` with the pages done, and an analysis request is accepted and starts when the PDF is ready. A sheet opens only once the PDF's processing gate is done (render, page text, title block, classification, OCR and the wall tag search; see `DOCUMENT_CONTEXT.md`). A failed or stuck tag search is shown as `failed` with a retry, and does not keep the plans locked. |
| 4 | Sheet info | `guess_sheet_info`, OCR | Sheet number, title and scale from the title block, including a number printed in pieces ("A" above "1.0"); scanned pages are read with OCR |
| 5 | Page text | `services/context/extract.py` | Text lines, dimensions, materials, ratings, tags, floor heights, clear heights, ceiling heights and section references are saved per page |
| 6 | Classify | `wall_workflow._catalog_job` | A drawing title with its scale beside it settles a floor plan (`local_page_kind.py`). A plan named in a note, a roof or other-trade plan, or a title with no scale on a notes or details sheet is left to a small Gemini model (`page_analysis.py`), which reads the page's saved text (no picture is sent), names each drawing with its title and scale and says whether the page defines wall types. Jev reads only a page with no text (a scan) or one Gemini could not read. A page is a floor plan only when a wall plan is among its drawings and a scale is printed on it |
| 7 | Read legends | `wall_pipeline_providers` | Tag rows that describe a wall (rated, partition, studs, GWB, CMU ...) become catalog entries with their evidence, whether numbered (1, 2A), lettered (A to F in a "Partition Types" legend) or coded (WT-3). Sheet references (A-6.2), phone and fax lines and finish or fixture codes are never wall types. A floor plan that prints a wall legend ("WALL TYPES", "PARTITION LEGEND" ...) is read too, for every plan, and a legend row on it keeps its own definition for that sheet: when two sheets define a tag differently the catalog lists the other definition (`other_definitions`), the wall type is not rewritten by the other sheet, and a wall traced on it carries its own sheet's legend (`evidence.legend`) and is flagged. A page or model call that fails is reported at the end of the run and never stops the other pages. A tag with no wall wording is kept only when it stands alone on a wall-information page near its heading, flagged for review |
| 8 | Mark tags | `tag_locator.py` | Each catalog tag, lettered or numbered, is located on every floor plan (text layer, then OCR, then the image), four plans at a time. Every floor plan is searched while the PDF is processed, verified scale or not; the marks are returned only once the scale is verified, with no new model call. A tag printed in a side panel of the sheet is not a wall: `drawing_area.py` finds the title block strip by its long ruled line with title block fields (sheet number, drawn by, date ...) beside it, on the right, left or bottom, whatever its width, and a tag with words beside it under a NOTES, KEYNOTES or LEGEND heading is a list row; a sheet whose title block cannot be found keeps only the right 10% out, and a mark Jev alone boxes on the picture is dropped only inside a strip that was really found. A page already searched is not searched again (except by a rescan, or when a page of the PDF failed to read while it was searched: the retry searches it again and only adds marks). With no wall types the pages stay unsearched, and a later PDF that brings the legend searches them. A lettered tag in the catalog is always marked (Jev only sets its confidence and the review flag). A bare number or a single letter is kept only where it is printed alone and Jev scores it above a floor (0.25 for a number, 0.55 for a letter, because a letter is also a grid bubble), flagged for review below 0.75 |
| 9 | Scale | `scale_verification.py` | The plan's printed scale is read and verified automatically; the scale under an enlarged plan counts as a plan scale, the scale under a detail or elevation does not. Scales larger than 1" = 1'-0" (details, misread text) are ignored; a sheet with two real plan scales is left for the estimator |
| 10 | Meaning search | `context/semantic.py` | Each page's text is cut into ~700-character chunks and embedded (Gemini Embedding 2, 768 numbers) for the chatbot. About 3 US cents for a 34-page set |

A page is not a floor plan when its sheet title names an egress or life safety drawing, a finish plan, or a canopy, kiosk, equipment, furniture or sign drawing (unless the title also names a wall plan, as in "FLOOR PLAN & FINISH PLAN"), or (when only a model read it)
details, sections or schedules with no "plan" in the title. A bare number that the same sheet's keynote list describes
is not marked as a wall tag; if that note is about a wall, the mark is kept for review.

The word "partition" alone does not make a wall information page: the line must also say which partition (a type, detail, rating, construction or code).

Wall types drawn as titled section details (tag and name in large type with the drawing's scale under it, the
construction in leader notes around the drawing) are read by `_detail_legend_candidates`: each title takes the notes
printed in its own column above it, without scale lines, stamps or the general notes under the drawing; a board noted
twice is on both faces, one board on a drawing that marks interior and exterior is on the side it is written on. A word
and a size ("EXG 8\"") is not a tag, and a tag printed alone in several places on a page with no types heading is a
callout, not a legend row.

On a page with readable text, a tag only Jev reads from the picture is marked when both its scores are 0.75 or more,
the page prints nothing else at that spot, and (beside tags the text does read) it does not look like symbol lettering
("1C" and "IC"). A letter or number beside a sheet number that has other lone letters around it is an elevation marker (for a lettered tag at least one of those must be another letter, so a tag beside a detail bubble and keynote numbers stays).

A rescan of a floor plan retires the marks nobody has reviewed whose tag left the wall-type list or that the page text
no longer shows (they stay in the history and come back if read again), and takes a changed legend definition. Nothing
is retired when the search was incomplete, when a callout was left out only by a Jev score within 0.2 of its floor, or
before the whole run (annotation and verification) has succeeded: the list waits in the page's coverage
(`rescan_pending`) and is applied at the end. Claude verifies only the marks the rescan added or changed; the others
that were never checked get a "not checked" assessment and can be reverified one at a time.

Stages 6 to 9 run once per PDF for the whole project, not per user. While they run, the project page shows the
progress; a teammate who did not upload sees a slim notice.

**The processing popup.** On upload the popup (`frontend/components/project/ProcessingPopup.tsx`) reads
`GET /projects/{id}/processing` and shows the steps of each PDF in order: render, page_text, title_block, classify and
ocr. Each step is `done`, `running` or `failed` with its message (the step it is blocked on comes from the response's
`blocking`). The popup says "Done. You can open the floor plans now." when `processing_done` is true, and has a Close button
while processing runs. Sheets and the wall analysis answer 409 until the gate is done (see `DOCUMENT_CONTEXT.md`).

## Timings

Measured on a real 34-page, 25 MB plan set (Queens), on a laptop with Docker:

| Part | Time |
|---|---|
| Render and save the text of 34 pages | about 225 s (313 s one process at a time) |
| Classify pages | about 100 s |
| Read legends | about 5 s |
| Mark tags on 15 floor plans | about 110 s |
| **Whole PDF, upload to ready** | **about 8 minutes** (about 11 minutes before the model calls ran in parallel) |
| AI cost of the analysis | about 3 US cents |

Rendering is limited by the computer's processor and disk (a page image takes about two seconds to save as PNG).
The wait in stages 6 and 8 is the model's answer, which is why those two send several pages at once
(`AI_PARALLEL`, default 4).

## When something goes wrong

| Case | What happens |
|---|---|
| Password-protected, damaged, empty or over-long PDF | Refused at upload with a plain message; nothing is stored |
| One page cannot be rendered or read | The page is left out, the others are kept, and the PDF row names it (the file is `ready` with a note; it fails only if no page is readable). The gate shows the render step as `failed` and opens the other pages; the analysis reads them |
| The analysis fails while pages are being classified, or never starts | The `classify` step shows `failed` with the reason; the sheets open, an unclassified page is shown as `other` (nothing is saved for it), and "Retry analysis" classifies only the missed pages |
| A step is lost (OCR task, page text indexing, a render killed half way) | After its time limit (or 30 minutes for work that never started) the step shows `failed` and no longer locks the PDF. Only a running step locks; a PDF whose render failed with no page stays refused |
| The render task reaches its time limit | The PDF is `failed` with "took too long" (never taken for one bad page); pages already saved, with their page text, are kept |
| A page's picture is huge or very long | The long side is capped at `MAX_RENDER_PX` (8000), so a page never needs more than about 64 million pixels |
| Sheet titles that need the whole set (drawing list, text repeated on every title block) | Each page is saved with its context as soon as it is rendered, with the title read from the page; once every page is read, a title the set reads differently replaces it and that page's context is saved again |
| "3/A-300", "SEE SHEETS A-5.1 AND A-300" | Saved as references of the page (`printed_sheet_reference`, `section_reference`) and resolved to pages; `context.store.sheet_relations` reads them, also across the PDFs of a project |
| The worker stops half way | The upload is resumed: pages already saved are kept and only the missing ones are made |
| A model call fails, a page image cannot be opened, or the daily budget is used up | The page gets a warning; the others go on. The analysis can be started again and only the missing work is paid for |
| The replacement PDF fails | The PDF it was replacing stays in use; nothing is hidden |
| A scanned page with no text | OCR reads it; if that finds nothing the page still opens, but its number stays "Page N" |
| The same plan is uploaded again | The new one is processed; when it is ready the old copy is archived (hidden, kept) |

## Reading plans that differ from the test set

The code does not assume a layout. Floor plans, wall pages and sections are recognised by what is printed on them.
If a plan set prints its wall types differently (for example as tag cells, `1`, `2a`, `10`, with the text beside
them) there is a reader for that too (`_cell_legend_candidates`). When a page has no readable text the model reads
the image. Known limits: wall materials drawn only inside a detail (not printed as text) cannot be read into the
catalog, and heights are found only where the sections print level marks.


## Checking a new plan set without spending anything

Before trusting a run on a plan set nobody has tried, run the text rules on it. They call no model:

```
docker compose exec backend python scripts/check_page_rules.py /data/storage/.../plans.pdf
```

It prints each page's sheet number and title, what the text rules decide (a floor plan, a wall-information page,
"other", or `Jev` when the model has to look at the page) and the wall types read from the legend pages. Check that the
floor plans are the plans, and that the wall tags are the tags the legend prints.

## Added stages (OCR fallback, section heights, wall parts)

- **OCR queue (indexing queue, `services/documents/ocr_fallback.py`):** pages with fewer than 8 text lines that are drawings and matter (floor plans, wall information, legends, pages with no sheet number) are read with OCR on a shrunk image (`OCR_MAX_SIDE_PX`, default 2800). Once the PDF has rendered, each such page is queued as its own OCR task, one page at a time, in page order. A page that has a text layer is never sent to OCR.
  - **Timeout:** PaddleOCR stops starting new tiles on a page after `OCR_PAGE_TIMEOUT_S` (default 600 s); the second engine then has `OCR_OCRIA_TIMEOUT_S` (default 300 s). The task's soft and hard limits (`OCR_TASK_SOFT_LIMIT_S` 1440, `OCR_TASK_HARD_LIMIT_S` 1560) cover both and are raised automatically if set too low. A page no engine reads is saved with its reason, the task returns and the queue moves on to the next page.
  - **Retry:** `POST /sheets/{id}/ocr/retry` queues one more read of that page with the longer `OCR_RETRY_TIMEOUT_S` limit (default 900 s) and returns 202 at once. The page shows `pending` while it runs. The cached result is replaced only when the new read finds words. It answers 409 when OCR is off or the page is already being read. `GET /sheets/{id}/ocr` gives the page's state (read, read from cache, skipped, timed out, could not read) with its reason.
  - **Limit:** `OCR_MAX_PAGES_PER_PDF` (default 0, no cap). Results are cached in `*_ocr.json`; a skipped page keeps a warning. The title block corner of a text-less page is read the same way.
- **OCR engines (`OCR_ENGINE`, `services/documents/ocr.py`, `ocria.py`):** pages are read one at a time. The default, `paddle_then_ocria`, reads a page with PaddleOCR; if that raises (out of memory included), runs out of time or finds no words, OCRia-nano-1 (LiteParse) reads the same page. If both fail, the page is marked "could not read" (or "timed out") with what each engine did, is skipped, and can be retried from the page list. `paddle` uses PaddleOCR only; `ocria` and `auto` put OCRia first. Both engines return the same word list in sheet pixels; the cache (`*_ocr.json`) keeps that shape, and the engine that read it is saved beside it (`*_ocr_engine.json`) and on the page's OCR state (shown in the page list).
  - **Native crash:** a crash or out-of-memory kill takes the worker process with it. Before each engine call a note is written beside the sheet image (`*_ocr_try_*.json`, `ocr_attempts.py`). The OCR task is redelivered (`reject_on_worker_lost`), skips the engine that crashed, and after three deaths marks the page failed.
  - **Setup:** the backend image installs `requirements-ocria.txt` and pulls the weights (about 60 MB) with `lit models pull ocria-nano`; neither step fails the build. The `ocria_models` volume (worker, indexer) is filled from the image. If the pull failed (no network), run it once: `docker compose exec indexer lit models pull ocria-nano`. Until then OCR works with PaddleOCR alone.
  - **Time budgets:** PaddleOCR's limit is checked between tiles. OCRia runs in a child process of LiteParse that is killed at `OCR_OCRIA_TIMEOUT_S`.
  - **Not covered:** a single PaddleOCR tile call that never returns is ended by the task's hard limit; the page then shows its OCR as lost, and a retry skips PaddleOCR.
  - **Licence warning:** the OCRia-nano-1 weights are under a modified Open RAIL-M licence, free only for organisations under $2M revenue and under $2M funding and never for a product that competes with LlamaParse or LlamaCloud. The owner approved it for this project; read it before using this anywhere else.
- **Section heights:** `services/ai/section_heights.py` finds the height variants of a wall type from the sections (printed, computed from level marks, or measured by one Gemini crop only when no printed number exists). The wall analysis never calls the model for heights. An editor asks for one wall type at a time from the chatbot ("Measure from the section with AI"), which calls `POST /sheets/{id}/section-heights {tag, refresh}`; the answer is cached in `section_height_results` and booked as `ai_runs` kind `section_heights`. A measured height is written to a traced wall only when the estimator chooses it ("Use this height", `PUT /items/{id}/wall-heights`, source `section`). `GET /sheets/{id}/section-heights?tag=` returns the saved answer.
- **Chatbot heights:** `POST /projects/{id}/assistant/chat` also returns `height_options` (each height with its source, sheet and page, copied from the saved context) and, for an editor, `measure_action` when a wall type has no legend or section height. A traced wall type with a saved split is answered with its split (`Traced walls (A3): 10 ft and 8 ft, half each.`).
- **Wall parts:** a traced wall's `evidence.parts` (share, height_ft, height_label, source) gives each part its own height; `materials.item_height` is area-weighted and `wall_runs.height_hint` reads deck/ceiling/partial from the legend. `PUT/DELETE /items/{id}/wall-heights`.
