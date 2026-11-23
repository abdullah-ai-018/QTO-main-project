# Architecture

QTO keeps the original PDF and renders each page with PyMuPDF. A separate wall workflow classifies pages, extracts the wall information printed in the PDF, annotates verified floor plans, and stores estimator decisions. The Next.js viewer renders overlays in the page-image coordinate system using Konva.

## Components

| Component | Responsibility |
|---|---|
| `backend/app/routers/files.py` and `services/documents/` | Uploads, page images and thumbnails, PDF text and cached OCR |
| `backend/app/routers/walls.py` and `services/ai/wall_workflow.py` | Catalog and floor plan processing, scale gate, progress, audit trail and review |
| `backend/app/services/ai/wall_pipeline_providers.py` | Validated Jev, Gemini and Claude inputs and outputs, and the wall-tag catalog extraction |
| `backend/app/services/ai/tag_locator.py` | Finds each catalog tag callout on a floor plan from the PDF text layer, then cached OCR, then Jev image boxes |
| `backend/app/services/detection/tag_walls.py` and `services/ai/wall_choice.py` | Traces the two faces of the wall each tag's leader line touches from the PDF vector geometry (no AI cost); a one-image crop call (Gemini Flash-Lite, or a small Claude model when Gemini is unavailable) picks between close candidate walls |
| `backend/app/services/detection/floor_walls.py`, `services/ai/wall_judge.py` and `scripts/trace_floor_plan.py` | Gemini-guided wall tracing for vector floor plans: a rough floor plan box, wall candidates grouped by drawing style, one close-up judgement per group (real wall or fixture, stair, railing), then the accepted walls' outline and boundary. Geometry measures; the model only judges. A budget cap stops the run before an estimated spend limit |
| `backend/app/services/context/` and `routers/document_context.py` | Separate context database: page text, entities and drawing references saved per PDF page |
| `backend/app/services/ai/qto_assistant.py`, `assistant_retrieval.py`, `assistant_guard.py` and `routers/assistant.py` | QTO Assistant: answers only from the saved PDF context, the Jev wall catalog, the wall marks and the walls the estimator traced (`assistant_traced.py`), through DeepSeek, with code-verified citations |
| `frontend/components/assistant/QtoAssistant.tsx` | Corner popup that opens on click, suggests questions and links citations to their sheets |
| `backend/app/routers/ai.py`, `services/ai/ai_tasks.py` and `worker.py` | Project-scoped jobs, cost tracking, dispatch and failure handling |
| `frontend/components/project/WallDocuments.tsx` | PDF and classification progress, original wall definitions, and links to the evidence pages |
| `frontend/components/viewer/` | Review controls and independent detection and annotation layers |

## Processing order

1. PDF upload creates a document and renders each page as a sheet.
2. Each page is first classified from its printed text (`services/ai/local_page_kind.py`): a drawing title such as `SECOND FLOOR CONSTRUCTION PLAN` makes a floor plan, and wall or partition type headings make a wall information page. Jev classifies only the pages the text cannot settle. Every wall tag row printed on a wall information page joins the catalog, with its source page and verbatim evidence. No probability drops a tag; rows with no printed specification are only flagged for review. Sheet numbers, insulation labels, window schedule rows, door and window tag families (unless a wall material is printed) and dimension notes are not wall tags.
2a. Legends drawn as a small tag cell (`1`, `2a`, `10`) with the description beside and below it are read by position (`_cell_legend_candidates`): the lines up to the next tag on the row and halfway to the neighbouring tag in the column. A bare number is a wall type only when the line beside it describes a wall (rated, partition, shaft, chase, furred, masonry, CMU), so numbered notes are not read as wall types. Each type gets a `category` (drywall partition, concrete wall, masonry wall, steel-stud framed wall, mixed, rated partition) judged only from the printed materials. "2 HOUR RATED PARTITION" counts as a specification even when no board or stud is named.
3. While the PDF is processed, the same catalog job marks every catalog tag on every floor plan (`_mark_all_floor_plans`), so the green marks are ready when the plan is opened. One failed plan gets a warning and does not stop the others. Bare-number tags stay in the catalog and the chatbot, but are not searched for on plans, where a number is also a room number or grid bubble. A floor plan run locates every catalog tag callout on the page: the PDF text layer first, cached OCR next, and Jev image boxes for tags that are not text. Each located callout becomes a wall instance whose box is the printed tag. Jev checks each callout and only flags uncertain ones for review.
4. A positive, estimator-verified scale is required on the individual page. Jev observations are saved when the workflow pauses at scale verification.
5. The viewer displays the persistent green Jev layer: a light-green box around each tag callout with a tag marker. Wall boundaries come from the PDF's vector geometry at no AI cost (`services/detection/tag_walls.py` follows each tag's leader to the two faces of the wall it touches). A cheap crop call (Gemini Flash-Lite, falling back to a small Claude model when Gemini is unavailable; `services/ai/wall_choice.py`) only resolves tags that sit between several close walls. Scanned pages and tags with no reachable wall fall back to Gemini drawing the boundaries. The viewer draws every boundary returned with evidence.
6. Claude compares the floor plan, wall-type source evidence, and annotations. Its report can flag a wall for review.
7. The estimator keeps, removes, changes the type, or requests reverification for each wall. Approved wall results inherit the stored coordinates and type color. The original Jev observations remain available.

The sheet viewer's side panel has one option, **Height** (`frontend/components/viewer/HeightPanel.tsx`): it shows the page scale and asks the estimator to verify it, asks the QTO Assistant for the floor's wall height and offers each height it printed as a button (the estimator can also type one), saves the height on the sheet (`sheets.wall_height_ft`), and only then shows the green tag marks and the list of wall tags found on that floor plan.

## Tracing walls and counting

After the height is saved, the estimator traces a wall with the Wall tool (click corner to corner, double-click or Enter). A picker then asks for a colour (12 swatches) and which legend wall type it is (`frontend/components/viewer/TagPicker.tsx`). The server (`routers/wall_takeoff.py`, `services/takeoff/wall_runs.py`) creates the takeoff condition for that tag the first time, with layers, sides, framing and drywall scope read from the legend text, and remembers the colour for every later wall of that type. Length comes from the line and the verified scale, area from the floor's saved wall height (`sheets.wall_height_ft`, falling back to the condition's height only when a floor has none), and board, studs, track, screws, tape and mud from `services/takeoff/materials.py`. Concrete and masonry wall types are measured but take no board. The side panel shows the running totals per wall type for the floor and for the whole project, and every run can be removed.

The side panel lists the floor as a folder (the sheet's title), with one entry per wall type (its colour, length, area and materials) and inside it every traced wall; a double-traced wall lists its inner face (side A) and outer face (side B) with their own materials. Right-clicking a wall offers Show materials (the counted materials of that wall, read only), Change materials and Double trace. Selecting a traced wall (Select tool) opens a materials popup on the wall itself (`WallBuildPopup.tsx`), and the wall shows its two faces, A and B, drawn beside it. For each face the estimator sets the material and the number of layers (none means no board on that side), and whether the wall is framed and at what stud spacing. The choice applies to every wall of that type or to this wall only (`PUT /items/{id}/wall-build`). A wall type with no construction in the legend, and a wall type the estimator adds because the legend does not have it, open the same popup right after the wall is saved (they can leave it for later). The app counts the board per side from the wall's length and the floor's height, so the estimator never types a quantity. Doors and windows are not deducted: their double studs and headers are not drywall board.

Right-clicking a traced wall (Select tool) offers "Double trace wall (two sides)" (`POST /items/{id}/double-trace`): the wall becomes two traces, face A and face B (a copy drawn a little way off), and each trace is given its own material and layers by clicking it. The first trace carries the wall's length, area and framing; the second carries only its own face's board, so the wall is never counted twice. "Back to one trace" (`DELETE /items/{id}/double-trace`) merges them again.

## The sheet viewer: tools, menus, live work

The viewer has a left tool rail grouped like a drawing program (Select, Shapes, Draw, Modify, Measure, View; hover a tool for its name and shortcut) and a menu bar (File, Edit, Object, Select, View, Window, Help) with the exports (Excel, PDF, CSV), "Upload PDF" (the project page, where a PDF that went wrong can be replaced) and the shortcut list. The scale and Calibrate sit in the bottom bar. Tools: rectangle and polygon areas, **Fill floor** (`lib/floorfill.ts`: from a click, the room is found from the drawing's own lines plus the traced walls and saved as a light-coloured "Floor" area; a room with an open doorway says it is not closed), Wall, Count, Cutout, Ruler (shows a distance, saves nothing), Set scale, Hand, Zoom. Selected walls and areas can be copied and pasted (Ctrl+C, Ctrl+V, Ctrl+D, `POST /items/{id}/duplicate`, which keeps the wall type and materials), made bigger or smaller (`[` and `]`, or Resize to…) and edited by their corners. The sheet is re-read every five seconds, so what teammates trace on a floor shows up for everyone without reloading. The assistant's launcher opens and closes it.

## Accounts and project teams

"Forgot password?" on the login page asks `POST /auth/forgot-password`, which always gives the same reply (so it cannot reveal who has an account), stores only a hash of a one-time token (`password_resets`, valid `PASSWORD_RESET_MINUTES`, one link a minute) and emails a link to `/reset-password?token=...` through `services/mailer.py` (SMTP settings in `.env`). `POST /auth/reset-password` sets the new password once. When the creator of a project adds people (up to 3, an email and a password each, at creation or later through `routers/team.py`), each becomes a `member` user in the same company with a `project_members` row. A member logs in with the credentials they were given, sees only that project (`get_project` and the project list check the membership), lands in it straight after login, and cannot create or delete projects or change the team.

## Preparing an uploaded PDF

Pages are rendered eight at a time by several processes at once (`pdf_processing._prerender`, `render_worker.py`), and then saved one by one so progress still moves page by page; if a render process fails the page is rendered the ordinary way. While a PDF is rendering, its text is saved and Jev reads it, the project page shows a centred popup (`ProcessingOverlay.tsx`) with a turning circle and the current step (rendering pages, saving each page's text, Jev reading the pages, Jev reading the wall legends and marking tags). When all of it has been quiet for a few seconds it shows one "Your project is ready" message. The saved-context table is no longer shown on the project page; the chatbot still reads that context.

## Persistence and compatibility

PostgreSQL stores documents, sheets, AI runs, page classification and wall definitions, stable wall instances, project wall colors, provider evidence, and user decisions. Redis and Celery handle background page rendering and AI work. Each sheet keeps its own verified scale. The project page restores catalog status after reload, and the viewer restores both layers and the review history.

Manual takeoff, existing counts and openings, materials, revisions and exports continue to use the original records. The independent geometry-based room API and offline fixtures retain their original purpose.

## QTO Assistant

A question is first analysed (typos repaired, tags resolved against the project catalog, other trades and off-topic questions answered with a fixed message). Evidence is then read live from the context database, the wall catalog and the wall marks, with the open sheet ranked first. DeepSeek answers only from that evidence and must cite it; the server rejects any answer whose quotes are not in the evidence or whose numbers and tags are not printed there, and replies with a fixed "no answer" message instead.

## Uploading a PDF

The upload is checked before it is accepted (`pdf_processing.check_pdf`): a password-protected, damaged, empty or over-long file (`MAX_PDF_PAGES`, default 600) is refused with a plain message. While a file is prepared, each page is saved on its own; a page that cannot be read is left out and named in the file's note, the other pages are kept. The page thumbnail is made from the page image, not by rendering the page twice.

## Uploading the same plan again

A PDF with the same content or the same file name replaces the earlier copy: `PlanFile.archived_at` and `Sheet.archived_at` are set, every list, takeoff total, export and the assistant skip archived rows, and nothing is deleted. Two-sided walls: `materials.legend_sides` reads the board printed for each side; a side with no material asks the estimator, and a wall whose sides differ carries a red "Double sided" mark until it is double traced.
