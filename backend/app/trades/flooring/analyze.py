"""The flooring steps run in order for one sheet, and the accepted rooms turned into the takeoff.

1 shared upload (already done)   2 pages.find_pages          3 the sheet's scale must be verified
4-6 rooms.find_rooms             7 schedule / room tags      8 match.match_rooms

What the whole set says (which pages are schedules, the finish legend, the scheduled rooms) is read once per PDF and
kept, so a paid reading of a pasted schedule is never paid for twice. Nothing is written to the takeoff until the
estimator accepts it (`apply`)."""

import logging
import math
import re
from dataclasses import asdict, replace

import fitz
from fastapi import HTTPException
from shapely.geometry import Point, Polygon
from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import AiRun, Classification, PlanFile, Sheet, TakeoffItem
from app.services.ai import budget
from app.services.ai.llm import AIError
from app.services.takeoff.geometry import compute_quantity
from app.trades.flooring import ai, rules
from app.trades.flooring.contract import FINISH_PLAN, FINISH_SCHEDULE, ScheduleResult, ScheduleRow
from app.trades.flooring.estimating import WASTE_PCT, room_kind
from app.trades.flooring.finish_areas import split as split_area
from app.trades.flooring.match import match_rooms
from app.trades.flooring.page_text import add_ocr_text
from app.trades.flooring.pages import find_pages, page_lines
from app.trades.flooring.review import review_rooms
from app.trades.flooring.rooms import find_rooms
from app.trades.flooring.schedule import read_room_tags, read_schedule

log = logging.getLogger(__name__)

SET_KIND = "flooring_set"   # AiRun.kind of the kept reading of a whole PDF (at most 20 characters)
MAX_AI_PAGES = 2            # schedule pages of one set that may be sent to the model
TRADE = "flooring"
AUTO = "flooring_auto"      # evidence.source of a piece made from an accepted room

# Words in the legend's description, else the code's prefix, say which condition a finish is billed as. Order matters.
BY_WORDS = (("floor", r"EPOXY|RESINOUS|TERRAZZO|\bWOOD\b|RUBBER FLOOR"),  # named by their code, not another material
            ("walk_off_mat", r"WALK[- ]?OFF|ENTRANCE MAT|\bWOM?\b"),  # a walk-off CARPET TILE is a walk-off mat
            ("carpet_tile", r"CARPET|\bCPT"),
            ("lvt", r"\bLVT|\bLVP|LUXURY VINYL|VINYL PLANK"), ("vct", r"\bVCT|COMPOSITION TILE"),
            ("sheet_vinyl", r"SHEET VINYL|LINOLEUM|\bSV\b|\bSV-"), ("porcelain_tile", r"PORCELAIN|CERAMIC|FLOOR TILE|\bPCT-|\bCT-|\b[CP]\.T\."),
            ("sealed_concrete", r"SEALED|CONCRETE|\bSC-|\bCONC\b"))
COLOURS = {c["key"]: c["color"] for c in rules.CONDITION_TYPES}
# The finishes a room's floor can be. Underlayment, floor prep and moisture work lie UNDER a floor and are not one.
FLOOR_KEYS = ("floor", "porcelain_tile", "carpet_tile", "lvt", "vct", "sheet_vinyl", "sealed_concrete", "walk_off_mat")
NOT_A_FLOOR = ("underlayment", "floor_prep", "moisture_mitigation")


def condition_key(finish: str, legend: dict[str, str]) -> str:
    code = re.sub(r"\s+", "", finish.upper())
    for text in (legend.get(code, ""), finish):
        for key, pattern in BY_WORDS:
            if text and re.search(pattern, text.upper()):
                return key
    return "floor"


SMALLEST_RESTROOM_SF = 30  # smaller is a pocket between fixtures or partitions, not the room
# Codes that name a floor when the legend does not describe them.
FLOOR_CODE = re.compile(r"^(?:CPT|CON|CONC|RF|LVT|LVP|VCT|SV|WD|FL|FT|PCT|SC|WOM)-?\d+[A-Z]?$")
FLOOR_WORDS = re.compile(r"FLOOR|CARPET|CONCRETE|RESILIENT|VINYL|PLANK|RUBBER FLOOR|TERRAZZO|WALK[- ]?OFF|EPOXY")
NOT_FLOOR_WORDS = re.compile(r"WALL|BASE\b|PAINT|CEILING|COUNTER|ACCENT|TRANSITION|GROUT")
UNLESS_NOTED = re.compile(r"FLOOR(?:ING|S| FINISH(?:ES)?)?\s+(?:TO BE|SHALL BE|IS|ARE)\s+([A-Z]{1,5}-?\d+[A-Z]?)\b"
                          r"[^.]{0,40}?UNLESS")


def _floor_code(text: str, legend: dict[str, str]) -> str:
    """The floor code a word on the plan stands for, or "" when it is not one."""
    code = re.sub(r"\s+", "", text.upper())
    meaning = legend.get(code, "").upper()
    if meaning:
        return code if FLOOR_WORDS.search(meaning) and not NOT_FLOOR_WORDS.search(meaning) else (
            code if FLOOR_CODE.match(code) and not NOT_FLOOR_WORDS.search(meaning) else "")
    return code if FLOOR_CODE.match(code) else ""


def _split_off(m, code: str, page, dpi: float, ppf: float, codes: list):
    """Cut the part of this room that `code` is written in out as its own piece, when a finish line closes it off."""
    room, outline = m.room, _shape(m.room.points)
    for other, point in codes:
        if other != code or not outline.contains(Point(point)):
            continue
        found = split_area(page, dpi, ppf, room.points, point)
        if not found:
            continue
        rest, part, line = found
        if any(c == m.floor and _shape(part).contains(Point(at)) for c, at in codes):
            continue  # the area holds the room's own code too: that line does not separate the two floors
        base_note = (f"{line:.0f} LF of this outline is a finish line, not a wall: no base there. "
                     f"A transition strip of {line:.0f} LF belongs on it.")

        def measured(points, **changes):
            area = _shape(points).area / ppf ** 2
            around = sum(math.dist(points[i - 1], points[i]) for i in range(len(points))) / ppf
            return replace(room, points=points, area_sf=round(area, 1), perimeter_lf=round(around, 1), **changes)

        piece = replace(m, room=measured(part, name=f"{room.name} ({code} area)".strip(), door_count=0,
                                         door_width_lf=min(line, _shape(part).length / ppf), flags=[]),
                        floor=code, floor_source="plan",
                        flags=[f"Cut out of {room.name or 'a larger area'} along the finish line around {code}. "
                               "Check the outline.", base_note])
        m.room = measured(rest, door_width_lf=round(room.door_width_lf + line, 1))
        m.flags.append(f"The {code} area was cut out of this outline. " + base_note)
        return piece
    return None


def tag_rooms(rooms: list, page, dpi: float, legend: dict[str, str], ppf: float = 0.0) -> None:
    """Finish plans often print only a material code inside each room, with "all flooring to be X unless noted
    otherwise" for the rest. Sets what each proposed room says about its own floor."""
    lines = page_lines(page, dpi)
    codes = []
    for line in lines:
        code = _floor_code(line["text"], legend)
        if code:
            x0, y0, x1, y1 = line["box"]
            codes.append((code, ((x0 + x1) / 2, (y0 + y1) / 2)))
    note = UNLESS_NOTED.search(" ".join(line["text"] for line in lines).upper())
    parts = []
    for m in rooms:
        room = m.room
        outline = _shape(room.points)
        inside = sorted({code for code, point in codes if outline.contains(Point(point))})
        if m.floor_source == "plan":
            # The schedule or the room's own tag already said; another floor code of the same series written inside
            # means part of this outline takes a different floor (an open area split by a finish line, not a wall).
            others = [c for c in inside if c != m.floor and "-" in c and c.split("-")[0] == m.floor.split("-")[0]]
            left = []
            for code in others:
                piece = _split_off(m, code, page, dpi, ppf, codes) if ppf else None
                if piece:
                    parts.append(piece)
                else:
                    left.append(code)
            others = left
            if others:
                m.flags.append(f"{', '.join(others)} is also written inside this outline: part of it takes another "
                               "floor. Adjust the outline or split it.")
            continue
        if len(inside) == 1:
            m.floor, m.floor_source = inside[0], "plan"
        elif inside:
            m.flags.append(f"Several floor finishes are tagged in this outline ({', '.join(inside)}): split it by hand.")
            continue
        elif note:
            m.floor, m.floor_source = note[1], "plan"
            m.flags.append(f"From the note on the plan: all flooring {note[1]} unless noted otherwise.")
        else:
            continue
        m.flags[:] = [f for f in m.flags if not f.startswith(("No floor finish", "This room is not in the finish",
                                                              "No finish schedule"))]
        m.confidence = round(room.confidence * 0.85, 2)
    rooms.extend(parts)


def _plan(db: Session, sheet: Sheet) -> PlanFile:
    plan = db.get(PlanFile, sheet.file_id)
    if plan is None:
        raise HTTPException(409, "The original PDF of this sheet is not available.")
    return plan


def read_set(db: Session, org_id: str, project_id: str, plan: PlanFile, document, user_id: str,
             use_ai: bool, refresh: bool, read_already: int | None = None) -> dict:
    """What the whole PDF says about finishes. Kept in one ai_runs row per PDF."""
    kept = (db.query(AiRun).filter(AiRun.file_id == plan.id, AiRun.kind == SET_KIND, AiRun.status == "done")
            .order_by(AiRun.created_at.desc()).first())
    if (kept and not refresh and (kept.result or {}).get("ocr") and not (kept.result or {}).get("ai_failed")
            and (kept.result or {}).get("used_ai_allowed", False) >= use_ai):
        return kept.result
    pages = find_pages(document)
    legend: dict[str, str] = {}
    rows: list[ScheduleRow] = []
    warnings: list[str] = []
    paid = 0
    failed = False

    def capped_ask(*args):
        nonlocal paid
        if paid >= MAX_AI_PAGES:
            raise AIError("Only two schedule pages of a set are read by AI.")
        paid += 1
        return ai.ask_ai(*args)

    for info in (p for p in pages if FINISH_SCHEDULE in p.kinds):
        page = document[info.page_index]
        found = read_schedule(page)  # free first
        if not found.rows and use_ai and paid < MAX_AI_PAGES:
            try:
                with budget.company_lock(db, org_id):
                    ai.check_budget(db, org_id)
                    db.commit()  # no transaction is held while the provider answers
                    read = read_schedule(page, ask_ai=capped_ask)
                    ai.record_usage(db, project_id, read.usage, file_id=plan.id, user_id=user_id)
                read.legend = {**found.legend, **read.legend}
                found = read
            except AIError as exc:
                failed = True
                warnings.append(f"Page {info.page_index + 1}: the schedule was not read by AI. {exc}")
        legend.update(found.legend)
        rows += found.rows
        warnings += [f"Page {info.page_index + 1}: {w}" for w in found.warnings]
    images = {s.page_index: (s.image_path, s.dpi) for s in db.query(Sheet).filter(Sheet.file_id == plan.id)}
    for info in (p for p in pages if FINISH_PLAN in p.kinds):
        if info.page_index != read_already and info.page_index in images:  # the finish plans are always OCR read too
            note = add_ocr_text(document[info.page_index], *images[info.page_index])[1]
            warnings += [f"Page {info.page_index + 1}: {note}"] if note else []
        tags = read_room_tags(document[info.page_index], legend)
        legend.update({k: v for k, v in tags.legend.items() if k not in legend})
        rows += tags.rows
        warnings += [f"Page {info.page_index + 1}: {w}" for w in tags.warnings]
    result = {"pages": [{"page": p.page_index + 1, "kinds": list(p.kinds), "title": p.title} for p in pages],
              "legend": legend, "rows": [asdict(r) for r in rows], "warnings": warnings, "used_ai_allowed": use_ai,
              "ai_failed": failed, "ocr": True}
    db.add(AiRun(project_id=project_id, file_id=plan.id, kind=SET_KIND, trade=TRADE, status="done", result=result,
                 cost_usd=0.0, created_by=user_id))
    db.commit()
    return result


def _rows(whole: dict, here: ScheduleResult) -> list[ScheduleRow]:
    """The tags on this very sheet win over what other sheets say of a room of the same number and name."""
    mine = {(r.room_number, r.room_name) for r in here.rows}
    return here.rows + [ScheduleRow(**r) for r in whole["rows"] if (r["room_number"], r["room_name"]) not in mine]


def _zoom_check(db: Session, org_id: str, sheet: Sheet, user_id: str, page, rooms: list[dict], progress) -> dict:
    """Have the model look closely at each outline. It can only doubt a room, never measure one or raise it."""
    try:
        with budget.company_lock(db, org_id):
            ai.check_budget(db, org_id)
            db.commit()  # no transaction is held while the provider answers
            done = review_rooms(page, sheet.dpi, rooms, lambda *a: ai.ask_ai(*a), progress)
            ai.record_usage(db, sheet.project_id, done["usage"], file_id=sheet.file_id, sheet_id=sheet.id,
                            user_id=user_id)
    except AIError as exc:
        return {"checked": 0, "doubted": 0, "warnings": [f"The zoomed check did not run. {exc}"]}
    return done


def analyze(db: Session, org_id: str, sheet: Sheet, user_id: str, use_ai: bool = True, refresh: bool = False,
            progress=lambda done, total, step: None) -> dict:
    """Rooms of this sheet with their finishes, for the estimator to check. Changes nothing in the takeoff."""
    if not (sheet.scale_verified and sheet.pixels_per_foot):
        raise HTTPException(409, "Verify this sheet's scale first: every area and length depends on it.")
    plan = _plan(db, sheet)
    try:
        with fitz.open(plan.path) as document:
            page = document[sheet.page_index]
            progress(0, 0, "Reading the text on this plan (OCR)")
            ocr_note = add_ocr_text(page, sheet.image_path, sheet.dpi)[1]  # into the open copy only, never saved
            progress(0, 0, "Reading the finish schedule and the legend")
            whole = read_set(db, org_id, sheet.project_id, plan, document, user_id, use_ai, refresh, sheet.page_index)
            progress(0, 0, "Tracing the rooms")
            found = find_rooms(page, sheet.dpi, sheet.pixels_per_foot)
            here = read_room_tags(page, whole["legend"])
            legend = {**whole["legend"], **here.legend}
            matched = match_rooms(found.rooms, ScheduleResult(
                rows=_rows(whole, here), legend=legend))
            tag_rooms(matched, page, sheet.dpi, legend, sheet.pixels_per_foot)
            scheduled = len(_rows(whole, here))
            rooms = _proposals(matched, legend)
            checked = (_zoom_check(db, org_id, sheet, user_id, page, rooms, progress) if use_ai and rooms
                       else {"checked": 0, "doubted": 0, "warnings": []})
    except (OSError, RuntimeError, IndexError) as exc:
        log.exception("Flooring could not read sheet %s", sheet.id)
        raise HTTPException(409, "The PDF page of this sheet could not be read.") from exc

    missed = [ocr_note] if ocr_note else []
    if scheduled and matched and not any(m.floor_source == "plan" for m in matched):
        missed.append("A finish schedule was read, but none of these rooms could be matched to it: check the names.")
    return {"rooms": rooms, "unplaced_labels": sorted(set(found.unplaced_labels)),
            "warnings": missed + found.warnings + whole["warnings"] + here.warnings + checked["warnings"],
            "scheduled_rooms": scheduled, "finish_pages": whole["pages"],
            "checked_rooms": checked["checked"], "doubted_rooms": checked["doubted"]}


def _proposals(matched: list, legend: dict) -> list[dict]:
    """The matched rooms as the screen is given them."""
    for m in matched:
        if m.kind == "restroom" and m.room.area_sf < SMALLEST_RESTROOM_SF:
            m.confidence = min(m.confidence, 0.3)
            m.flags.append("Very small for a restroom: the outline is probably only part of the room.")
    rooms = []
    for index, m in enumerate(matched):
        r = m.room
        rooms.append({
            "index": index, "number": r.number, "name": r.name, "kind": m.kind, "points": r.points,
            "area_sf": round(r.area_sf, 1), "perimeter_lf": round(r.perimeter_lf, 1),
            "door_width_lf": round(r.door_width_lf, 1), "door_count": r.door_count,
            "floor": m.floor[:120], "floor_text": legend.get(re.sub(r"\s+", "", m.floor.upper()), "")[:400],
            "floor_key": condition_key(m.floor, legend) if m.floor else "", "floor_source": m.floor_source,
            "base": m.base[:120], "base_source": m.base_source, "wall": m.wall, "confidence": m.confidence, "flags": m.flags,
        })
    return rooms


def _shape(points: list) -> Polygon:
    shape = Polygon(points)
    return shape if shape.is_valid else shape.buffer(0)


def _same(room: Polygon, other: Polygon) -> bool:
    """Whether `other` already covers most of this room. L and U shaped rooms make a centre point useless."""
    return room.area > 0 and room.intersection(other).area > 0.5 * room.area


def _condition(db: Session, project_id: str, known: list[Classification], key: str, name: str, kind: str,
               height_ft: float | None = None) -> Classification:
    for c in known:
        if c.tag == key and c.name == name and c.kind == kind:
            return c
    made = Classification(project_id=project_id, trade=TRADE, tag=key, name=name[:200], kind=kind,
                          color=COLOURS.get(key, "#16a34a"), waste_pct=WASTE_PCT.get(key, 0), layers=0,
                          **({"height_ft": height_ft} if height_ft else {}))
    db.add(made)
    db.flush()
    known.append(made)
    return made


def apply(db: Session, sheet: Sheet, rooms: list, tile_height_ft: float | None, user_id: str) -> dict:
    """Make the takeoff pieces of the rooms the estimator accepted: the floor, the wall base (door openings taken off)
    and, for a restroom when a tile height was picked, the wall tile. A room that already has a floor is skipped."""
    if not (sheet.scale_verified and sheet.pixels_per_foot):
        raise HTTPException(409, "Verify this sheet's scale first.")
    known = trade_scope.conditions_of(
        db.query(Classification).filter(Classification.project_id == sheet.project_id), TRADE).all()
    by_id = {c.id: c for c in known}
    # What is already on the plan, by what it is: a floor, or an automatic base or wall tile run.
    have: dict[str, list] = {"floor": [], "wall_base": [], "wall_tile": []}
    for item in db.query(TakeoffItem).filter(TakeoffItem.sheet_id == sheet.id, TakeoffItem.deleted_at.is_(None)):
        c = by_id.get(item.classification_id)
        if c is None or len(item.points) < 3:
            continue
        if c.kind == "area" and c.tag not in NOT_A_FLOOR:
            have["floor"].append(_shape(item.points))
        elif c.tag in have and (item.evidence or {}).get("source") == AUTO:
            have[c.tag].append(_shape(item.points))
    made, skipped = [], 0
    for room in rooms:
        points = [[float(x), float(y)] for x, y in room.points]
        shape = _shape(points)
        if shape.area < 1:
            raise HTTPException(422, f"The outline of {room.name or 'a room'} encloses no area.")
        label = " ".join(x for x in (room.number, room.name) if x)
        kind = room_kind(room.name)  # decided here, never taken from the browser
        ring = points + [points[0]]
        wanted = []
        if room.floor_key in FLOOR_KEYS:
            wanted.append("floor")
        if room.base:  # for a restroom, only one the drawings specify reaches here
            wanted.append("wall_base")
        if kind == "restroom" and tile_height_ft:
            wanted.append("wall_tile")
        wanted = [w for w in wanted if not any(_same(shape, other) for other in have[w])]
        if not wanted:
            skipped += 1
            continue

        def piece(condition, item_kind, pts):
            quantity = compute_quantity(item_kind, pts, sheet.pixels_per_foot)
            note = {"source": AUTO, "room": label}
            if item_kind == "linear":
                # The doorways come off only while this is still the outline they were measured on (export._net).
                note.update(door_width_ft=room.door_width_lf, outline=pts, outline_ft=quantity)
            item = TakeoffItem(sheet_id=sheet.id, classification_id=condition.id, kind=item_kind, points=pts,
                               quantity=quantity, created_by=user_id, evidence=note)
            db.add(item)
            made.append(item)

        if "floor" in wanted:
            # "TL-1 FLOOR TILE": the code as drawn, and what the legend calls it.
            called = " ".join(x for x in (room.floor, room.floor_text.split(",")[0].strip()) if x) or "Floor finish"
            piece(_condition(db, sheet.project_id, known, room.floor_key, called, "area"), "area", points)
        if "wall_base" in wanted:
            piece(_condition(db, sheet.project_id, known, "wall_base", f"Wall base {room.base}", "linear"),
                  "linear", ring)
        if "wall_tile" in wanted:
            piece(_condition(db, sheet.project_id, known, "wall_tile", f"Wall tile {tile_height_ft:.2f} ft", "linear",
                             tile_height_ft), "linear", ring)
        for w in wanted:
            have[w].append(shape)
    db.commit()
    return {"items": made, "skipped": skipped}
