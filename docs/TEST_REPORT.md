# Test report: wall sides, tag marking, takeoff math, chatbot

Date: 2026-11-25. Branch: `abdullah` (changes not yet committed). Plan set used: Queens Blvd, 34 pages, 25 MB.

## Result in one look

| Check | Result |
|---|---|
| Backend tests (offline, 415) | All pass |
| Frontend type check (`tsc`) | Passes |
| Lint of every changed file (pyflakes rules) | Passes |
| Real PDF, upload to ready | 494 s (8.2 min), no failed page |
| Wall types read from the legends | 21 |
| Tag marks placed on the floor plans | 421 on the A-plans (+3 on zoning sheets), 20 of 21 wall types found |
| Traced walls: length, area, board, studs, track, sheets | Every number matches the hand calculation |
| One trace vs double trace of the same wall | Same board, length, area and studs |
| Chatbot (8 questions) | 7 answered with the right numbers and a sheet citation; 1 refused before the fix below, answered after it |
| Exports | Excel 7.9 KB and annotated PDF 25 MB, both download |
| AI cost of the run | Analysis $0.043; chat about $0.01 per question, now in the cost report |

## What was fixed

| # | Problem | Fix | Proof |
|---|---|---|---|
| 1 | A one-sided wall written as "interior side", "exterior side only" or "single side" was counted on two faces (double board) and flagged "double sided" | The legend is read board by board, with the side named in the same sentence (`materials.legend_faces`). One face, both faces with the same board, or different boards. The board count is exactly the faces the sides carry. The red signal shows only when both faces have board and the boards differ | `test_wall_runs.py` (5 new tests), real legend run below |
| 2 | "Replace PDF" deleted the old PDF as soon as the new upload was accepted. If the new one failed, nothing was left | The old PDF stays in use until the new one is ready, then it is archived (kept, not deleted). A failed replacement hides nothing. The PDF row says which PDF it replaces | `test_replace_upload.py` |
| 3 | Chatbot spend was only written to the log, so the daily budget and the cost report missed it | Each question's model calls are booked as one `ai_runs` row (kind `assistant`), with the price of the chat model. The chatbot stops with a clear message when the daily budget is used up | `test_qto_assistant.py`, cost report below |
| 4 | Chatbot numbers were checked as text pieces, so "2 ft" passed when the evidence said "12 ft" | A number must be printed as the same whole value, and a value with a unit must be printed with the same kind of unit (length, area, inches). "20" still matches "20.0" | `test_assistant_guard.py` |
| 5 | Numbered wall tags (1, 4, 10…) were never marked on the plans | They are searched too. A number is kept only where it is printed alone ("3", "(3)", "TYPE 3") and Jev confirms it is a wall tag, so room numbers, grid bubbles and dimensions are not marked | `test_tag_locator.py`, marks below |
| 6 | Any non-model error on one page (for example an unreadable image) could stop the whole analysis | The error becomes that page's warning, and the other pages go on | `test_wall_workflow.py` |

Found while running the real PDF, and fixed:

| Problem on the real legends | Fix |
|---|---|
| Wall 8: "… EXTERIOR SIDE" belonged to the sheathing sentence, but it made the wall "double sided" | A side counts only inside the board's own sentence (O.C., MAX., GYP. BD. do not end a sentence) |
| Wall 6B: "FURRING ON KITCHENETTE SIDE w/ ONE LAYER OF 5/8" GWB" names the side before the board | The side is looked for before the board too |
| "… FOR DRY WALL OR ONE LAYER OF 1/2" CEMENT BOARD FOR WET WALL" and "ON TOP OF THE BASE LAYER OF 5/8" GWB" added extra layers | An alternative after "OR" and a pointer back at the base layer are not counted |
| Walls 7, 13, 19 (concrete / CMU): a "5/8" TYPE X GWB" hatch label beside the row made them take board on both faces | A concrete or CMU wall whose legend places no board on a face takes no board (the estimator can still add it) |
| "How many walls are traced and how long?" was refused: the totals were not printed in the evidence | The traced-walls evidence now prints the number of walls, total length and wall area |
| Chat cost was "unpriced": the chat model (Gemini 3.6 Flash) was not in the price list | Price added from Google's price page ($0.75 / $3.75 per million tokens until 2026-12-31, then $1.50 / $7.50) |

## The real PDF, step by step

### 1. Upload and analysis

| Stage | Time |
|---|---|
| Render and save the text of 34 pages | 252 s |
| Classify pages, read legends | about 100 s |
| Mark tags on 15 floor plans (numbered tags included) | about 140 s |
| **Upload to ready** | **494 s** |

Pages: 15 floor plans, 2 wall-schedule pages, 7 detail pages, 10 other. One warning: page 2 was taken as a wall page,
but has no wall tag rows (nothing lost).

### 2. Wall types and their sides (read from the legend)

| Tag | What the legend says | Counted as |
|---|---|---|
| 1 | 1 layer 5/8" Type X GWB each side (cement board in bathrooms is the alternative) | Two-sided, same board |
| 2A, 4 | 2 layers 5/8" Type X GWB each side | Two-sided, same board |
| 3A | Plumbing chase: dry side 2 layers 5/8" X; wet side 5/8" X + 1/2" cement board | **Double sided, different boards** (red signal) |
| 5A | Shaft wall: 2 layers 5/8" X on the other side | One-sided |
| 6B | Concrete, furred with 1 layer 5/8" X on the kitchenette side | One-sided |
| 8, 9, 15 | Steel-framed exterior: 2 layers 5/8" X on the interior side, sheathing outside | One-sided |
| 11, 14 | Concrete with studs and 1 layer 5/8" X on the interior side | One-sided |
| 6A, 7, 10, 12, 13, 16, 18, 19 | Concrete or CMU | Length and area only, no board |
| 3B | Chase "w/ one layer of 1/2" cement board on top", no side named | Both faces (please check) |
| 17 | Shaft wall with 1" shaftliner only | No 5/8" board read: the estimator is asked for the material |

### 3. Tag marks on the floor plans

| Sheet | Marks | To review | Wall types marked |
|---|---|---|---|
| A-101 | 31 | 23 | 1, 13, 14, 2A, 4, 6A, 6B, 7 |
| A-102 | 46 | 29 | 13 types |
| A-103 | 70 | 58 | 17 types |
| A-104 | 39 | 31 | 14 types |
| A-105 | 41 | 28 | 12 types |
| A-106 | 39 | 28 | 12 types |
| A-107 | 42 | 29 | 11 types |
| A-108 | 43 | 37 | 14 types |
| A-109 | 46 | 35 | 13 types |
| A-110 (roof) | 24 | 17 | 10, 12, 18, 19, 4, 6A, 9 |
| Z-104 to Z-108 (zoning) | 3 in the database | | shown once a sheet's scale is verified |

Every wall type except 17 is marked somewhere. Before this change, the numbered types (1, 4, 7, 8, 9, 10 to 19) were
never marked. "To review" marks are drawn in orange: found, but Jev was less sure, so the estimator should glance at them.

### 4. Traced walls, checked by hand

Plan A-103 (3/16" = 1'-0", 28.125 px per ft, verified), floor height 10 ft. Each wall drawn exactly 20 ft long.

| Wall | Faces | Length | Wall area | Board | Studs | Track | Sheets 4x12 +10% | Signal |
|---|---|---|---|---|---|---|---|---|
| 1 | 2 (same) | 20 ft | 200 sq ft | 400 sq ft | 16 | 40 ft | 10 | none |
| 11 | 1 | 20 ft | 200 sq ft | 200 sq ft | 16 | 40 ft | 5 | none ("One-sided wall") |
| 3A | 2+2 layers (different) | 20 ft | 200 sq ft | 800 sq ft | 16 | 40 ft | 19 | red "double sided" |
| 10 (concrete) | 0 | 20 ft | 200 sq ft | 0 | 0 | 0 | 0 | none |

Hand check: board = 20 ft × 10 ft × layers on both faces; studs = ceil(20 × 12 / 16) + 1 = 16; track = 2 × 20 = 40 ft;
sheets = ceil(board × 1.10 / 48). Every value matched.

Double trace of 3A: board 800 sq ft before and after; the wall is still counted once (length 20 ft, 16 studs).
Face A gets 2 layers 5/8" X; face B gets 5/8" X + 1/2" cement board, each from the legend by itself.

Floor total: 1,400 sq ft board, 34 sheets, 48 studs, 120 ft track, 1,400 screws, 532 ft tape, 4.2 buckets mud.

### 5. Chatbot

| Question | Answer (short) |
|---|---|
| What is wall type 1? | The A-401 legend text, with its sheet and page |
| Is wall type 3A one-sided or two-sided? | Two-sided with different boards, both faces named, plus the traced wall |
| Is wall type 8 one-sided? | Yes: 2 layers 5/8" X on the interior side, sheathing outside |
| How many walls are traced and how long? | 4 walls of 4 types, 80 ft in all (after the evidence fix) |
| How much board does the traced 3A wall need? | 800 sq ft (400 per face), 19 sheets |
| How many marks of 2A are there? | 94, by sheet (matches the database count) |
| What is the wall height of this floor? | Floor-to-floor 10'-0", deck 8'-10", ceiling 8'-0", each with its sheet |

### 6. Exports and AI cost

Excel (7.9 KB) and the annotated PDF (25 MB) both download. The cost report now lists `assistant` beside the
analysis: $0.043 for the analysis and $0.038 for four chat questions. Four questions asked before the price was added
stay listed as "unpriced".

## Not verified, and known limits

- The marks were not compared with a plan marked by an estimator, so missed or wrong marks are not measured. The
  orange "to review" marks are where to look first.
- Wall type 17 (shaft wall) was not marked on any plan, and its 1" shaftliner is not read as board.
- 3B names no side; it is counted on both faces until the estimator changes it.
- Doors and windows are not deducted (as agreed). The deduction code is still in the app but unused.
- While a replacement PDF is being read, both PDFs show in the list; the old one is hidden when the new one is ready.
- Only this one plan set was run end to end.

---

# Run 2: 2026-11-30 (after the second round of changes)

| Check | Result |
|---|---|
| Backend tests (offline, 418) | All pass |
| Frontend type check | Passes |
| Lint of every changed file | Passes |
| Fresh upload of the Queens PDF in a new project, upload to ready | 553 s (9.2 min); render 310 s on a busy laptop |
| Tag marks (only wall tags now) | 324 on the 10 A-plans (was 424): 100 callouts that Jev said are not wall tags were left out; nothing marked in the notes or title column; 19 of 21 types found (17 and 3B not found) |
| Scale | Every A-plan read and verified automatically (3/16" = 1'-0"); the zoning sheets print no scale |
| Heights for A-103 (2nd floor), no model call | Floor to floor 10'-0"; floor to deck 8'-10" (bath); floor to ceiling 8'-0" (bath); ceiling note 8'-0"; two other vertical dimensions |
| Meaning search | The PDF was embedded by the worker after indexing: 460 chunks, $0.029 |
| Same PDF uploaded again | Not read again: "already here" |
| Deleted, then uploaded again | The earlier copy came back with all 34 sheets ("restored") |
| Chatbot | "What drywall goes on the stair walls?" found wall type 4 by meaning; "Is 3A double sided?" yes with both faces; "Is 2A double sided?" no, same board on both faces; "How tall is the 2nd floor?" every height with its sheet |
| AI cost of the whole run | Analysis $0.043 + embeddings $0.029 + about $0.012 per chat question, all in the cost report |
| Screens (browser) | Splash in both themes; dark theme on login, projects and plan viewer; all 17 tool-bar buttons fit in one column at 768 and 560 px high; tracing near a tag picks its type and Enter saves |

Not verified: a plan set other than Queens end to end in this run; whether the 100 dropped callouts include real
wall tags (an estimator should look at a few plans; the orange "to review" marks are still 68% of the marks).
