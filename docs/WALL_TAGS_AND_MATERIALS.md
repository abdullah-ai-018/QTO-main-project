# Wall tags, legend parsing, heights and materials

This page explains how a wall tag (A1, A2, B-17, WT-3, 1A ...) travels from the printed legend to the numbers in the
Excel file. Everything is read from what is printed; the app never invents a board, a side or a height. Where the
printed text is silent, either the estimator is asked or (for sides and boards only) Gemini decides with a stated
confidence, and the answer is shown and recorded.

Code map:

| Topic | File |
|---|---|
| Legend reading, tag patterns, wall category | `backend/app/services/ai/wall_pipeline_providers.py` |
| Catalog (which definition wins for a sheet) | `backend/app/services/ai/wall_workflow.py` (`catalog`) |
| Finding tags on plans | `backend/app/services/ai/tag_locator.py`, `drawing_area.py` |
| Legend text to faces, layers, boards; quantities | `backend/app/services/takeoff/materials.py` |
| Condition defaults, height hints, run totals and formulas | `backend/app/services/takeoff/wall_runs.py` |
| Gemini decision for a silent legend | `backend/app/services/ai/wall_decision.py` |
| Heights from sections | `backend/app/services/ai/section_heights.py` |
| Tracing screens | `frontend/components/viewer/TagPicker.tsx`, `WallBuildPopup.tsx`, `WallHeightsPopup.tsx`, `MaterialsPopup.tsx` |

## 1. Finding wall types in the legend

A wall tag is **a short code in front of a description of a wall**. `extract_wall_types` turns the lines of one
information page into catalog entries `{tag, description, material, thickness, assembly, category, legend_row,
requires_review, confidence, evidence}`. The text comes from the PDF text layer or, for a page with none, from cached OCR.

Readers (all in `wall_pipeline_providers.py`, combined by `_all_legend_candidates`):

| Reader | What it recognises |
|---|---|
| `_legend_candidates` | A row that starts with a tag and runs on to the description (`A1 5/8" GWB ...`, `WALL TYPE 3: ...`, continuation lines up to `CONTINUATION_LINES`) |
| `_cell_legend_candidates` | Tag cells with the description beside or under them (numbered `1`, `2a`, `10`; or lettered A to F under a "PARTITION TYPES" heading) |
| `_table_legend_candidates` | A schedule table whose header names columns like STUD, GWB, LAYERS and whose rows start with a tag |
| `_detail_legend_candidates` | Wall types drawn as titled section details: tag and name in large type with a printed scale under it, construction in leader notes above. Needs at least three such titles; replaces other readings of the same tags |

A tag looks like letters then digits (`WT-10`, `A1`, `LTB.1`), a digit then a letter (`1A`, `5E`, `1A2`), a single digit
or letter, or `PW`. Tags are compared with `tag_key`, which lower-cases and drops spaces and dashes, so `A-1` and `A1`
are the same tag.

What is **not** a wall type: sheet numbers (`A-401`, also those matching a sheet in the set), sheet references, phone and
fax lines, finish and fixture codes, door and window tags (`D1`, `W3`), window schedule rows, dimension notes
(`MAX 4'-0"`), a size read as a tag (`6x8`), rows of door/access-panel/toilet-accessory schedules that name no board or
studs, spec sentences ("shall be ..."), numbered keynotes of a detail, a sample symbol of a symbol legend, and a tag that
stands alone in several places on a page with no types heading (those are callouts on a drawing). A row with no wall
wording is kept only when it stands alone on a wall-information page near its heading, and is flagged `requires_review`.

`wall_category` labels each entry from the printed materials only: masonry (CMU), concrete, mixed construction,
steel-stud drywall partition, drywall partition, steel-stud framed wall, wood-framed, glass, or a rated/unrated
partition whose construction is not printed. Nothing is dropped by a probability; an entry with no specification is kept
and flagged for review.

### Which definition a sheet uses (`wall_workflow.catalog`)

A tag may be defined on several pages. For a sheet, its own legend row wins, then definitions in the same PDF, then
others. A row of a printed legend defines the type; mentions in notes or sections stay as sources only. Among equal
rows, the one that prints most (board, studs, thickness) wins. If another sheet prints a different board, thickness or
assembly, it is listed in `other_definitions`; the wall type is not rewritten by the other sheet, and a wall traced on
this sheet carries its own sheet's text (`evidence.legend`) and is flagged for the estimator. `conflicting_sources` is set
when the confirmed sources disagree.

## 2. Finding tags on the plans (`tag_locator.locate_tags`)

Every catalog tag is searched on every floor plan, in tiers:

1. **text**: lines of the PDF text layer (exact positions).
2. **ocr**: cached OCR lines when the page has no text layer.
3. **jev**: when neither finds a single callout (outlined text, scans with no OCR), Jev boxes the tag symbols on the
   picture. A lettered tag the text did not find is also searched on the picture, so outlined tags are not missed.

A located tag is the rectangle of the printed callout itself (not a guessed wall). Then Jev answers one yes/no question
per callout (up to `MAX_VERIFY` = 160 calls; the rest stay located and are flagged for review).

| Rule | Effect |
|---|---|
| Lettered or coded tag in the catalog (`A3`, `WT-3`) | Always marked; Jev only sets `confidence` and `requires_review` |
| Bare number (`1`, `10`) or single letter (`A`) | Marked only where it is printed alone (or as `(3)`, `TYPE 3`, `WT 3`) and Jev scores it above a floor: 0.25 for a number, 0.55 for a letter (a letter is also a grid bubble). Flagged for review below 0.75 |
| Unverified bare number | Not marked |
| Mentions ("SEE A1", "REFER TO 2A", "PER WT-3", "DETAIL 3") | Not callouts |
| Long lines, notes, schedules | Lines over 40 characters or 4 words are not callouts; a candidate surrounded by long lines is part of a notes/legend block |
| Title block and side panels | `drawing_area.title_panels` finds the strip by its long ruled line with title-block fields (sheet number, drawn by, date) beside it, whichever side. A sheet with no such rule only keeps the right 10% out |
| Notes lists | Under a NOTES, KEYNOTES or LEGEND heading a tag with words beside it is a list row; a bare number that the sheet's own keynote list describes is not a wall tag unless that note is about a wall |
| Definition rows of this sheet's own legend | Not callouts (`regions`) |
| Detail and elevation bubbles | A number printed over a sheet number is a detail reference; a letter or number beside a sheet number with other lone letters around is an elevation marker |
| A tag only Jev reads from the picture on a page with readable text | Marked only when both scores are 0.75 or more, the spot prints nothing else, and it does not look like symbol lettering (`1C` vs `IC`) |

Marks are saved as `wall_instances` (`detection.detection_box`, `confidence`, `evidence`, `requires_review`). The estimator
can keep, remove, change the type of, or request reverification of any mark (`POST /sheets/{id}/walls/{wall_id}/review`);
every decision is saved with who and when. The page's `detection_coverage` records the tier used and what was excluded.

### Suggested tag while tracing

When the estimator finishes tracing a wall, `suggestTag` (viewer page) finds the tag mark nearest to the traced line,
within 15 ft, among marks that are not removed and whose tag is in the wall type list; that tag is pre-selected with the
reason ("the A3 tag printed 6 ft from this wall"). With no mark in reach it suggests the wall type traced last. The
estimator only confirms with Enter. A wall type picked from the list first beats both.

## 3. From legend text to faces, layers and boards (`materials.py`)

A **face** is one side of the wall that takes board: `{material, layers}`. Board names come from the regex `_BOARD`
(`GWB`, `G.W.B.`, `GYP BD`, `GYPSUM WALLBOARD`, `CEMENT BOARD`, `CEMENTITIOUS BACKER`, optionally with thickness, Type X,
and qualities such as abuse, mold or moisture resistant) and are normalised by `_board_name` to names such as
`5/8" Type X GWB` or `1/2" cement board`.

| Function | Result |
|---|---|
| `legend_material(text)` | The first board the legend prints |
| `legend_faces(text)` | The faces the legend gives board to, or `None` when it names no side. One entry for a one-sided wall, two for two faces (same or different boards) |
| `legend_sides(text, count)` | The same, padded to `count` sides; a side the legend leaves bare gets `{material: None, layers: 0}` |
| `material_options(texts)` | The boards, stud sizes and layer counts that this project's wall types print, in order. The material panel offers only these; nothing is added from a built-in list |
| `build_of(item, condition)` | What goes on each side of one wall (below) |
| `side_status(item, condition)` | `differs`, `missing`, `unnamed` (below) |

How `legend_faces` reads a legend (each board is read with the side its own sentence names):

| Printed | Faces |
|---|---|
| `5/8" TYPE X GWB EACH SIDE`, `BOTH SIDES`, `EA. SIDE` | Both faces, same board |
| `ONE SIDE`, `INTERIOR SIDE`, `DRY SIDE`, `SIDE A` | One named face |
| `5/8" GWB ON SIDE A, 1/2" CEMENT BOARD ON SIDE B` | Two faces, different boards |
| `(2) LAYERS`, `TWO LAYERS OF`, `DOUBLE` before the board | `layers` = 2 (1 to 3 words/digits) |
| `... FOR DRY WALL OR ONE LAYER OF 1/2" CEMENT BOARD FOR WET WALL` | The "or" board is an alternative, not another layer |
| `ON TOP OF THE BASE LAYER OF 5/8" GWB` | Points back at a board already counted |
| One board, no side named, with `chase`, `furring` or `liner` (not `chase partition`) | One face |
| Two different boards, one layer each, no side named | First board one face, second the other |
| Otherwise no side named | `None`: sides unknown |

A side named in another sentence is not about this board (abbreviations such as `O.C.`, `MAX.` and `GYP. BD.` do not end
a sentence).

`wall_runs.condition_defaults` turns an entry into the wall type's defaults: from `legend_faces` it sets `sides` and
`layers`; with no faces it falls back to two sides, or one when the text says "one side", with layers from "(N) layers"
(default 1). `is_drywall` is false for CMU or concrete walls (no board) unless the legend furs them out with board on a
named face; `include_framing` is true for studs. `wall_runs.describe_faces` writes the sides in words for the screen and
the chatbot: one-sided, two-sided same board, or double sided different boards (only then is a wall flagged "double sided").

### `build_of`: the order of precedence

For one traced wall, the sides are taken from the first of:

1. The wall's own build (`evidence.build`), if it carries any material or it is a face of a double trace.
2. The wall type's build (`classification.build`, set with scope "every wall of this type").
3. What the legend prints (`legend_sides`).
4. What Gemini decided (below), when the legend names no side and the decision is sure.
5. The wall type's `sides` and `layers`, with the board the legend prints for any side (`legend_material`).

A side saved with layers but no material gets the board the legend prints for it, so a wall never shows "material not
chosen" when the legend says what it is. A face of a double-traced wall keeps its own build even when empty (the bare
face of a one-faced type).

### `side_status`: when the app asks

| Flag | Meaning | Effect |
|---|---|---|
| `differs` | Board on both faces and the two faces differ | The wall is marked red as "double sided"; the estimator can **Double trace** |
| `missing` | A side takes board (layers above 0) but no material is known | `input_needed`: "a face has no material printed in the PDF" |
| `unnamed` | Both faces take the wall's board, but the legend names no side, the choice is not the estimator's and not a sure Gemini decision | `input_needed`: "the PDF names no side for its board: say which faces take it" |

Also flagged: a masonry or concrete wall with studs whose legend prints no board ("masonry with studs: the PDF prints no
board, so none is counted"), and a tag the sheets define differently. Any `input_needed` sets `needs_material` and the flag
"needs estimator input".

## 4. When the legend is silent: the Gemini decision (`wall_decision.py`)

A legend often prints `(1) LAYER 5/8" GWB` and nothing about sides, or a board with no thickness. An estimator applies the
usual conventions and states the assumption. `wall_runs.attach_decision` does the same with Gemini, **once per wall type
per legend text**:

- It runs when a wall type is created or refreshed (`ensure_condition`, i.e. when a wall is traced), only if the legend text
  names a board (`has_board`), `legend_faces` is `None`, and the type was not set by hand (`drywall_proof.manual`).
- It sends the legend line (first 1500 characters) and the project's general notes (first 2000) to Gemini
  (`ask_gemini_text`, model `ASSISTANT_GEMINI_MODEL` else `GEMINI_MODEL`, minimal reasoning, 25 s timeout). Any failure
  (no key, network, bad JSON, timeout) leaves the safe reading and the estimator is asked.
- The system prompt gives these rules in order:
  1. Text that names the sides controls (one side, each side, side A/B, furring, liner).
  2. `(N) LAYER(S)` with no side named means N layers on **each** side.
  3. Furring, liner and chase walls against masonry or concrete, and walls with board on one face only, have one face.
  4. Tile or wet-wall backer (cement board) goes on the wet face only unless the text says each side; the other face is
     gypsum only if the text or notes say so, otherwise nothing, and confidence is lowered.
  5. Shaft walls: shaftliner on the shaft face, gypsum on the room face (two different boards).
  6. Rated walls (hour rating, UL, Type X): both faces, same layers, unless the text says otherwise.
  7. A missing thickness or type comes from the general notes ("U.O.N."); otherwise 5/8" (Type X for a rated wall) and
     the assumption is listed in `assumed`.
  Never invent a board the text does not support; `confidence` is 1 only when the text states it, about 0.8 for a
  standard convention, below 0.6 when guessing.
- The answer `{faces, confidence, assumed, reason}` is validated (1 or 2 faces, 1 to 4 layers, a material name,
  confidence clamped to 0..1) and stored at `classifications.drywall_proof.decision` with `for` (the normalised legend text
  it was decided for). A change of the legend text makes the decision stale and it is asked again.
- **Confidence threshold: `SURE = 0.7`.** At 0.7 or more (and the text unchanged) `decision_faces` feeds `build_of` and the
  wall type's `sides` is set to the number of faces; the wall counts without asking and `side_status` reports `decided`.
  Below 0.7 the decision is only recorded and the estimator is asked (`unnamed`).
- A hand choice always wins: setting `is_drywall` or saving a build replaces the decision for counting, and the model's
  answer stays in the proof.

## 5. Sheet sizes, taping and waste

| Item | Rule |
|---|---|
| Gypsum sheets | The wall type's own sheet size (`classifications.board_width_ft` x `board_length_ft`, default 4 x 12 ft) |
| Cement board | The project's cement board size, **3 x 5 ft** by default (`cement_board_width_ft`, `cement_board_length_ft` in the project settings). A face whose material matches `cement` or `backer` is bought in this size |
| Mixed boards | `sheet_groups` groups a wall type's board by sheet size and counts sheets per group; `board_size` reads like `4x12 + 3x5` |
| Waste | `classifications.waste_pct` (default 10%) is applied to **sheets only**: `sheets = ceil(sqft x (1 + waste/100) / sheet area)` per group |
| Taped and mudded | **Gypsum faces only.** Faces whose material matches cement, backer, plywood, plaster, concrete, masonry, CMU or tile are not taped or mudded (`_NOT_TAPED`) |
| Openings | Doors and windows are counted but **never cut out** of the board (the estimator's rule: take the wall area whole) |

## 6. Heights

A traced wall needs a height. The `POST /sheets/{id}/wall-runs` call refuses (409) without a verified scale, or without a
height (typed, picked, or the floor's saved `wall_height_ft`).

Order the app uses for a wall (`materials.item_height`): the wall's parts (area-weighted), else the height chosen for that
wall, else the floor's saved height, else the wall type's own `height_ft` (10 by default).

Where the choices in the dialog come from:

| Source | How |
|---|---|
| Legend hint | `wall_runs.height_hint(text)`: `deck` ("to deck", "to structure above", "underside of roof deck", "full height", "deck to deck"), `partial` ("4'-0" high", half wall, knee wall, pony wall), `ceiling` (only when it says to the ceiling). Phrases about a finish ("tile full height") are ignored. If it says both deck and partial the estimator decides. The hint only pre-selects a chip |
| Floor heights | `GET /sheets/{id}/heights` lists every height the drawings print for this floor (floor to floor, ceiling, deck, named heights, ceiling notes), read from the saved page text with no model call (`assistant_retrieval.floor_height_list`) |
| Default choice | The printed height matching the legend hint if the floor has one, else the floor-to-floor height. The estimator confirms |
| Section heights | `section_heights.find_section_heights` finds at most 3 pages (`MAX_PAGES`) that show the wall type and reads the heights printed beside its tag (printed, or computed from level marks) with no model. Only when no page prints one does it make one Gemini crop call (minimum confidence 0.6), labelled "measured" and shown with a warning. A height is reported only when the page names the wall type and the value can be that wall's height (overall building, parapet and bulkhead dimensions are left out). Saved per sheet and tag in `section_height_results` and booked as an `ai_runs` row (`section_heights`). It runs only when an editor asks (`POST /sheets/{id}/section-heights`, "Measure from the section with AI"). A measured height is written to a wall only when the estimator chooses it |
| Typed | Any feet-and-inches value (`10'-6"`, `10 6`, `10.5`) |

### Split heights (parts)

One wall type often runs to the deck in one place, to the ceiling in another and 4 ft high in a third. **Split heights**
(`PUT /items/{id}/wall-heights`) cuts a traced wall along its length into up to 12 parts. Each part has a `share` of the
length (shares add up to 1 within 0.001), `height_ft`, `height_label` and `source` (`estimator`, `legend`, `room`, `section`; the last three are filled in by the system and flagged to check). A part height is 3 to 60 ft.
Shares, not feet, are stored so a later scale change keeps the parts consistent. The wall's height is the area-weighted
height, so length x height equals the sum of length x share x height of each part. `DELETE` returns to one height. A
double-traced wall keeps the parts on both traces.

### Double trace

A wall with a **different board on each face** is flagged red. **Double trace** (`POST /items/{id}/double-trace`) makes two
traces: face A keeps the wall's length, area and framing; face B is a copy drawn a little way off that carries only side
B's board. `second_face` marks the copy, so length, area and studs are counted once, while board is counted per face.
One trace with both faces and two traces give the same board. A face the type leaves bare stays bare. "Back to one trace"
(`DELETE`) returns to exactly what the wall had when neither face was changed. Undo and redo bring back the same second
trace.

## 7. Formulas

Per traced wall (`materials.summarize`, shown to the estimator with the numbers in `wall_runs._calc`). `L` = length in
feet from the traced points and the sheet scale, `H` = height, `A = L x H` = wall area.

| Quantity | Formula |
|---|---|
| Wall area | `L x H` (with parts: sum of `L x share x height`) |
| Board sq ft | `A x layers` for each face, summed over faces (a one-sided wall counts one face, a two-faced wall two) |
| Sheets | per sheet-size group: `ceil(group sq ft x (1 + waste%) / sheet area)` |
| Studs | `ceil(L x 12 / spacing_in) + 1` (spacing from the build, default 16 in; the +1 is the closing stud). Not counted on a second face, and only when the build is framed |
| Track | `2 x L` (top and bottom). Not counted on a second face |
| Screws | `ceil(board sq ft x screws_per_sqft)` (default 1.0; no waste) |
| Tape | `taped sq ft / 1000 x tape_ft_per_1000_sqft` (default 380 ft) |
| Joint compound (mud) | `taped sq ft / 1000 x mud_buckets_per_1000_sqft` (default 3 buckets) |

`taped sq ft` is the board sq ft on gypsum faces only. An area item (`kind: area`) uses `board = area x layers`. Walls on
a wall type with `is_drywall` false (CMU, concrete) are measured but take no board. Screws, tape and mud rates are project
settings (`DEFAULT_PROJECT_SETTINGS` in `models.py`, edited with `PATCH /projects/{id}` `settings`, shown in the
Quantities & export tab). Totals are the sum of the rows. The Excel workbook and the annotated PDF read the same
`summarize` numbers, so screens and files cannot disagree.

## 8. The "ask only when unknown" material panel

After **Save** in the tracing dialog the server returns the takeoff for the new wall. If `run.needs_material` is true
(a face with no printed material, a board the legend does not place on a face, a masonry wall with studs and no board), the
viewer opens `WallBuildPopup` in its compact mode on the wall (`auto`):

- It shows what the PDF already settled as read-only lines ("5/8" Type X GWB x 2 (read from the PDF)") and asks **only**
  about the unknown face: "The PDF does not say what goes on side B. Which material?" with chips of the boards this
  project's legends print (`GET /projects/{id}/material-options`), "Nothing on this side", and a box for another
  material. When both faces carry the same board but the PDF names no side, it asks "Same board, or something else?"
  with a "Same as side A" chip.
- **Later** closes it; **Edit everything** opens the full editor (one side only, both sides same board, both sides
  different boards; layers 0 to 4 per face in the editor; framed or not; stud spacing; scope: every wall of this type on all floors, or
  only this wall).
- If nothing is unknown, no panel opens: a wall with different boards on its faces is only flagged red with a hint to
  double trace; a double trace says "Both sides are set: A: ... B: ...".

The quantities keep using the legend's reading while a question is open, and the run says what is waiting (`input_needed`).
