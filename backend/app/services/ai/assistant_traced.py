"""Evidence about the walls the estimator traced, for the QTO Assistant.

The estimator traces walls on the floor plans, picks each wall's legend type and sets what goes on each side. The app
counts length, area and materials from the traced length and the floor's saved height. This module writes that saved
state as one evidence block. Every number is computed here, because the assistant may only repeat numbers that appear
in its evidence and never calculates its own.
"""

import re
from collections import defaultdict

from sqlalchemy.orm import Session

from app.models import Classification, Sheet, TakeoffItem
from app.services.takeoff.materials import second_face, summarize, valid_parts

# Words that show a question is about the traced walls, so their block goes first.
TRACE_WORDS = re.compile(
    r"trac|measur|length|area|board|sheets?|stud|track|screw|tape|mud|quantit|total|material|layer|side|"
    r"run|how much|how many|height|sq ?ft|linear|feet|foot|takeoff|estimate|drywall|gwb|gypsum", re.I)
ASKS_ABOUT_TRACING = re.compile(r"trac(?:e|ed|ing)|takeoff|take-off|estimator|drawn|drew", re.I)
TRACED_CAP = 3600


def _num(value: float, digits: int = 1) -> str:
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def feet_inches(value: float) -> str:
    inches = round(value * 12)
    return f"{inches // 12}'-{inches % 12}\""


def _label(sheet: Sheet) -> str:
    return f"{sheet.number or 'page ' + str(sheet.page_index + 1)} ({sheet.title})" if sheet.title else (sheet.number or f"page {sheet.page_index + 1}")


def traced_evidence(db: Session, project_id: str, question_text: str = "") -> dict | None:
    """One evidence block describing every traced wall of the project, or None when nothing is traced and the
    question is not about tracing."""
    classes = [c for c in db.query(Classification).filter(Classification.project_id == project_id,
                                                          Classification.kind == "linear") if c.tag]
    items = (db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None), TakeoffItem.kind == "linear").all())
    sheets = {s.id: s for s in db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))}
    heights = {sid: s.wall_height_ft for sid, s in sheets.items()}
    ppf = {sid: s.pixels_per_foot for sid, s in sheets.items()}
    asked = bool(TRACE_WORDS.search(question_text))
    saved = sorted((s for s in sheets.values() if s.wall_height_ft), key=lambda s: (s.file_id, s.page_index))

    header = ("Traced walls: the estimator traced these walls on the floor plans in this app and chose each wall's legend "
              "type. Length, wall area and materials were counted by the app from the traced length and the floor's saved "
              "wall height. These are different from the tag marks the app detected on the plans. Doors and windows are "
              "not deducted.")
    heights_line = ("Saved wall height per floor: " + "; ".join(
        f"{_label(s)}: {_num(s.wall_height_ft, 2)} ft ({feet_inches(s.wall_height_ft)})" for s in saved[:30]) + "."
        if saved else "No wall height has been saved for any floor yet.")
    if not items:
        if not ASKS_ABOUT_TRACING.search(question_text):
            return None
        text = f"{header} No wall has been traced yet. {heights_line}"
        return _block(text, None)

    result = summarize(classes, items, {}, ppf, heights)
    by_id = {c.id: c for c in classes}
    ids = {i.id for i in items}
    parts = [header, heights_line]
    traced_sheets: dict[str, int] = defaultdict(int)
    for row in result["rows"]:
        if not row["item_count"]:
            continue
        cond = by_id[row["classification_id"]]
        mine = [i for i in items if i.classification_id == cond.id and not second_face(i, ids)]
        floors: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
        for i in mine:
            floors[i.sheet_id][0] += 1
            floors[i.sheet_id][1] += i.quantity or 0.0
            traced_sheets[i.sheet_id] += 1
        where = "; ".join(f"{_label(sheets[sid])}: {count} {'run' if count == 1 else 'runs'}, {_num(feet)} ft"
                          for sid, (count, feet) in sorted(floors.items(), key=lambda kv: sheets[kv[0]].page_index))
        line = [f"Wall type {cond.tag}: {row['item_count']} traced {'run' if row['item_count'] == 1 else 'runs'}, "
                f"{_num(row['quantity'])} ft in all, {_num(row['wall_sqft'], 0)} sq ft of wall"]
        # Each wall's own height: where it goes (to the floor above, to the deck, to the ceiling) and how many runs. A wall
        # split into parts reports its area-weighted height and each part, so the assistant repeats printed numbers.
        kinds: dict[str, int] = defaultdict(int)
        for i in mine:
            ev = i.evidence or {}
            split = valid_parts(ev)
            if split:
                weighted = sum(p["share"] * p["height_ft"] for p in split)
                each = " + ".join(f"{_num((i.quantity or 0.0) * p['share'])} ft at {_num(p['height_ft'], 2)} ft"
                                  + (f" ({p['height_label']})" if p["height_label"] else "") for p in split)
                kinds[f"{_num(weighted, 2)} ft area-weighted, in {len(split)} parts: {each}"] += 1
                continue
            feet = ev.get("height_ft") or row["height_ft"]
            name = ev.get("height_label") or ""
            if feet:
                kinds[f"{_num(float(feet), 2)} ft" + (f" ({name})" if name else "")] += 1
        if kinds:
            line.append("Wall heights: " + "; ".join(f"{text} on {n} {'run' if n == 1 else 'runs'}"
                                                       for text, n in kinds.items()))
        line[-1] += "."
        for variant in _measured(db, project_id, cond.tag)[:1]:
            line.append(f"Measured height, not printed: {_num(variant['height_ft'], 2)} ft "
                        f"({feet_inches(variant['height_ft'])}) measured by the system from the section on sheet "
                        f"{variant.get('sheet') or '-'}; the estimator must check it on the floor plan.")
        line.append(f"By floor: {where}.")
        undecided = cond.is_drywall is None and not cond.build and not any((i.evidence or {}).get("build") for i in mine)
        if row["board_applies"]:
            sides = "; ".join(
                f"{d['side']}: {d['material'] or 'board (material not chosen)'}, {d['layers']} "
                f"{'layer' if d['layers'] == 1 else 'layers'}, {_num(d['sqft'], 0)} sq ft of board" for d in row["sides_detail"])
            line.append(f"Board per side: {sides}." if sides else "")
            line.append(f"Materials counted: {_num(row['board_sqft'], 0)} sq ft of board, {row['board_sheets']} sheets "
                        f"({row['board_size']} ft), {row['studs']} studs, {_num(row['track_lf'])} ft track, "
                        f"{row['screws']} screws, {_num(row['tape_lf'])} ft tape, {_num(row['mud_buckets'])} buckets of mud.")
        else:
            line.append("This is a concrete or masonry wall (or has no board): measured for length and area only, "
                        "no drywall board is counted.")
        if undecided:
            line.append("The estimator has not yet chosen the materials for this wall type, so its board is only an "
                        "assumption from the legend (not confirmed).")
        if any((i.evidence or {}).get("face") for i in mine):
            line.append("Some runs are double-traced: each face has its own material, and the wall is counted once.")
        parts.append(" ".join(p for p in line if p))
    totals = result["totals"]
    traced = [row for row in result["rows"] if row["item_count"]]
    runs = sum(row["item_count"] for row in traced)
    # The overall counts are printed too, so "how many walls are traced and how long" is answered from this text.
    parts.append(f"All traced walls together: {runs} traced {'wall' if runs == 1 else 'walls'} of "
                 f"{len(traced)} wall {'type' if len(traced) == 1 else 'types'}, "
                 f"{_num(sum(row['quantity'] for row in traced))} ft in all, "
                 f"{_num(sum(row['wall_sqft'] for row in traced), 0)} sq ft of wall, "
                 f"{_num(totals['board_sqft'], 0)} sq ft of board, {totals['board_sheets']} sheets, "
                 f"{totals['studs']} studs, {_num(totals['track_lf'])} ft track.")
    text = " ".join(parts)
    primary = max(traced_sheets, key=lambda sid: traced_sheets[sid]) if traced_sheets else None
    return _block(text, sheets.get(primary) if primary else None, front=asked)


def _measured(db: Session, project_id: str, tag: str) -> list[dict]:
    """The wall type's saved heights that the system measured from a section (never printed ones)."""
    from app.services.ai import section_heights  # local: section_heights reads the assistant's retrieval module

    row = section_heights.project_answer(db, project_id, tag)
    return [v for v in (row.result.get("variants") or []) if v.get("method") == "measured"] if row else []


def measured_note(db: Session, project_id: str, tags: list[str]) -> str:
    """The line the app adds to an answer about a wall type whose height was measured from the section. Copied by the
    app, never written by the model, so the estimator always sees where the number came from and is told to check it."""
    lines = []
    for tag in dict.fromkeys(tags):
        for variant in _measured(db, project_id, tag)[:1]:
            lines.append(f"Wall type {tag}: the height of {_num(variant['height_ft'], 2)} ft ({feet_inches(variant['height_ft'])}) "
                         f"was measured by the system from the section on sheet {variant.get('sheet') or '-'}, because no "
                         "height is printed for it. Check it yourself on the floor plan.")
    return "\n".join(lines[:3])


def _block(text: str, sheet: Sheet | None, front: bool = True) -> dict:
    return {"kind": "traced_walls", "text": text[:TRACED_CAP], "sheet_id": sheet.id if sheet else None,
            "file_id": sheet.file_id if sheet else None, "page_number": sheet.page_index + 1 if sheet else None,
            "sheet_number": (sheet.number or "") if sheet else "", "title": (sheet.title or "") if sheet else "",
            "box": None, "front": front}
