"""Evidence about the walls the estimator traced, for the QTO Assistant.

The estimator traces walls on the floor plans, picks each wall's legend type and sets what goes on each side. The app
counts length, area and materials from the traced length and the floor's saved height. This module writes that saved
state as one evidence block. Every number is computed here, because the assistant may only repeat numbers that appear
in its evidence and never calculates its own.
"""

import re
from collections import defaultdict

from sqlalchemy.orm import Session

from app.services.units import feet_inches
from app.models import Classification, Project, Sheet, TakeoffItem
from app.core import trade_scope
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




def _label(sheet: Sheet) -> str:
    return f"{sheet.number or 'page ' + str(sheet.page_index + 1)} ({sheet.title})" if sheet.title else (sheet.number or f"page {sheet.page_index + 1}")


def traced_evidence(db: Session, project_id: str, question_text: str = "") -> dict | None:
    """One evidence block describing every traced wall of the project, or None when nothing is traced and the
    question is not about tracing."""
    classes = [c for c in db.query(Classification).filter(Classification.project_id == project_id,
                                                          Classification.kind == "linear",
                                                          Classification.trade == "drywall") if c.tag]
    items = (trade_scope.items_of(db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None), TakeoffItem.kind == "linear")).all())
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

    project = db.get(Project, project_id)
    result = summarize(classes, items, (project.settings or {}) if project else {}, ppf, heights)
    by_id = {c.id: c for c in classes}
    ids = {i.id for i in items}
    parts = [header, heights_line]
    subjects = {}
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
            for group in row.get("material_variants", []):
                names = "; ".join(f"{face['name']} {face['material'] or 'unspecified board'} "
                                  f"x {face['layers']} layers" for face in group["faces"])
                line.append(f"Material group: {group['item_count']} walls, {names}, {group['wall_sqft']} sq ft of wall.")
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
        subjects[cond.tag] = parts[-1]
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
    return {**_block(text, sheets.get(primary) if primary else None, front=asked), "subjects": subjects}


def _measured(db: Session, project_id: str, tag: str) -> list[dict]:
    """The wall type's saved heights that the system measured from a section (never printed ones)."""
    from app.services.ai import section_heights  # local: section_heights reads the assistant's retrieval module

    row = section_heights.project_answer(db, project_id, tag)
    return [v for v in (row.result.get("variants") or []) if v.get("method") == "measured"] if row else []


def _printed_too(db: Session, project_id: str, tag: str) -> bool:
    from app.services.ai import section_heights

    row = section_heights.project_answer(db, project_id, tag)
    return bool(row) and any(v.get("method") != "measured" for v in row.result.get("variants") or [])


def measured_note(db: Session, project_id: str, tags: list[str]) -> str:
    """The line the app adds to an answer about a wall type whose height was measured from the section. Copied by the
    app, never written by the model, so the estimator always sees where the number came from and is told to check it."""
    lines = []
    for tag in dict.fromkeys(tags):
        for variant in _measured(db, project_id, tag)[:1]:
            why = ("on request; the drawings also print other heights for it" if _printed_too(db, project_id, tag)
                   else "because no height is printed for it")
            lines.append(f"Wall type {tag}: the height of {_num(variant['height_ft'], 2)} ft ({feet_inches(variant['height_ft'])}) "
                         f"was measured by the system from the section on sheet {variant.get('sheet') or '-'}, {why}. "
                         "Check it yourself on the floor plan.")
    return "\n".join(lines[:3])


# A height printed in a legend row: "4'-0\" HIGH", "9'-0\" HT", "8'-0\" tall". Read from the printed words only.
LEGEND_HEIGHT = re.compile(r"(?<![0-9])(\d{1,2})\s*['′]\s*-?\s*(?:(\d{1,2})\s*(?:\"|in\b)?)?\s*(?:high|ht\b|tall)",
                           re.I)
MEASURE_ITEMS = 50  # traced runs whose height a measured value would be saved to (the estimator picks, the app saves)


def legend_height(text: str | None) -> float | None:
    """The height a legend row prints for its wall type, in feet, or None when it prints none."""
    found = LEGEND_HEIGHT.search(text or "")
    if not found:
        return None
    feet = int(found.group(1)) + (int(found.group(2) or 0) / 12)
    return feet if 3 <= feet <= 60 else None


def split_sentence(tag: str, lengths: dict[float, float]) -> str | None:
    """The saved split of a traced wall type, in words: "Traced walls (A3): 10 ft and 8 ft, half each."."""
    if len(lengths) < 2:
        return None
    total = sum(lengths.values()) or 1.0
    heights = [f"{_num(h, 2)} ft" for h in sorted(lengths, reverse=True)]
    names = heights[0] if len(heights) == 1 else f"{', '.join(heights[:-1])} and {heights[-1]}"
    shares = [lengths[h] / total for h in sorted(lengths, reverse=True)]
    if len(shares) == 2 and all(abs(share - 0.5) < 0.01 for share in shares):
        tail = "half each"
    else:
        tail = ", ".join(f"{share * 100:.0f}% at {_num(h, 2)} ft" for share, h in zip(shares, sorted(lengths, reverse=True)))
    return f"Traced walls ({tag}): {names}, {tail}."


def _option(label: str, feet: float, source: str, method: str, sheet: str | None, page: int | None, tag: str,
            **extra) -> dict:
    return {"label": label, "height_ft": round(float(feet), 3), "source": source, "sheet": sheet or None, "page": page,
            "method": method, "tag": tag, **extra}


def wall_type_heights(db: Session, context, project_id: str, tag: str, wall_heights: dict[str, float | None]) -> dict:
    """What the saved context holds for one wall type, with no model call:
    - the height its legend row prints (source "legend"),
    - the heights the sections gave it, printed, computed or measured and saved (source "section"),
    - the heights its traced runs were given, and the split when the runs are split (source "traced").
    `options` carries the numbers, `split` the sentence the answer must keep, `item_ids` the traced runs."""
    from app.models import Classification, TakeoffItem
    from app.services.ai import assistant_retrieval as retrieval
    from app.services.ai import section_heights
    from app.services.ai.wall_pipeline_providers import tag_key
    from app.services.takeoff.materials import second_face, valid_parts

    key = tag_key(tag)
    options: list[dict] = []
    entry = next((e for e in retrieval._catalog(db, project_id, None) if tag_key(e["tag"]) == key), None)
    feet = legend_height((entry or {}).get("description"))
    if entry and feet:
        sheet = db.get(Sheet, entry["sheet_id"]) if entry.get("sheet_id") else None
        options.append(_option(f"{tag}: legend text prints {feet_inches(feet)} high", feet, "legend", "printed",
                               sheet.number if sheet else None, entry.get("page_number"), tag))
    row = section_heights.project_answer(db, project_id, tag)
    for variant in (row.result.get("variants") or []) if row else []:
        if isinstance(variant.get("height_ft"), (int, float)) and variant.get("method"):
            options.append(_option(f"{tag}: {variant.get('label') or 'height from the sections'}", variant["height_ft"],
                                   "section", variant["method"], variant.get("sheet"), variant.get("page"), tag,
                                   note=variant.get("note") or ""))
    classes = [c for c in db.query(Classification).filter(Classification.project_id == project_id,
                                                          Classification.kind == "linear",
                                                          Classification.trade == "drywall")
               if c.tag and tag_key(c.tag) == key]
    items = (db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None),
                     TakeoffItem.kind == "linear", TakeoffItem.classification_id.in_([c.id for c in classes])).all()
             if classes else [])
    ids = {i.id for i in items}
    lengths: dict[float, float] = defaultdict(float)
    for item in items:
        if second_face(item, ids):
            continue  # the second face of a double-traced wall is the same wall
        length, ev = item.quantity or 0.0, item.evidence or {}
        split = valid_parts(ev)
        if split:
            for part in split:
                lengths[round(part["height_ft"], 2)] += length * part["share"]
        else:
            height = ev.get("height_ft") or wall_heights.get(item.sheet_id)
            if height:
                lengths[round(float(height), 2)] += length
    total = sum(lengths.values()) or 1.0
    for height in sorted(lengths):
        options.append(_option(f"{tag}: traced at {feet_inches(height)}", height, "traced", "traced", None, None, tag,
                               share=round(lengths[height] / total, 3)))
    return {"options": options, "split": split_sentence(tag, lengths),
            "item_ids": [i.id for i in items if not second_face(i, ids)][:MEASURE_ITEMS]}


SHORT_WALL_FT = 7.0  # a wall this low is a partial-height wall: the estimator may want it measured


def measure_reason(options: list[dict], asked: bool) -> str:
    """Why a measurement of this wall type is offered, or "" when one printed height settles it. Nothing is ever measured
    by itself: this only decides whether the button is shown."""
    if asked:
        return "You asked for a measurement."
    if not any(o["source"] in ("legend", "section") for o in options):
        return "No height is printed for this wall type."
    heights = {round(o["height_ft"], 2) for o in options}
    if len(heights) > 1:
        return f"This wall type has {len(heights)} different heights."
    if heights and min(heights) < SHORT_WALL_FT:
        return "This is a short wall."
    return ""


def _runs(db: Session, project_id: str, item_ids: list[str], sheet_heights: dict) -> list[dict]:
    """The traced walls a chosen height could be saved to, each with its floor, length and present height."""
    from app.models import TakeoffItem

    rows = {item.id: item for item in db.query(TakeoffItem).filter(TakeoffItem.id.in_(item_ids)).all()} if item_ids else {}
    sheets = {s.id: s for s in db.query(Sheet).filter(Sheet.project_id == project_id)}
    runs = []
    for item_id in item_ids:
        item = rows.get(item_id)
        if item is None:
            continue
        ev, sheet = item.evidence or {}, sheets.get(item.sheet_id)
        split = valid_parts(ev)
        height = ev.get("height_ft") or sheet_heights.get(item.sheet_id)
        now = (" + ".join(f"{p['share'] * 100:.0f}% at {feet_inches(p['height_ft'])}" for p in split) if split
               else feet_inches(float(height)) if height else "no height set")
        runs.append({"id": item.id, "sheet": (sheet.number or f"page {sheet.page_index + 1}") if sheet else "",
                     "length_ft": None if item.quantity is None else round(item.quantity, 1), "height": now,
                     "split": bool(split)})
    return runs


def _plan_sheet_id(db: Session, project_id: str, tag: str, sheet_id: str | None, runs: list[dict],
                   item_ids: list[str]) -> str | None:
    """The floor plan a measurement starts from (its section marks are followed): the open sheet when this wall type is
    traced or marked on it, else the floor with most of its traced runs or marks, else the open or first sheet."""
    from collections import Counter

    from app.models import TakeoffItem, WallInstance
    from app.services.ai.wall_pipeline_providers import tag_key

    found: Counter = Counter()
    if item_ids:
        found.update(sid for (sid,) in db.query(TakeoffItem.sheet_id).filter(TakeoffItem.id.in_(item_ids)))
    marks = (db.query(WallInstance).join(Sheet, Sheet.id == WallInstance.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), WallInstance.review_status != "removed"))
    for mark in marks:
        chosen = (mark.review_type or mark.wall_type or {}).get("tag") or (mark.detection or {}).get("tag")
        if chosen and tag_key(str(chosen)) == tag_key(tag):
            found[mark.sheet_id] += 1
    if sheet_id in found:
        return sheet_id
    return found.most_common(1)[0][0] if found else sheet_id or _first_sheet_id(db, project_id)


def height_block(db: Session, context, project_id: str, question: str, tags: list[str], *, sheet_id: str | None,
                 editor: bool, asked: bool = False) -> dict:
    """The structured height answer: height_options (chips), measure_action (editor only: a wall type with no printed
    height, with several heights, a short wall, or one the user asked to measure) and the split sentence of a traced
    wall type. Every number is copied from the saved context."""
    from app.services.ai import assistant_retrieval as retrieval

    wall_heights = {s.id: s.wall_height_ft for s in db.query(Sheet).filter(Sheet.project_id == project_id,
                                                                          Sheet.archived_at.is_(None))}
    options: list[dict] = []
    splits: list[str] = []
    measure = None
    for tag in dict.fromkeys(tags):
        found = wall_type_heights(db, context, project_id, tag, wall_heights)
        options += found["options"]
        if found["split"]:
            splits.append(found["split"])
        reason = measure_reason(found["options"], asked) if editor and measure is None else ""
        if reason:
            runs = _runs(db, project_id, found["item_ids"], wall_heights)
            measure = {"tag": tag, "sheet_id": _plan_sheet_id(db, project_id, tag, sheet_id, runs, found["item_ids"]),
                       "item_ids": found["item_ids"], "reason": reason, "runs": runs}
    if _FLOOR_ASK.search(question) and retrieval._floor_key(question):
        for group in retrieval.floor_height_options(db, context, project_id, question):
            first = (group["sources"] or [{}])[0]
            method = "computed" if group["group"] == "computed" else "printed"
            options.append(_option(f"{group['group_label']}: {group['value']}", group["feet"], "drawing", method,
                                   first.get("sheet"), first.get("page"), "",
                                   from_level=group["from"], to_level=group["to"], room=group["room"],
                                   more_sources=[s for s in group["sources"][1:]]))
    return {"height_options": options, "measure_action": measure, "split_text": " ".join(splits) or None}


def _first_sheet_id(db: Session, project_id: str) -> str | None:
    sheet = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(
        Sheet.page_index, Sheet.id).first()
    return sheet.id if sheet else None


_FLOOR_ASK = re.compile(r"\b(?:heights?|tall|high|ceilings?|clg|decks?|floor[\s-]to[\s-]floor|storey|story)\b", re.I)


def _block(text: str, sheet: Sheet | None, front: bool = True) -> dict:
    return {"kind": "traced_walls", "text": text[:TRACED_CAP], "sheet_id": sheet.id if sheet else None,
            "file_id": sheet.file_id if sheet else None, "page_number": sheet.page_index + 1 if sheet else None,
            "sheet_number": (sheet.number or "") if sheet else "", "title": (sheet.title or "") if sheet else "",
            "box": None, "front": front}
