# API

Interactive documentation with request and response shapes is served by the backend at `/docs` (http://localhost:8000/docs). Every route except login, register, password reset and `/health` needs the session cookie. This is the list of routes, grouped as the backend groups them.

## Health

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | Liveness check |

## AI runs

| Method | Path | What it does |
|---|---|---|
| GET | `/ai/runs/{run_id}` | One AI run: status, stage, cost |
| GET | `/projects/{project_id}/ai/runs` | The project's AI runs |

## Assistant

| Method | Path | What it does |
|---|---|---|
| POST | `/projects/{project_id}/assistant/chat` | Ask the chatbot a question (answer and cited sources) |
| GET | `/projects/{project_id}/assistant/start` | Greeting, suggested questions and whether the chatbot is ready |

## Auth

| Method | Path | What it does |
|---|---|---|
| POST | `/auth/forgot-password` | Emails a one-time link to choose a new password. The reply is the same whether or not the |
| POST | `/auth/login` | Log in (sets the session cookie) |
| POST | `/auth/logout` | Log out |
| GET | `/auth/me` | The logged-in user |
| POST | `/auth/register` | Create a company and its first user |
| POST | `/auth/reset-password` | Choose a new password with the emailed token |

## Classifications

| Method | Path | What it does |
|---|---|---|
| DELETE | `/classifications/{cid}` | Delete a wall type or condition |
| PATCH | `/classifications/{cid}` | Change a wall type or condition |
| GET | `/projects/{project_id}/classifications` | The project's wall types and conditions |
| POST | `/projects/{project_id}/classifications` | Add a condition |

## Document context

| Method | Path | What it does |
|---|---|---|
| GET | `/files/{file_id}/document-context` | Saved page text of one PDF |
| GET | `/projects/{project_id}/document-context` | Saved page text status of every PDF of the project |
| GET | `/projects/{project_id}/document-context/search` | Search the saved page text |
| GET | `/sheets/{sheet_id}/document-context` | Saved text and entities of one sheet |

## Files

| Method | Path | What it does |
|---|---|---|
| DELETE | `/files/{file_id}` | Delete a PDF with its sheets and saved text |
| POST | `/files/{file_id}/document-context/retry` | Save the page text of a PDF again |
| GET | `/projects/{project_id}/files` | The project's PDFs (replaced copies are not listed), each with `processing_done` and `processing_steps` |
| GET | `/projects/{project_id}/processing` | The processing gate: `processing_done` for the project and, per PDF, its steps (render, page_text, title_block, classify, ocr) and the step it is blocked on. The upload popup reads it |
| POST | `/projects/{project_id}/files` | Upload a PDF (checked; an older copy of the same plan is archived) |

## OCR

| Method | Path | What it does |
|---|---|---|
| GET | `/sheets/{sheet_id}/ocr` | The page's OCR state (read, read from cache, skipped, timed out, could not read, or `pending`) with its reason |
| POST | `/sheets/{sheet_id}/ocr/retry` | Read this page with OCR again, one task with the longer limit. 202 at once; 409 when OCR is off or the page is already being read |

## Projects

| Method | Path | What it does |
|---|---|---|
| GET | `/projects` | Projects the user can open |
| POST | `/projects` | Create a project, with up to three people |
| DELETE | `/projects/{project_id}` | Delete a project |
| GET | `/projects/{project_id}` | One project |
| PATCH | `/projects/{project_id}` | Change name, client, address, status, bid date |

## Reports

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/ai/cost` | What this project's AI runs cost, in USD, by task, by model and by UTC day. Runs that used |
| GET | `/projects/{project_id}/export.csv` | One row per condition with its quantity and materials, for estimating software. |
| GET | `/projects/{project_id}/export.pdf` | The plan pages that have takeoff on them, with every item drawn in its condition's color. |
| GET | `/projects/{project_id}/export.xlsx` | Excel sheet with all the takeoff data |
| GET | `/projects/{project_id}/summary` | Quantities and materials of the whole project |
| GET | `/projects/{project_id}/summary/by-sheet` | The same quantities split by floor plan (the viewer's folder tree and quantity list) |

## Rooms

| Method | Path | What it does |
|---|---|---|
| POST | `/ai/runs/{run_id}/apply-rooms` | Keep the rooms a detection run found |
| POST | `/sheets/{sheet_id}/detect-rooms` | Detect rooms on a sheet |

## Sheets

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/search` | Text on the project's sheets matching q: [{sheet_id, number, title, text, box}], box in sh |
| GET | `/projects/{project_id}/sheets` | The project's sheets (replaced copies are not listed) |
| GET | `/sheets/{old_id}/compare/{new_id}` | What changed from the old sheet to the new one, in old-sheet pixels, and which takeoff on |
| GET | `/sheets/{old_id}/compare/{new_id}/image` |  |
| GET | `/sheets/{sheet_id}` | One sheet: scale, wall height, size |
| PATCH | `/sheets/{sheet_id}` | Set scale, wall height, number or title |
| GET | `/sheets/{sheet_id}/image` | The page image |
| GET | `/sheets/{sheet_id}/thumbnail` | The page thumbnail |

## Takeoff

| Method | Path | What it does |
|---|---|---|
| DELETE | `/items/{item_id}` | Delete a traced item (soft; can be restored) |
| PATCH | `/items/{item_id}` | Change the points or holes of an item |
| POST | `/items/{item_id}/duplicate` | Copy and paste: the same condition, shape and materials, as a new item. A double-traced wa |
| POST | `/items/{item_id}/restore` | Undo a delete. The item comes back with the same id, proof and history. |
| GET | `/sheets/{sheet_id}/items` | The items traced on a sheet |
| POST | `/sheets/{sheet_id}/items` | Add an area, count or wall item |

## Team

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/members` | People who can open the project |
| POST | `/projects/{project_id}/members` | Add a person (email and password), up to three |
| DELETE | `/projects/{project_id}/members/{user_id}` | Remove a person |

## Training

| Method | Path | What it does |
|---|---|---|
| GET | `/projects/{project_id}/training/export.zip` | Estimator decisions as training data |
| GET | `/projects/{project_id}/training/stats` | Counts of the labelled decisions |

## Wall takeoff

| Method | Path | What it does |
|---|---|---|
| DELETE | `/items/{item_id}/double-trace` | Back to one trace: the second face is removed and the wall keeps both faces' materials. If neither face was changed, the wall returns to exactly what it had before. |
| POST | `/items/{item_id}/double-trace` | Make a wall two traces, one per face, so each face can have its own materials. A face the wall type leaves bare stays bare. Optional body `{"twin_id": ...}` brings back this wall's removed second trace (undo and redo). |
| PUT | `/items/{item_id}/wall-build` | What goes on each side of a traced wall. The estimator says which materials; the app count |
| PATCH | `/projects/{project_id}/wall-tags/{tag}/color` | Change the colour remembered for a wall type; every wall already traced as that type takes |
| POST | `/sheets/{sheet_id}/wall-runs` | Trace a wall as a legend wall type (colour and points) |
| GET | `/sheets/{sheet_id}/wall-takeoff` | The legend wall types to pick from (with the colour already chosen for each), the palette, |

## Walls

| Method | Path | What it does |
|---|---|---|
| POST | `/files/{file_id}/wall-workflow` | Start or resume the analysis of a PDF |
| GET | `/projects/{project_id}/wall-workflow` | Analysis state of every PDF of the project |
| GET | `/sheets/{sheet_id}/wall-workflow` | Analysis state and tag marks of one sheet |
| POST | `/sheets/{sheet_id}/wall-workflow` | Run the analysis for one sheet |
| POST | `/sheets/{sheet_id}/wall-workflow/rescan` | Look for the tags on a sheet again |
| POST | `/sheets/{sheet_id}/walls/{wall_id}/review` | Keep, remove or change the type of a tag mark |
