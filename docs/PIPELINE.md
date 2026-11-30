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
| 3 | Render | `pdf_processing.process_file`, `render_worker.py` | Pages are rendered eight at a time in separate processes. The next batch renders while the current one is saved. The thumbnail is made from the page image. |
| 4 | Sheet info | `guess_sheet_info`, OCR | Sheet number, title and scale from the title block; scanned pages are read with OCR |
| 5 | Page text | `services/context/extract.py` | Text lines, dimensions, materials, ratings, tags, floor heights, clear heights, ceiling heights and section references are saved per page |
| 6 | Classify | `wall_workflow._catalog_job` | A printed title settles most pages (`local_page_kind.py`); the model reads the rest, four pages at a time |
| 7 | Read legends | `wall_pipeline_providers` | Wall tag rows on wall-information pages become catalog entries with their evidence |
| 8 | Mark tags | `tag_locator.py` | Each catalog tag, lettered or numbered, is located on every floor plan (text layer, then OCR, then the image), four plans at a time. A numbered tag is kept only where it is printed alone and Jev confirms it is a wall tag |
| 9 | Scale | `scale_verification.py` | The plan's printed scale is read and verified automatically. Scales larger than 1" = 1'-0" (details, misread text) are ignored; a sheet with two real plan scales is left for the estimator |
| 10 | Meaning search | `context/semantic.py` | Each page's text is cut into ~700-character chunks and embedded (Gemini Embedding 2, 768 numbers) for the chatbot. About 3 US cents for a 34-page set |

Stages 6 to 9 run once per PDF for the whole project, not per user. While they run, the project page shows the
progress; a teammate who did not upload sees a slim notice.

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
| One page cannot be rendered or read | The page is left out, the others are kept, and the PDF row names it (the file is `ready` with a note; it fails only if no page is readable) |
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
