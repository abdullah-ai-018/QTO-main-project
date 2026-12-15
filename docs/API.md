# API

Interactive documentation with request and response shapes is served by the backend at `/docs`
(http://localhost:8000/docs). This page lists every route, grouped as the backend groups them (one file in
`backend/app/routers/` per group).

There is no login: every route runs as the one seeded account, and a record outside that account's organization
answers 404. A user with role `viewer` cannot change anything (`require_editor`, 403). Errors are JSON
`{"detail": "..."}` with plain-language text.

Common status codes: 201 created, 202 accepted (a background task was queued), 204 no content, 402 the daily AI budget
(`AI_DAILY_BUDGET_USD`) is used up, 404 not found, 409 a conflict (a job is already running, or processing is not
finished, or a precondition is missing), 413 upload too large, 422 invalid body, 503 the queue (Redis) is unreachable.

## Health

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | Liveness check |
| GET | `/ready` | Application database, configured context database and Redis readiness; 503 when a dependency is unavailable, without connection details |

## Auth

| Method | Path | What it does |
|---|---|---|
| GET | `/auth/me` | The account the app runs as (there is no login, registration or logout) |

## Dashboard

| Method | Path | What it does |
|---|---|---|
| GET | `/dashboard` | Everything the home, projects, takeoffs and quantities screens show: totals, 30-day activity, per-project counts (PDFs, sheets, floor plans, scales verified, wall tags, walls traced, length, status) and an attention list (failed, due within 7 days, still processing, scale to verify, pages to review) |

## Projects

| Method | Path | What it does |
|---|---|---|
| GET | `/projects` | The projects of the account |
| POST | `/projects` | Create a project: name, client, address, bid due date |
| GET | `/projects/{project_id}` | One project |
| PATCH | `/projects/{project_id}` | Change name, client, address, status (`draft`, `in_progress`, `submitted`, `won`, `lost`), bid date, or `settings` (screws per sq ft, tape ft and mud buckets per 1000 sq ft, cement board width and length) |
| DELETE | `/projects/{project_id}` | Delete a project with its files and saved text |

## Files and processing

| Method | Path | What it does |
|---|---|---|
| POST | `/projects/{project_id}/files` | Upload a PDF (checked; 300 MB and 600 pages by default). The same content as an earlier copy restores that copy; a new copy of the same plan archives the older one when it is ready. Rendering starts in the background |
| GET | `/projects/{project_id}/files` | The project's PDFs (archived copies are not listed), each with status, `processing_done`, `processing_steps` and `ocr_pending` |
| GET | `/projects/{project_id}/processing` | The processing gate: `processing_done` and, per PDF, its steps (`render`, `page_text`, `title_block`, `classify`, `ocr`, `wall_tags`, each `done`, `running` or `failed` with a message) and the step it is waiting on |
| POST | `/files/{file_id}/document-context/retry` | Save the page text of a PDF again (202) |
| DELETE | `/files/{file_id}` | Delete a PDF with its sheets and saved text |

## OCR

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/ocr` | The page's OCR state (`read`, `read from cache`, `skipped: over the per-PDF limit`, `timed out`, `could not read`, or `pending`) with its reason, seconds and engine |
| POST | `/sheets/{sheet_id}/ocr/retry` | Read this page with OCR again as one background task with the longer limit. 202 at once; 409 when OCR is off or the page is already being read; 503 when the queue is unreachable |

## Sheets

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/sheets` | The project's sheets (archived copies are not listed) |
| GET | `/projects/{project_id}/search` | Text on the project's sheets matching `q`: sheet, number, title, text and box |
| GET | `/sheets/{sheet_id}` | One sheet: scale, scale source and verification, wall height, size. 409 until processing is finished |
| PATCH | `/sheets/{sheet_id}` | Set the scale (`pixels_per_foot` with `scale_source` `preset` or `calibrated`), the floor wall height, number or title. Changing the scale recomputes the traced quantities |
| GET | `/sheets/{sheet_id}/image` | The page image |
| GET | `/sheets/{sheet_id}/thumbnail` | The page thumbnail |
| GET | `/sheets/{old_id}/compare/{new_id}` | What changed from the old sheet to the new one, in old-sheet pixels, and which takeoff it touches |
| GET | `/sheets/{old_id}/compare/{new_id}/image` | The comparison picture |

## Page text (document context)

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/document-context` | Saved page text status of every PDF of the project |
| GET | `/projects/{project_id}/document-context/search` | Search the saved page text |
| GET | `/files/{file_id}/document-context` | Saved page text inventory of one PDF |
| GET | `/sheets/{sheet_id}/document-context` | Saved text and entities of one sheet |

## Wall analysis

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/wall-workflow` | Analysis state of every PDF of the project |
| POST | `/files/{file_id}/wall-workflow` | Start or resume the analysis of a PDF (classify pages, read legends, mark tags). Only the missing work is done |
| GET | `/sheets/{sheet_id}/wall-workflow` | Analysis state, stage, warnings and tag marks of one sheet |
| POST | `/sheets/{sheet_id}/wall-workflow` | Run the analysis for one floor plan (waits for a verified scale). 409 until processing is finished |
| POST | `/sheets/{sheet_id}/wall-workflow/rescan` | Look for the tags on a sheet again |
| POST | `/sheets/{sheet_id}/walls/{wall_id}/review` | Keep, remove, change the type of, or reverify a tag mark |

## AI runs

| Method | Path | What it does |
|---|---|---|
| GET | `/ai/runs/{run_id}` | One AI run: kind, status, stage, cost |
| GET | `/projects/{project_id}/ai/runs` | The project's AI runs. Runs stuck as `running` for 30 minutes or `queued` for 6 hours are marked failed on the way |

## Classifications (wall types and conditions)

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/classifications` | The project's wall types and conditions (tag, legend text, sides, layers, board size, waste, stud spacing, proof) |
| POST | `/projects/{project_id}/classifications` | Add a condition |
| PATCH | `/classifications/{cid}` | Change a wall type or condition (a hand decision on `is_drywall` is recorded as manual) |
| DELETE | `/classifications/{cid}` | Delete a wall type or condition |

## Takeoff items

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/items` | The items traced on a sheet |
| POST | `/sheets/{sheet_id}/items` | Add an area, count or linear item |
| PATCH | `/items/{item_id}` | Change the points or holes of an item |
| DELETE | `/items/{item_id}` | Delete an item (soft; can be restored) |
| POST | `/items/{item_id}/restore` | Undo a delete: same id, proof and history |
| POST | `/items/{item_id}/duplicate` | Copy and paste: same condition, shape and materials, as a new item. A double-traced wall is copied with its second face |
| GET | `/projects/{project_id}/material-options` | The boards, stud sizes and layer counts that this project's legends print (what the material panel offers; nothing else) |

## Wall tracing

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/wall-takeoff` | The legend wall types to pick from (with the colour already chosen for each), the colour palette, the floor wall height, and the sheet's quantities |
| POST | `/sheets/{sheet_id}/wall-runs` | Trace a wall as a legend wall type: colour, points, wall type, height or parts. Returns the run with `needs_material`, `needs_double`, `input_needed` and the formulas. 409 without a verified scale, a height, or finished processing |
| PATCH | `/projects/{project_id}/wall-tags/{tag}/color` | Change the colour remembered for a wall type; every wall already traced as that type takes it |
| PUT | `/items/{item_id}/wall-build` | What goes on each side of a traced wall (material and layers per side, framing, stud spacing). Scope `type` (every wall of this type) or `run` (only this wall); a face of a double trace is always `run` |
| PUT | `/items/{item_id}/wall-heights` | Split a wall into up to 12 parts, each with a share of the length (shares add to 1), a height from 3 to 60 ft, a label and a source |
| DELETE | `/items/{item_id}/wall-heights` | Back to one height |
| POST | `/items/{item_id}/double-trace` | Make a wall two traces, one per face, so each face has its own materials. A face the wall type leaves bare stays bare. Optional body `{"twin_id": ...}` brings back this wall's removed second trace (undo and redo) |
| DELETE | `/items/{item_id}/double-trace` | Back to one trace: the second face is removed. If neither face was changed the wall returns to exactly what it had before |

## Heights

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/heights` | Every height the drawings print for this floor (floor to floor, deck, ceiling, named heights) from the saved page text, plus saved section answers. No model call |
| GET | `/sheets/{sheet_id}/section-heights` | The saved section-height answers for the sheet's wall types |
| POST | `/sheets/{sheet_id}/section-heights` | Find the heights of a wall type's sections (printed first; one Gemini crop only when none is printed or `measure` is true). Editors only; booked as an AI run. Optional named `sections` (at most 2) |
| GET | `/sheets/{sheet_id}/named-section` | Find a named section (for example "SECTION 3") on the sheet's PDF |

## Markups

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/markups` | Pen, highlight, note and image markups of a sheet |
| POST | `/sheets/{sheet_id}/markups` | Add a markup |
| DELETE | `/markups/{markup_id}` | Delete a markup (soft) |
| POST | `/markups/{markup_id}/restore` | Undo a delete |

## Rooms

| Method | Path | What it does |
|---|---|---|
| POST | `/sheets/{sheet_id}/detect-rooms` | Detect rooms on a sheet (an AI run of kind `room_detect`) |
| POST | `/ai/runs/{run_id}/apply-rooms` | Keep the rooms a detection run found |

## Assistant

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/assistant/start` | Greeting, suggested questions and whether the chatbot is ready |
| POST | `/projects/{project_id}/assistant/chat` | Ask a question (`message`, optional open `sheet_id`, `history`). Returns `answer`, `status` (`answered`, `no_answer`, `out_of_scope`, `other_trade`, `unavailable`, `not_ready`), `citations`, `suggestions`, `height_options` and `measure_action`. See [CHATBOT.md](CHATBOT.md) |

## Reports and exports

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/summary` | Quantities and materials of the whole project |
| GET | `/projects/{project_id}/summary/by-sheet` | The same quantities split by floor plan (the viewer's folder tree and quantity list) |
| GET | `/projects/{project_id}/export.xlsx` | The QA Excel workbook (cover, summary, walls, by sheet, boards, items, QA check, project) with the logo |
| GET | `/projects/{project_id}/export.csv` | One row per condition with its quantity and materials |
| GET | `/projects/{project_id}/export.pdf` | The plan pages that have takeoff on them, every item drawn in its condition's colour, plus schedule pages |
| GET | `/projects/{project_id}/ai/cost` | What the project's AI runs cost, in USD, by task, by model and by UTC day |

## Training data

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/training/stats` | Counts of the labelled estimator decisions |
| GET | `/projects/{project_id}/training/export.zip` | The decisions as training data |

## Removed

There are no routes for users, teams, invitations, project people, login, logout or session cookies.
