# Flooring trade: final plan

Status (2026-12-22): steps 1-8 are built (backend/app/trades/flooring/analyze.py). Rooms and finishes are proposals an estimator checks. Tested on four real sets: clean on an enlarged finish plan with room tags; open-plan and small-scale plans still merge or miss rooms, and apartment plans with one- or two-letter room labels mostly do not work yet. Parts of this plan below may differ from what was built.

## 1. Goal
Open a project once, pick Flooring, and get per-room floor areas with the finish from the finish schedule, plus base LF,
transitions, waste and attic stock, with the estimator reviewing only what the system is unsure about. Download Flooring
alone or merged with Drywall (`?trade=flooring`, `?trade=all`).

## 2. What already exists (reuse, do not rebuild)
| Need | Reuse |
|---|---|
| Walls -> closed rooms, door gaps up to 6.5 ft, room name from text | `services/detection/rooms.py`, `runs.py`, `routers/rooms_doors.py` |
| Click flood fill, rect / polygon / cutout / count tools | `frontend/lib/floorfill.ts`, `components/viewer/*` |
| Area with holes, scale | `services/takeoff/geometry.py`, `Sheet.pixels_per_foot` |
| Vector text with positions, OCR | `page_words`, `services/documents/ocr.py` |
| Table extraction, `finish_schedule` heading | `services/context/extract.py` |
| Gemini / Claude clients, spend limits | `vision_providers.py`, `llm.py`, `spend_guard.py` |
| Open questions and facts | `services/facts/*` (add `trades/flooring/questions.py`, keys start with `flooring.`) |
| Trade box, export contract, `?trade=` | `trades/base.py`, `services/exports.py` |

Must build: finish-schedule parser, room-to-finish matcher, flooring page classifier (finish plan, finish schedule),
flooring quantity rules, flooring workspace UI, flooring export, ground-truth set and room metrics, a job dispatch hook
(`ai_tasks.run_ai_job` only accepts wall kinds today), a `trade` parameter on detect/apply rooms.

## 3. Pipeline (deterministic first, AI only for reading, human for decisions)
1. Shared steps run on upload (render, OCR, context, scale).
2. Find the finish plan and finish schedule pages (new classifier; schedule may be on another sheet).
3. Scale gate: unverified scale blocks auto-detect.
4. Clean the plan: drop hatch, dimension lines, text, furniture, door arcs; keep walls. Existing clean view is the base.
5. Rooms from vector geometry (wall lines -> close door gaps -> closed regions). Raster fallback by flood fill on scans.
6. Attach room number and name by text inside each polygon.
7. LLM reads the finish schedule into rows (room, floor, base, wall code). Code does the matching and the area.
8. Match room to finish with a confidence score (closed polygon, exactly one tag inside, area plausible, finish found).
9. Quantities: area per finish, base LF (perimeter minus door widths), transition count at material changes and doors,
   stairs, per-material waste, attic stock as its own line.
10. Review in the viewer, then export.

## 4. How the estimator works (three layers)
1. Auto-detect all rooms, estimator accepts or fixes (fastest).
2. Hover a room to see it highlighted, click to fill. Geometry first; if it fails, SAM / SAM2 on the cleaned image.
3. Magnetic trace along walls for open plans (loop closes when it returns to the start, or Enter).
After a fill: popup with room number, name, finish code (prefilled from the schedule), area, perimeter. Remaining
unfilled floor is shown in a different colour, so a missed room is visible. Final check: sum of rooms against the total.

## 5. Models
No pretrained model is trusted for commercial sheets (CubiCasa5K, small U-Nets, YOLO floor-plan detectors are trained on
residential or CAD data; some are non-commercial or AGPL). Plan: geometry first, SAM / SAM2 only as a click assist for
scans and unclear walls (check licence file (verify)), Kreo `space` API only as a benchmark. Fine-tune our own small model
only after the ground-truth set exists and shows geometry is not enough.

## 6. Human decisions the tool must ask (open questions, never silent)
Column and casework deductions, roll direction and seams, pattern, transition type, existing floor demo or overlay,
substrate and moisture, alternates, plan vs schedule conflicts, rooms marked NIC, who supplies stairs and mats.

## 7. Data per room
room number, name, level, floor / base / transition codes, gross area, deductions with their decision, perimeter and door
widths, door count, layout and roll width, waste %, flags (substrate, prep, conflict), confidence.

## 8. Where code goes
```
backend/app/trades/flooring/  router.py rules.py prompts.py ai.py questions.py export.py models.py migrations.py
backend/tests/trades/flooring/
frontend/trades/flooring/     FlooringWorkspace.tsx components/ lib/
```
Rules: no import of another trade; rows use `trade="flooring"`; every query filters with `core/trade_scope.py`; fact keys and
`dedupe_key` start with `flooring.`; new tables are named `flooring_*`. Pass `?trade=flooring` from every flooring API call.

## 9. Phases
| Phase | Work | Done when |
|---|---|---|
| 0 | Estimator answers (section 10); collect 15-30 real plan sets with their takeoffs | Plans and answers in hand |
| 1 | DONE 22 Dec 2026: the estimator's rules in `trades/flooring/rules.py`, the five condition types, the flooring workspace (shared viewer + conditions panel), Excel/CSV download with an assumptions sheet | An estimator can measure a floor by hand and download it |
| 1b | Ground truth + eval harness (room IoU, area error %, schedule match rate); baseline with the current tools | Baseline numbers recorded |
| 2 | Vector rooms on flooring: clean image, door gaps, hatch / furniture filter, room tags, `trade` param on detect/apply | Beats baseline on held-out sheets |
| 3 | Finish-schedule parsing, matcher, confidence, flooring page classifier | Schedule match rate measured |
| 4 | Review UI (hover fill, confidence queue, merge / split, finish dropdown), quantities (base, transitions, waste, attic) | Estimator can finish a floor without leaving the tool |
| 5 | Flooring Excel / PDF export and `?trade=all` merge; open questions | Download matches estimator's sheet |
| 6 | SAM click-assist and scan fallback tested on real sheets; decide on fine-tuning; Kreo benchmark | Decision recorded |

Each phase ends with tests green, a drywall regression check, and an estimator review before the next starts.

## 9b. The estimator's standing rules (answered 22 Dec 2026)

These are in `backend/app/trades/flooring/rules.py`; change them there, not here.

| Rule | Answer |
|---|---|
| Source drawing | the finish plan, with the room finish schedule |
| Restroom and washroom | the same room |
| Restroom floor, when not scheduled | porcelain tile |
| Restroom wall base | none; tile runs up the wall instead |
| Restroom wall tile height, when not given | the estimator picks 5'-0", 6'-8" or 7'-0" |
| Wall base elsewhere | 4 in, measured in LF; material from the schedule |
| Wall base material, when not named | rubber cove base, ASTM F1861 Type TS (confirm: rubber against vinyl is a price difference) |
| Room with nothing scheduled | sealed concrete. NOT a blanket default: a scheduled room keeps its own finish |
| Transition strip | LF, measured along the transition line the finish plan draws, at doors and room breaks |
| Exterior threshold | counted per exterior door (EA). Usually Division 08 door hardware, so left out of the bid until confirmed |

Still open: waste percentages per material, attic stock, production rates, and the deduction rules in section 10.

## 10. Questions for the estimator
1. Plan vs schedule disagree: which wins, how is the conflict recorded?
2. Column and casework deductions: sizes and kinds.
3. Door opening area when two materials meet.
4. Broadloom: roll width, seams, direction, pattern repeat, waste.
5. Waste % per material and layout; room overrides?
6. Small rooms and closets rule.
7. Base LF: door widths, cabinets, corners.
8. Transitions: every door or only material changes; how the type is chosen.
9. Stairs: treads, risers, nosing, landings.
10. Default floor prep and exclusions.
11. Wall tile and shower pans: flooring scope or tile scope.
12. Floor / phase split and alternates.
13. Production rates per material.
14. Attic stock and rounding to boxes / rolls.
15. Pre-bid sanity checks and tolerance.
Extra: finish schedule on the plan or a separate sheet; which flooring types first; output format (GC bid form or own Excel,
labor / material split); can we have past plans with their takeoffs.

## 11. Risks and answers
| Risk | Answer |
|---|---|
| Wrong scale scales every area | Block auto-detect until verified; log scale as a fact |
| Open plans without walls | Magnetic trace; ask, never guess |
| Filled / hatched walls | Clean-image step; SAM fallback |
| Door gaps too small or too large | Tolerance tested on ground truth |
| Several plans or scales on one sheet | Split by region before detection |
| Schedule on another sheet or odd codes | Normalise codes; flag unmatched rooms |
| Scans | Raster flood fill and SAM, lower confidence, review |
| Model licences (non-commercial, AGPL) | Check each licence file before adding any weights |
| No ground truth | Phase 0 and 1 first; nothing is called accurate without numbers |
| Breaking drywall | Boundary tests, drywall regression suite, separate `trade` data |
