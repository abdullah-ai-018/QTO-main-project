# Proposal: automatic wall takeoff from vector PDFs using the Claude API

Written to hand to the project agent. Question for the agent: **which of these steps already exist in our system, which are missing, and can the missing ones be added without breaking the current pipeline?** Please answer step by step, citing files.

## Goal

Input: a vector PDF plan set (drywall scope).
Output, with as little manual work as possible:
1. Every wall found, typed, and measured.
2. An annotated PDF (walls coloured by type, labelled with length).
3. A quantity file (Excel/CSV) with totals: wall area, boards, studs, track, screws, tape, mud, with waste.
4. A short report listing what was assumed and what needs human review.

## Core rule

**Code measures. Claude interprets.**
Lengths, areas and totals come from exact vector geometry and plain code, never from a model's estimate. The Claude API is used only to read legends/notes, classify, flag problems and ask questions.

## Steps

### 1. Read the PDF geometry (code)
- Extract every vector path (lines, rects, polylines) with coordinates, layer or colour, line width, and the text with positions (PyMuPDF).
- Keep this as a clean per-page data structure. No image processing needed for vector PDFs.

### 2. Find the scale (code, Claude as fallback)
- Look for scale text ("1/4" = 1'-0"", "1:50") and for a drawn scale bar or a known dimension string.
- Convert PDF units to real feet/metres. If two methods disagree or none is found, ask the user instead of guessing.

### 3. Find wall candidates (code)
- Wall lines are usually pairs of parallel lines a wall-thickness apart, or thick lines, on wall layers or in a consistent stroke style.
- Merge pairs into wall segments with centreline, length, thickness.
- Drop non-wall geometry: furniture, dimension lines, hatch, grid lines, title block.

### 4. Subtract openings (code)
- Detect door swings and window symbols (arcs, gaps in wall pairs, blocks) and cut them out of the wall length.

### 5. Read legend, notes and tags (Claude API)
- Send the legend and general-notes regions (as text, plus an image crop if the legend is graphical) and ask for structured output: wall type id, description, layers (board type and thickness, stud size and gauge, insulation, fire rating), height notes.
- Return strict JSON validated against a schema. Reject and retry if it does not validate.

### 6. Assign a type to each wall (code + Claude)
- Match tags near each wall (e.g. "A1", a type bubble) to the legend entries from step 5 by position (code).
- For walls with no tag or an ambiguous tag, send a small cropped view to Claude and ask for a type with a confidence value. Low confidence goes to the review list, not into totals silently.

### 7. Find wall heights (Claude + user)
- Search sections, wall-type details, notes and room finish schedules for heights ("to deck", "to 9'-0" AFF").
- If not found, put the question in the existing Questions panel. Never invent a height.

### 8. Calculate quantities (code)
- Area = length x height minus openings, per wall type and per level/room.
- Boards (both faces), studs at the specified spacing, track, fasteners, tape, joint compound, insulation, plus the waste factor from settings.
- Use the existing calculators/material rules where they already exist (see WALL_TAGS_AND_MATERIALS.md).

### 9. Quality checks (code first, Claude second)
- Code checks: walls that do not close rooms, zero-length or very short segments, untyped walls, missing heights, totals far outside normal ranges for the floor area.
- Claude check: given the structured result and the page, list anything that looks missing or inconsistent. Output is a review list only; it never edits numbers.

### 10. Outputs (code)
- Annotated PDF: coloured by wall type, length labels, legend.
- Excel/CSV: per-wall rows and per-type totals.
- Review report: assumptions, low-confidence items, open questions.

### 11. Human review loop
- The user opens the viewer, fixes wrong types/heights, answers questions; quantities recompute instantly because they come from code.
- Corrections are saved so the same plan re-runs identically.

## Where Claude API calls are made, and why

| Call | Input | Output | Cost control |
|---|---|---|---|
| Legend/notes reading | Text blocks (and one image crop if needed) | JSON of wall types | Once per plan set |
| Ambiguous wall typing | Small crops | Type + confidence | Only walls code could not resolve |
| Height search | Text of notes/sections | Height + source | Once per sheet |
| Final sanity review | Structured summary | List of concerns | Once per run |

Use prompt caching for the repeated legend context, and a cheaper model for the simple crops.

## Known limits (please check against our code and sample plans)

- Heavy plans with lots of non-wall linework make step 3 the hardest part.
- Heights are often not on the plan; the Questions panel is the honest answer.
- Drawing styles differ between firms; test on 5-10 real plans before trusting it.
- Realistic target: most of the work automatic, the rest reviewed by a person. Not "one click, final".

## What I need from the agent

1. For each step 1-11: **already implemented** (file/function), **partly**, or **missing**.
2. Which missing steps fit our current architecture (backend routers/services, viewer, Questions panel) without rewrites.
3. Where Claude is already called in the code, and whether the calls follow the "code measures, Claude interprets" rule.
4. A recommended order of work and a rough size for each piece.
5. Anything in this proposal that would not work with our system, and why.
