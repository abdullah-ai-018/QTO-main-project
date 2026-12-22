# Flooring estimating rules: waste, attic stock, rooms, deductions

Researched December 2026. The values are coded in `backend/app/trades/flooring/estimating.py`. The company estimator's
standing rules (`rules.py`, `FLOORING_PLAN.md` section 9b) come first, then the project specification, then this file.

Status words: **Sourced** = a cited page states the number. **Partly** = the source gives a range or a related product,
and the number was picked from it. **Assumption** = no source; it must be confirmed.

Most waste sources are estimating vendors and calculator pages, not manufacturers or trade associations. Attic stock
comes from owner master specifications, which differ from owner to owner (several of these values are editable template
fields). Sources marked "seen in a search summary" were not opened.

## 1. Waste and attic stock

Waste is added to the net quantity. Attic stock is a percent of the net (installed) quantity, on its own line.

| Key | Waste % | Status, source | Attic % | Status, source |
|---|---|---|---|---|
| porcelain_tile | 10 | Sourced: 10-15 straight set, 15-20 diagonal, 20-25 herringbone [V] | 3 | Sourced: tile, trim and grout [NY-T] (Kutztown uses 4) |
| wall_tile | 10 | Partly: tile figure [V], not wall-specific | 3 | Sourced [NY-T] |
| carpet_tile | 5 | Sourced [V]; [EX] 5-10; [SH] 2-3 | 5 | Sourced: 5, not less than 10 SY [NY-C]; [CSU] 5 |
| walk_off_mat | 5 | Assumption: as carpet tile | 5 | Assumption: as carpet tile |
| lvt | 8 | Partly: 5-10 [V], 7-10 [EX] | 2 | Partly: 1 box per 50 [NY-R]; [LANL] uses 5 |
| vct | 7 | Partly: 5-10 [RUH] | 2 | Partly: 1 box per 50 [NY-R]; Kutztown 1 per 30 [KU] |
| sheet_vinyl | 10 | Assumption: weak residential sources say 10-20; roll goods really need a seam layout [EX] | 2 | Sourced: 10 LF of roll per 500 LF [UH] |
| wall_base | 10 | Partly: a vendor's sample workbook [V] | 2 | Sourced: 10 LF per 500 LF or fraction [NY-B] |
| transition_strip | 10 | Assumption | 0 | Assumption |
| stair_nosing | 10 | Assumption | 0 | Assumption: no figure found |
| stair_tread | 0 (count) | Count | 0 | Assumption: no figure found |
| exterior_threshold | 0 (count) | Count | 0 | Assumption |
| underlayment | 5 | Partly: 5-10 [UL] | 0 | Assumption |
| floor_prep | 0 | Assumption: an area of work; bag yield depends on depth | 0 | Assumption |
| moisture_mitigation | 0 | Assumption: coverage allowance belongs to pricing | 0 | Assumption |
| sealed_concrete | 0 | Assumption: billed by floor area; sealer gallons may carry about 10 [SEAL] | 0 | Assumption |
| floor (material unknown) | 10 | Assumption | 0 | Assumption |

Not coded:
- Minimums in the specifications: carpet 10 SY per type [NY-C]; base 10 LF for any fraction of 500 LF [NY-B]. The code
  uses the plain percentage, so small jobs can come out under these minimums.
- Rounding to cartons, rolls and sticks. It depends on the product (for example VCT at 45 SF a carton [HD]).
- Diagonal, herringbone and large-format uplifts.

## 2. Locker rooms, showers, toilet areas, janitor closets

A locker room is its own room kind (`room_kind` returns `locker`), not a restroom.

- **Finishes differ by owner, so read the schedule.** Ohio's school design sheet lists welded sheet vinyl or rubber
  flooring, with porcelain or ceramic mosaic tile or resinous flooring as options; base is resilient, integral sheet,
  tile or integral resinous [OH]. Colorado State uses glazed block, ceramic tile or FRP on locker room walls [CSU].
- **Showers:** slip-resistant porcelain or ceramic tile [CSU]; Florida State calls for tile over a watertight membrane
  [FSU, seen in a search summary only]. Shower pans and waterproofing may sit in the tile scope: ask.
- **Toilet areas inside a locker room:** no source treats them separately. When they are drawn and named as their own
  room, measure them as a restroom under the estimator's restroom rules.
- **How to take off (assumption):** split the locker room by floor material (dry locker area, drying area, shower,
  toilet area), each as its own area; base by the scheduled base type, leaving out lengths where wall tile or an
  integral cove replaces it; a transition at each material change. Whether flooring runs under lockers or stops at a
  concrete locker base is read from the details, not assumed.
- **Janitor closets:** not restrooms. Schedules vary; one owner uses ceramic tile with a 4 in base [GMU]. Use the
  schedule, otherwise the estimator's "nothing scheduled" rule.
- **Storage rooms** are never restrooms or locker rooms, whatever their name mentions.

## 3. Wall base, columns, casework, transitions

| Rule | Status, source |
|---|---|
| Deduct each door opening (and cased opening) from base LF | Sourced [CFE], [BYU] |
| Do not deduct an opening the base runs through; an archway that gets base is not a door | Sourced [BYU] |
| Door of unknown width: 3'-0" (`DOOR_WIDTH_DEFAULT_FT`). Use the drawn or scheduled width first; a pair is two leaves | Partly: common commercial leaf [DOOR]; ADA needs 32 in clear [ADA] |
| Include column faces and casework toe kicks in base only where the drawings or specification show base there | Sourced [CFE] |
| Floor area: deduct full-height columns, stair openings, large pads; do not deduct doors | Sourced [EX]; no US size threshold was found, so small columns are the estimator's call |
| Flooring under cabinets: glue-down and sheet usually run under, floating floors stop at the toe kick | Sourced [EX]; the drawings decide |
| Transition wherever the floor material or height changes | Sourced [CFE] |
| At a door the transition sits under the closed door | Partly: trade guides [TR] |

The estimator's rule that transitions are measured along the line the finish plan draws stands as written.

## Sources

- [V] https://www.vertigraph.com/flooring-takeoff-software
- [EX] https://exayard.com/learn/flooring-takeoff
- [RUH] https://www.ruh.ai/industrial/construction/glossary/vct-tile (seen in a search summary)
- [SH] https://cdn.shopify.com/s/files/1/0197/8564/6144/files/CarpetTilePocketGuide.pdf (Shaw, Philadelphia Commercial)
- [UL] https://calculator.academy/floor-underlayment-calculator/ (seen in a search summary)
- [SEAL] https://calculator.academy/concrete-sealer-coverage-calculator/ (seen in a search summary)
- [HD] https://www.homedepot.com/p/Armstrong-Flooring-Imperial-Texture-Charcoal-12x12-Water-Resistant-Glue-Down-Vinyl-Floor-Tile-45-sq-ft-case-51915031/202599909 (seen in a search summary)
- [NY-T] https://online2.ogs.ny.gov/dnc/masterspec24/docs/Division09Finishes/093013.0CeramicTiling.docx
- [NY-C] https://online2.ogs.ny.gov/dnc/masterspec24/docs/Division09Finishes/096813.0TileCarpeting.docx
- [NY-B] https://online2.ogs.ny.gov/dnc/masterspec24/docs/Division09Finishes/096513.0ResilientBaseandAccessories.docx
- [NY-R] https://online2.ogs.ny.gov/dnc/masterspec24/docs/Division09Finishes/096519.0ResilientTileFlooring.docx
  (the "50" is a bracketed, editable value; seen in a search summary)
- [UH] https://uh.edu/facilities-planning-construction/vendor-resources/owners-design-criteria/master-specs/pdf/09-65-16-resilient-sheet-flooring.pdf
- [LANL] https://engstandards.lanl.gov/specs/09-6500.docx
- [KU] https://kutztown.edu/Departments-Offices/M-R/ProjectServices/Documents/300TechnicalSpecifications/Design%20Guideline%20Updates%202023/309%20DIV-09%2C%20Finishes/096500%20RESILIENT%20FLOORING.pdf
- [OH] https://dam.assets.ohio.gov/image/upload/ofcc.ohio.gov/OSDM/2024/Files/ch5_fs-9_restroom-locker-room-data-sheet.pdf
- [CSU] https://www.fm.colostate.edu/division-09-finishes/
- [FSU] https://www.facilities.fsu.edu/depts/designConstr/New_Design_Guidelines/In_Progress/Div%209%20-%20Finishes/div_9_finishes.pdf
- [GMU] https://facilities.gmu.edu/wp-content/uploads/DIV-09-FINISHES.pdf
- [CFE] https://www.commercialflooringestimating.com/articles/wall-base-transitions-takeoff.html
- [BYU] https://books.byui.edu/construction_estimat/interior_finishes_es (seen in a search summary)
- [DOOR] https://www.cdfdistributors.com/blog/post/complete-guide-for-general-contractors-everything-you-need-to-know-about-commercial-door-sizes
  (seen in a search summary)
- [ADA] https://www.access-board.gov/ada/guides/chapter-4-entrances-doors-and-gates/
- [TR] https://dgfloors.com/tile-doorway-transition/ (seen in a search summary)

## Questions only the company estimator can settle

1. Waste per material: do these match your price sheets? What for diagonal, patterned and large-format layouts?
2. Attic stock: always carried, or only when the specification asks? Apply the specification minimums (carpet 10 SY, base
   10 LF)? Round to full cartons?
3. A locker room with no scheduled floor: what is priced? "Sealed concrete" is unlikely to be right for it.
4. A name such as "LOCKER/TOILET" covering one outline: tiled walls and no base like a restroom, or the schedule only?
5. Shower pans, waterproofing and wall tile: flooring scope or tile scope?
6. Flooring under lockers, or stopping at a concrete locker base?
7. Smallest column or casework you deduct from floor area, and do you add base around columns?
8. Is 3'-0" right for an unknown door, and are cased openings and storefront doors deducted the same way?
9. Sheet vinyl and rubber: roll widths, seam layout, flash cove height.

## Decision (2026-12-22): restroom wall base

A restroom takes no wall base unless the drawings specify one (for example a "B-2 restroom wall base" in the finish
schedule); then it is counted. Wall tile printed in the base position of a room tag is not a base.
