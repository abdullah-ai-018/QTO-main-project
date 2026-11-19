# Drywall Takeoff (Phase 1)

Upload plan PDFs, set the scale, draw walls / ceilings / counts, and get drywall material quantities and an Excel export.

## Run

Slow connection to PyPI? Set `PIP_INDEX_URL` in `.env` to a mirror before building (dev only; build
production images from pypi.org). The backend image is built once and shared by the worker.

```bash
cp .env.example .env        # then set JWT_SECRET to a long random string
docker compose up -d --build
docker compose exec backend python -m app.seed   # optional demo data
```

| Service  | URL                         |
|----------|-----------------------------|
| App      | http://localhost:3000       |
| API docs | http://localhost:8000/docs  |

Demo login (local only, created by the seed script): `demo@example.com` / `demo12345`

## Services

| Container | What it does |
|-----------|--------------|
| frontend  | Next.js 15 + React 19 + Konva viewer (hot reload) |
| backend   | FastAPI REST API (hot reload) |
| worker    | Celery worker: PDF → sheet images, thumbnails, sheet number/title, scale detection |
| db        | PostgreSQL 16 |
| redis     | Job queue |

Files (PDFs, sheet PNGs) live in the `storage` Docker volume.

## Folder structure

```
backend/app/        core/ (settings, db, auth), routers/ (HTTP), services/{documents,detection,ai,takeoff}/
backend/tests/      integration tests: docker compose exec backend sh tests/run_all.sh
backend/scripts/    tools that call paid AI or need client data
frontend/app/       pages;  frontend/components/{layout,project,viewer,ai}/;  frontend/lib/
docs/               ARCHITECTURE.md: full map, rules, data flow
data/               client plan sets (git-ignored)
```

Where a new file goes: `docs/ARCHITECTURE.md` and the `project-structure` skill in `.claude/skills/`.

## How measurement works

- Every point is stored in sheet-image pixels.
- Each sheet has `pixels_per_foot`. It comes from detected scale text, a scale preset (`dpi × paper inches per foot`), or Calibrate (draw a known length).
- Changing a sheet's scale recalculates every item on that sheet.

## Material rules (editable per project / condition)

| Item | Formula |
|------|---------|
| Wall board SF | length × height × sides × layers |
| Ceiling board SF | area × layers |
| Board sheets | board SF × (1 + waste%) ÷ (board W × L) |
| Studs | per wall run: ceil(length in ÷ spacing) + 1 |
| Track | length × 2 |
| Screws / tape / mud | per SF settings on the Summary tab |

## Viewer shortcuts

`V` select · `H` pan · `L` wall · `A` area · `C` count · `K` calibrate · `F` fit · scroll zoom · Space+drag pan · Enter / double-click finish · Shift straight line · Backspace undo point · Delete remove selected · Esc cancel

## Phase 2: AI reading (Claude)

Set `ANTHROPIC_API_KEY` in `.env`, then `docker compose up -d --force-recreate backend worker`.

| Feature | Where | What Claude returns |
|---|---|---|
| Read title blocks | Project → Sheets → "Read title blocks" | Sheet number, title, discipline, sheet type, main scale |
| Wall type legend | Viewer → AI Read (`R`) → box the legend → "Wall type legend" | One wall type per tag: layers per face, stud size/spacing, rating |
| Door schedule | Viewer → AI Read → box the schedule → "Door schedule" | Door rows, grouped into one opening per size with schedule quantity |

- Nothing changes until you accept or create. Every AI answer is shown for review first.
- Accepting a title block never overwrites a scale you calibrated or picked by hand.
- Openings: a count condition with a width × height and "Deduct from" a wall type takes `qty × W × H × sides × layers` off that wall's board. Qty is what you counted on the plans, or the door schedule quantity if you counted none.
- Only the picked region (image crop + PDF text inside it) is sent for legends and schedules. For title blocks, the whole sheet image and its text are sent.
- Model: `CLAUDE_MODEL` (default `claude-opus-5-5`), depth: `CLAUDE_EFFORT` (default `medium`). Requests use structured JSON output and server-side refusal fallback (`fallbacks: "default"`).
- Each call is stored in `ai_runs` with token counts.
- `AI_MOCK=true` (dev only) returns canned answers that match the demo project, with no API calls.

Code: `services/ai/llm.py` (API call), `services/ai/ai_tasks.py` (prompts, schemas, proposals), `routers/ai.py`, `components/ai/Ai.tsx`.

## Phase 3: automatic wall detection (no AI key needed)

Viewer → **Detect walls** (`D`) for the whole sheet, or AI Read (`R`) → box an area → **Detect walls here**.

How it works (`services/detection/wall_detect.py`):

1. Read every straight line and filled rectangle from the PDF (vector data, not pixels).
2. Group lines by angle, pair lines that are parallel and 2.5"–14" apart (real inches, so the sheet needs a scale). Longest shared run wins, so tag boxes or door frames near a wall face don't steal it.
3. Thin filled rectangles count as walls too.
4. Merge pieces split at T joints, drop "ladders" (4+ short equal parallel runs: stairs, hatching).
5. Snap wall ends to the centerline of the wall they meet, so lengths are centerline to centerline.
6. Find wall tags in the drawing text (e.g. `A1`) and match them to wall types that have that tag.

Review in the sidebar: tagged groups get their wall type, untagged walls get one you pick, click a dashed wall to skip it. "Add walls" turns them into normal takeoff items.

Limits:
- Scanned (image-only) PDFs: see "Scanned sheets" below.
- Detected walls stop at door openings, so doors are already left out. Don't also set "Deduct from" on door openings for those walls, or doors get deducted twice. "Deduct from" is for walls you measured straight through the doors.
- Curved walls and walls drawn with only one line are not found.
- Demo plan accuracy: 912.3 of 912.3 LF. Real drawings will be lower; always review.
- Tested on a real 34-page NYC permit set (vector, every page rotated 90°): 2nd floor plan in 0.5 s, most partitions and exterior walls found. Still picked up by mistake: stairs, elevator car, bathroom fixtures, and title-block rules when the whole sheet is used. Box the building with AI Read → "Detect walls here" to skip the title block and notes.
- Filters added from that test: small filled shapes (text glyphs) are ignored, dashed lines drawn as short pieces are dropped, slanted hatching is treated like stairs, and short pieces that touch no other wall are dropped.

## Hybrid pipeline: geometry finds, AI checks, estimator approves

No model training needed. Each part does what it is reliable at:

| Step | Who | What |
|---|---|---|
| Where is the wall | Geometry | Vector PDF: `services/detection/wall_detect.py`. Scanned PDF: `services/detection/raster_walls.py` (OpenCV, no ML) |
| What is the wall | Claude, and Gemini if a key is set | Wall or not, drywall or not, wall type, confidence, reason |
| Decision | Fixed rules | All models agree and sure: pre-selected. Any disagreement, low confidence, or AI type vs printed tag: "Needs your review" |
| Quantities | Rules | LF, SF, boards, studs (unchanged) |
| Proof | Database | Saved on every takeoff item, shown when you click it |

### Scanned sheets

Detect walls (`D`) picks the method itself: vector lines if the page has any, else the sheet image.
Image method: close each wall's two faces into one band, keep long bands of wall thickness, keep only
bands whose both faces are continuous ink (drops text rows and dimensions), then the same cleanup as vectors.

- Demo plan turned into a noisy, blurred JPEG scan: 886.9 LF found vs 884.0 LF of straight walls.
- Tilted scans are straightened first. Walls must run along the page axes after that, so diagonal and curved walls are not found. Wall tags come from OCR.
- Thick border lines can look like thin solid walls: box the building, or let the AI check skip them.

### AI wall check

Review sidebar → **Check with Claude + Gemini**. Each detected wall is drawn as a numbered coloured line;
big areas are split into tiles (max 60 walls each) so numbers stay readable. Both models answer for each
number. Walls they agree are not walls (or not drywall) are skipped; walls they agree on get their type;
the rest are listed under **Needs your review** with each model's reason, and glow orange on the drawing.

- Models never measure. Lengths and thicknesses always come from geometry.
- `GEMINI_API_KEY` is optional. With Claude only, a wall is pre-selected only on "high" confidence.
- Max `WALL_CHECK_MAX_WALLS` (400) walls per check: box a smaller area for bigger sheets.
- Cost: one image call per tile per model.
- `AI_MOCK=true` gives fake answers from both "models" (with a few disagreements) to try the flow.

### Which model does what (all set in `.env`)

| Job | Setting | Default |
|---|---|---|
| Title blocks | `TITLE_BLOCK_MODEL` | `claude-haiku-5-5` |
| Wall type legends, door schedules | `EXTRACT_MODEL` | `claude-sonnet-5-5` |
| Wall check, first round | `WALL_CHECK_TIER1` | `jev,deepseek` (any of jev, deepseek, gemini, claude) |
| Wall check, second look | `WALL_CHECK_TIER2` | `claude-sonnet-5-5` (empty = off) |

Drywall types and tag traces (the estimator's flow, legend first):

1. **Legend → drywall types (Jev).** Wall types page → "Decide drywall types". Jev reads each type's legend
   line and answers "has gypsum board on at least one face?" with a probability. Over 85% = drywall, under
   15% = not drywall, in between = you decide (a thin legend line must not drop real walls). It also runs
   right after you accept a wall type legend. A choice you make by hand is never overwritten. Proof: the
   legend line, the probability and the model, saved on the wall type.
2. **Tags on the sheet.** Detection reads the tags from the PDF text and attaches each to its nearest wall
   (exact position, no model). Only legend tags count, and the symbol around each one is checked
   (`tag_symbols.py`): text in a small circle (grid bubble, door or section marker) and a number above a
   sheet reference ("1" over "A-607.00", a detail callout) are dropped. When the sheet has lettered tags
   ("6C", "A2"), their symbol (diamond, rectangle, hexagon) becomes the sheet's wall-tag symbol and a
   digits-only tag outside it is dropped (keynote boxes, schedule cells). The run's stats show
   `tag_candidates`, `tag_dropped`, `tag_dropped_why` and `tag_symbol`. Scanned sheets (OCR) skip this.
   **Scope from tags:** when a sheet has at least 10 tagged walls, the tagged walls teach the sheet's drywall thicknesses. An untagged wall more than 1 in away from all of
   them, or an untagged run over 30 ft, is moved to the reviewable "rejected" list (`tag_scope_removed`).
   Measured with the markup eval on three plan sets: precision 31-41% to 53-59%, recall 94-97%. Sheets
   with only a few tags keep every wall.
3. **Trace (Gemini) and check (Claude).** During the AI wall check, for every tag of a drywall type, Gemini
   sees the nearby segments numbered and lists the segments that form that tag's wall, end to end (stops at
   doors, other tags, a type change). Claude sees the same image and agrees, corrects it, or is unsure.
   Agreed or corrected = wall with the tag's type; unsure, two tags claiming one segment, or a segment the
   first round called "not a wall" = review. Tags of non-drywall types = not drywall. Lengths always come
   from the vector segments, never from a model. Needs `GEMINI_API_KEY` and `ANTHROPIC_API_KEY`.

Second look: Claude sees only the walls the first round left unsure, plus any rejection that rests on a
single cheap model (dropping a real wall loses quantity). It decides on all votes together.

Providers: DeepSeek (`DEEPSEEK_API_KEY`, OpenAI-style API, `deepseek-flash`), Gemini (`GEMINI_API_KEY`,
Interactions API, `gemini-4-hydrogen`; new keys cannot use generateContent), Jev (`TYPESAFE_API_KEY`,
TypeSafe decision API: each wall becomes yes/no and choice questions with probabilities).

Live run on the demo plan (29 real walls, 3 tagged):

| Setup | Accepted automatically | Left for review | Rejected | Types right | Cost per sheet |
|---|---|---|---|---|---|
| DeepSeek, then Claude Sonnet second look | 25 | 3 (exterior walls: drywall or masonry?) | 1 (a lone diagonal outside the building) | 3/3 | ~$0.025 |
| Claude Opus alone | 12 | 17 | 0 | 3/3 | ~$0.069 |

Token use per provider is saved on each check (`ai_runs.result.usage`).

### Proof

Click any takeoff item (Select tool): the sidebar shows how it was found (vector, scan, by hand),
detected thickness and length, the tag printed next to it (**Show on sheet** circles it), the wall type and
where it came from, each AI model's answer and reason, whether the estimator overrode the AI, who
approved it and when, and every later edit (reshaped, type changed).

Code: `services/detection/raster_walls.py`, `services/ai/wall_ai.py`, `routers/walls.py`, `components/viewer/WallReview.tsx`, `components/viewer/ProofPanel.tsx`.

## OCR on scanned sheets (PaddleOCR)

Scanned PDFs have no text layer. When a scanned page is uploaded, the worker reads it with
PaddleOCR (PP-OCRv5 mobile models, Apache-2.0) and caches the words next to the sheet image (`<sheet>_ocr.json`).

| Used for | How |
|---|---|
| Sheet number, title, scale | Text in the bottom-right title block corner, same rules as vector sheets |
| Wall tags on scanned walls | Tag text (A1...) within 6 ft of a wall, matched to wall types by tag |
| Room names on scanned rooms | Words inside each room, wall tags and dimensions left out |

- The sheet is read in 2000 px tiles with overlap (text read twice in an overlap is kept once), so small plan text is not shrunk away.
- CPU only. MKL-DNN is off (it crashes PaddlePaddle on ARM/Apple silicon Docker). Roughly 30 to 60 s per scanned sheet, in the background.
- Models download once into the `ocr_models` volume. `OCR_ENABLED=false` turns it off.

## Geometry maths

| Where | Method |
|---|---|
| Tilted scans (`services/detection/raster_walls.py`) | Skew from a probabilistic Hough transform (length-weighted median of line angles near the axes), refined to ~0.02° with projection profiles (angle that maximises the variance of row and column ink sums). The image is rotated straight, walls are found, and every point is mapped back with the inverse affine transform. Tested: 1.5° and −2° tilts measured within 0.08° |
| Area quantities (`services/takeoff/geometry.py`) | Shapely/GEOS: self-crossing outlines are refused with a clear message; overlapping cutouts are unioned, so an overlap is taken off once; a cutout poking outside only removes the part inside |
| Room outlines (`services/detection/rooms.py`) | Edges within 3° of level or plumb are snapped exactly; each corner is rebuilt as the intersection of its two edge lines (Cramer's rule). Diagonal edges keep their direction |
| Door swings (`services/detection/doors.py`) | Least-squares circle fit (algebraic, Kåsa) of the sampled Bézier arc: centre = hinge, radius = leaf width |
| Wall tags (`services/detection/wall_detect.py`) | Point-to-segment distance (projection clamped to the segment) |

## Rooms (ceilings) and doors, found automatically

Toolbar → **Rooms** / **Doors**, or AI Read (`R`) → box one floor plan → **Find rooms here** / **Count doors here**.
Both open a review in the sidebar: click a room or door dot on the drawing to skip it, then add.

| | How (`services/detection/rooms.py`, `services/detection/doors.py`) | Demo plan |
|---|---|---|
| Rooms | Detect walls, close door openings (gaps up to 6'-6" between walls on one line), every closed space that does not touch the outside is a room. Outline = inside face of the walls. Name = drawing text inside it | 13 of 13 rooms, each within 1% of the hand-worked area |
| Doors | Every curve in the PDF is fitted to a circle. A door = 60-120 degree arc with a leaf-sized radius (1'-6" to 4'-6"); the centre is the hinge, the radius is the width. Two leaves meeting in the middle = one double door | 12 of 12 doors, all 3'-0" |

- Rooms also work on scanned sheets (from the image walls), without names.
- Doors need vector PDFs (scans have no curves). Pick a door condition per width, or create one with one click; a door condition with width × height and "Deduct from" takes its openings off a wall type.
- Real NYC sheet (A-103): 26 doors found (20 at 3'-0"). Rooms: building covered, but several apartments merge into one region where walls are missing (angled walls, open kitchens); split those by hand. Review always.

## Editing, cutouts, undo

| Action | How |
|---|---|
| Move a corner | Select tool → click the item → drag a corner |
| Add a corner | Drag the small dot in the middle of a side |
| Remove a corner | Alt+click it |
| Cutout (shaft, column, open-to-above) | Select an area → `X` → draw the part to remove. Area = outline minus cutouts. Proof panel → "Remove cutouts" |
| Undo / Redo | `Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z` (or `Ctrl+Y`), or the ↶ ↷ buttons. Covers drawing, deleting, editing, cutouts and every "Add" from a review |

Deletes are soft (`takeoff_items.deleted_at`), so Undo brings back the same item with its proof. Every edit, delete and restore is written to the item's proof history.

## Phase 4, step 1: training data from reviews

Every wall review now saves training labels (table `wall_labels`):

| Review action | Saved as |
|---|---|
| Wall kept ("Add walls") | `wall`, linked to the takeoff item it became |
| Wall clicked to skip | `not_wall` (stairs, fixtures, title block: hard negatives) |
| Wall drawn by hand | Counted on sheets marked complete: walls the detector missed |

- Viewer sidebar: tick **"All walls on this sheet are taken off"** when the takeoff on that sheet is complete. Only those sheets give full masks.
- Project → Summary & export → **Wall training data**: counts and a `.zip` download.
- Zip has one folder per sheet: `image.png`, `mask.png` (255 = wall, drawn at wall thickness), `labels.json` (scale, walls, not_walls).
- Re-applying the same detection replaces its labels. "Discard" saves nothing.

Code: `routers/training.py`, `routers/walls.py` (`apply_walls`), `components/project/TrainingData.tsx`.

## Not done yet

- Alembic migrations (columns are added by `app/core/migrate.py` on startup for now)
- S3 storage, tiled images for very large sheets
- Real-key test of the AI wall check (only the mock and the request code are tested)
- Rooms split better where walls are missing (use the AI check on rooms, or door/opening detection to close gaps)
- Doors on scanned sheets
- Own ML model: optional now, only if API cost or accuracy needs it (training data is already being saved)
