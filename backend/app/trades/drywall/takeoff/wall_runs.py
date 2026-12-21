"""Wall tracing by the estimator: pick a legend wall type and a colour, and the app keeps the running takeoff.

The estimator draws the wall (corner to corner). Everything else is the app's job: the length comes from the drawn
line and the sheet scale, the area from the floor's saved wall height, and the materials from the wall type's
legend (layers, sides, framing, and whether it takes board at all).
"""

import math
import re

from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import Classification, Sheet, TakeoffItem
from app.services.ai.wall_pipeline_providers import STUDS, tag_key, wall_category
from app.services.takeoff.materials import (item_height, legend_faces, second_face, side_status, summarize,
                                            valid_parts)

# Twelve colours the estimator chooses from. Green first: it is the colour of the tag marks on the plans.
PALETTE = ("#16a34a", "#2563eb", "#e11d48", "#ea580c", "#9333ea", "#0891b2",
           "#ca8a04", "#db2777", "#65a30d", "#0d9488", "#4f46e5", "#78716c")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
LAYERS = re.compile(r"\(?\b(one|two|three|[123])\)?\s+layers?\b", re.I)
ONE_SIDE = re.compile(r"\b(?:one|1)\s+side\b|\bone-sided\b", re.I)
LAYER_WORDS = {"one": 1, "two": 2, "three": 3, "1": 1, "2": 2, "3": 3}
NO_BOARD = ("masonry (CMU) wall", "concrete wall")
NEEDS_INPUT = "needs estimator input"  # the flag on a traced wall whose faces the PDF does not settle


# What a legend says about how high a wall type goes. Read only from the printed words; no phrase, no hint.
_UNDERSIDE = r"(?:(?:underside|bottom|u/s)\s+of\s+(?:the\s+)?)"
_DECK = re.compile(rf"\b(?:to|up\s+to|extend(?:s|ed|ing)?(?:\s+wall)?\s+to|through\s+to)\s+(?:the\s+)?"
                   rf"{_UNDERSIDE}?(?:(?:roof|floor|structural|structure)\s+)?(?:deck|structure|joists?|trusses)\b"
                   rf"|\b(?:to|up\s+to|extend(?:s|ed|ing)?(?:\s+wall)?\s+to)\s+(?:the\s+)?(?:roof|floor|slab)\s+above\b"
                   rf"|\b{_UNDERSIDE}(?:roof\s+|floor\s+|structural\s+)?(?:deck|structure|slab|framing|joists?|trusses|(?:roof|floor|slab)\s+above)\b"
                   r"|\bto\s+structure\s+above\b"
                   r"|\bfull[\s-]+(?:height|ht)\b|\bdeck\s+to\s+deck\b", re.I)
# "CERAMIC TILE FULL HEIGHT", "FULL HEIGHT GLASS": the height of a finish or a fitting, not of the wall.
_FINISH_HEIGHT = re.compile(r"\b(?:tile|wainscot|backsplash|mirrors?|casework|cabinets?|doors?|glass|glazing|storefront|frp)\b"
                            r"[\s,]+(?:to\s+|at\s+)?full[\s-]+(?:height|ht)\b"
                            r"|\bfull[\s-]+(?:height|ht)\s+(?:tile|wainscot|backsplash|mirrors?|casework|cabinets?|doors?|glass|"
                            r"glazing|storefront|frp)\b", re.I)
_PARTIAL = re.compile(r"\b\d{1,2}\s*(?:'|ft|feet)\s*-?\s*(?:\d{1,2}\s*(?:\"|in)?)?\s*(?:high|tall|ht)\b"
                      r"|\bhalf[\s-]+(?:height\s+)?wall\b|\bknee[\s-]+wall\b|\bpony\s+wall\b|\bpartial[\s-]+(?:height|ht)\b"
                      r"|\b(?:low|stub)[\s-]+wall\b", re.I)
_CEILING = re.compile(r"\b(?:to|up\s+to|extend(?:s|ed|ing)?(?:\s+wall)?\s+to)\s+(?:the\s+)?(?:finished\s+|suspended\s+)?ceiling\b"
                      r"|\babove\s+(?:the\s+)?(?:finished\s+|suspended\s+|acoustic(?:al)?\s+)?ceiling\b", re.I)


def height_hint(text: str | None) -> str | None:
    """What a wall type's legend says about its height: "deck" (to the deck or structure above, full height),
    "partial" (a stated low height such as 4'-0" high, a half or knee wall), "ceiling" (only when it says to the
    ceiling), or None when it says nothing. It only pre-selects a chip; the estimator still confirms."""
    text = _FINISH_HEIGHT.sub(" ", " ".join(str(text or "").split()))
    deck, partial = bool(_DECK.search(text)), bool(_PARTIAL.search(text))
    if deck and partial:
        return None  # "KNEE WALL ... EXTEND TO DECK": the legend says both, the estimator decides
    if deck:
        return "deck"
    if partial:
        return "partial"
    if _CEILING.search(text):
        return "ceiling"
    return None


def condition_defaults(entry: dict) -> dict:
    """Layers, sides, framing and drywall scope of a wall type, read only from what its legend prints."""
    text = " ".join(str(entry.get(key) or "") for key in ("description", "material", "assembly"))
    category = entry.get("category") or wall_category(text)
    layers = LAYERS.search(text)
    studs = bool(STUDS.search(text))
    if category in NO_BOARD:
        drywall, framing = False, False
    elif category and ("drywall" in category or category.startswith("mixed")):
        drywall, framing = True, studs or "steel-stud" in category
    elif category == "steel-stud framed wall":
        drywall, framing = None, True
    else:
        drywall, framing = None, True  # a rated partition whose construction is not printed: counted, flagged by None
    # The faces the legend gives board to decide one-sided or two-sided; only a legend that names no side at all
    # falls back to the usual partition (board on both faces).
    faces = legend_faces(entry.get("description")) or legend_faces(text)
    if faces:
        sides, layer_count = len(faces), max(face["layers"] for face in faces)
        if drywall is False:
            drywall = True  # a concrete or CMU wall the legend furs out with board on a named face
    else:
        if category and category.startswith("mixed"):
            # Concrete or CMU whose legend places no board on any face: a board named nearby ("5/8" TYPE X GWB"
            # printed as a hatch label beside the row) is not part of this wall. The estimator can still add board.
            drywall = False
        sides = 1 if ONE_SIDE.search(text) else 2
        layer_count = LAYER_WORDS[layers.group(1).lower()] if layers else 1
    return {"layers": layer_count, "sides": sides, "include_framing": framing, "is_drywall": drywall,
            "category": category}


def describe_faces(text: str | None) -> dict:
    """The legend's sides in words for the screen and the chatbot: one-sided, the same board on both faces, or a
    different board on each face (only then is the wall flagged "double sided")."""
    faces = legend_faces(text)
    if not faces:
        return {"kind": "unknown", "faces": [], "label": "Sides not printed in the legend (counted as both faces)"}
    words = [f"{face['layers']} layer{'s' if face['layers'] != 1 else ''} of {face['material']}" for face in faces]
    if len(faces) == 1:
        return {"kind": "one_side", "faces": faces, "label": f"One-sided: {words[0]} on one face"}
    if (faces[0]["material"], faces[0]["layers"]) == (faces[1]["material"], faces[1]["layers"]):
        return {"kind": "same_both", "faces": faces, "label": f"Two-sided, same board: {words[0]} on each face"}
    return {"kind": "different", "faces": faces,
            "label": f"Double sided, different boards: side A {words[0]}, side B {words[1]}"}


def mixed_without_board(category: str | None, text: str | None) -> bool:
    """A masonry or concrete wall with studs (furred out) whose legend names no board on any face: counted with no board
    (condition_defaults), so this is the one place the estimator must be told that the board is not in the PDF."""
    return bool(category) and str(category).startswith("mixed") and not legend_faces(text)


def find_condition(db: Session, project_id: str, tag: str) -> Classification | None:
    key = tag_key(tag)
    for condition in db.query(Classification).filter(Classification.project_id == project_id,
                                                     Classification.kind == "linear", Classification.trade == "drywall"):
        if tag_key(condition.tag or "") == key:
            return condition
    return None


def next_color(db: Session, project_id: str) -> str:
    used = {c.color.lower() for c in db.query(Classification).filter(Classification.project_id == project_id)}
    return next((color for color in PALETTE if color not in used), PALETTE[0])


def make_build(sides: list[dict], include_framing: bool, spacing_in: float) -> dict:
    """The stored shape of a build: what goes on each side of a wall, and whether it is framed."""
    return {"sides": [{"name": str(side.get("name") or f"Side {chr(65 + n)}")[:20],
                       "material": (str(side["material"]).strip()[:80] or None) if side.get("material") else None,
                       "layers": int(side.get("layers") or 0)} for n, side in enumerate(sides[:2])],
            "framing": {"include": bool(include_framing), "spacing_in": float(spacing_in)}}


def apply_build_to_condition(condition: Classification, build: dict, who: str, when: str) -> None:
    """A build chosen for the whole wall type: it also keeps the older fields (layers, sides, framing) in step."""
    covered = [side for side in build["sides"] if side["layers"] > 0]
    condition.build = build
    condition.sides = len(covered)
    condition.layers = max((side["layers"] for side in covered), default=0)
    condition.include_framing = build["framing"]["include"]
    condition.stud_spacing_in = build["framing"]["spacing_in"]
    condition.is_drywall = bool(covered)
    condition.drywall_proof = {**(condition.drywall_proof or {}), "manual": True, "by": who, "at": when}


def refresh_from_legend(condition: Classification, entry: dict, description: str) -> None:
    """The legend is read again (better, or from a corrected PDF): a wall type made from an earlier reading takes the new
    text, the drywall decision and the layers and sides the legend gives. Nothing the estimator chose is touched: a type
    with its own materials, one added by hand, or one whose drywall scope was decided by someone is left as it is.
    A wall type with no description at all (added before the legend was read) takes the legend's, so its walls get their
    materials. When sheets define the tag differently, a saved description is never replaced by another sheet's."""
    proof = condition.drywall_proof or {}
    empty = not (condition.notes or "").strip() and not proof.get("manual")
    if not description or condition.build is not None:
        return
    if not empty and (condition.source != "ai" or proof.get("source") != "wall legend" or entry.get("other_definitions")):
        return
    if " ".join((condition.notes or "").split()) == description[:2000]:
        return
    defaults = condition_defaults(entry)
    condition.notes = description[:2000]
    condition.name = f"{condition.tag} - {description[:80]}"[:200]
    condition.layers, condition.sides = defaults["layers"], defaults["sides"]
    condition.include_framing, condition.is_drywall = defaults["include_framing"], defaults["is_drywall"]
    condition.drywall_proof = {"source": "wall legend", "category": defaults["category"], "text": description[:300]}


def run_legend(entry: dict | None) -> dict | None:
    """For a tag the sheets define differently: the definition a traced wall is counted with, kept on the wall itself."""
    if not entry or not entry.get("other_definitions"):
        return None
    description = " ".join(str(entry.get("description") or "").split())
    if not description:
        return None
    defaults = condition_defaults(entry)
    return {"text": description[:2000], "own_sheet": bool(entry.get("own_sheet")),
            **{key: defaults[key] for key in ("layers", "sides", "include_framing", "is_drywall")}}


def attach_decision(condition: Classification, entry: dict) -> None:
    """A legend that names no side (or no thickness): an estimator's decision is asked of Gemini once and kept on the
    wall type with its reason. The quantities use it when it is sure; otherwise the estimator is asked."""
    from app.services.ai import wall_decision
    from app.services.takeoff.materials import has_board

    text = " ".join(str(condition.notes or "").split())
    proof = dict(condition.drywall_proof or {})
    if not text or not has_board(text) or legend_faces(text) is not None or proof.get("manual"):
        return
    if (proof.get("decision") or {}).get("for") == text:
        return  # already decided for this very text
    decision, _usage = wall_decision.decide(text, str(entry.get("notes") or entry.get("general_notes") or ""))
    if decision:
        proof["decision"] = {**decision, "for": text}
        condition.drywall_proof = proof
        if wall_decision.sure(decision):
            condition.sides = len(decision["faces"])


def ensure_condition(db: Session, project_id: str, entry: dict, color: str | None,
                     source: str = "ai") -> Classification:
    """The takeoff condition for a legend wall type: created once, with its colour remembered for the project."""
    tag = str(entry["tag"]).strip()
    condition = find_condition(db, project_id, tag)
    description = " ".join(str(entry.get("description") or "").split())
    if condition is not None:
        if color and color.lower() != condition.color.lower():
            condition.color = color
        refresh_from_legend(condition, entry, description)
        attach_decision(condition, entry)
        return condition
    defaults = condition_defaults(entry)
    condition = Classification(
        project_id=project_id, name=(f"{tag} - {description[:80]}" if description else tag)[:200], kind="linear",
        color=color or next_color(db, project_id), tag=tag[:30], notes=description[:2000], source=source,
        layers=defaults["layers"], sides=defaults["sides"], include_framing=defaults["include_framing"],
        is_drywall=defaults["is_drywall"],
        drywall_proof={"source": "wall legend", "category": defaults["category"], "text": description[:300]},
        sort_order=db.query(Classification).filter(Classification.project_id == project_id).count(),
    )
    db.add(condition)
    attach_decision(condition, entry)
    db.flush()
    return condition


NUMBERS = ("board_sqft", "board_sheets", "board_size", "studs", "track_lf", "screws", "tape_lf", "mud_buckets")


def _run(item, condition, here, project_settings, ppf, heights, height=None) -> dict:
    """One traced wall: its length, area, the materials counted for it alone, and (when it was double-traced) each face."""
    twin = next((x for x in here if (x.evidence or {}).get("twin_of") == item.id), None)
    own = summarize([condition], [item, *([twin] if twin else [])], project_settings, ppf, heights)["rows"][0]
    height = item_height(item, heights, condition)
    evidence = item.evidence or {}
    parts = [{**p, "length_ft": round(item.quantity * p["share"], 2)} for p in valid_parts(evidence)]
    label = f"{len(parts)} heights" if len({round(p["height_ft"], 2) for p in parts}) > 1 else evidence.get("height_label") or ""
    run = {"id": item.id, "length_ft": round(item.quantity, 2), "wall_sqft": round(item.quantity * height, 2),
           "height_ft": round(height, 2), "height_label": label, "parts": parts,
           "own_build": bool((item.evidence or {}).get("build")), "double": (item.evidence or {}).get("face") == "A",
           "board_applies": own["board_applies"], "sides_detail": own["sides_detail"], **{key: own[key] for key in NUMBERS}}
    run["input_needed"] = []
    if own["board_applies"]:
        status = side_status(item, condition)
        # A face with no printed material, or a board the legend does not place on a face, is asked of the estimator
        # (the popup offers the materials of this PDF first). The quantities keep the legend's reading meanwhile.
        if status["missing"]:
            run["input_needed"].append("a face has no material printed in the PDF")
        if status["unnamed"]:
            run["input_needed"].append("the PDF names no side for its board: say which faces take it")
        run["needs_material"] = bool(run["input_needed"])
        run["needs_double"] = status["differs"] and not run["double"]
    else:
        run["needs_material"] = run["needs_double"] = False
        category = (condition.drywall_proof or {}).get("category")
        if mixed_without_board(category, condition.notes):
            # Furred stud walls on a masonry wall: the legend prints no board, so none is counted. A furred stud face
            # usually takes board, so the estimator is asked (the popup adds it if so).
            run["input_needed"].append("masonry with studs: the PDF prints no board, so none is counted")
            run["needs_material"] = True
    legend = evidence.get("legend")
    if legend and not condition.build and not evidence.get("build"):
        run["input_needed"].append("the sheets define this tag differently: counted with "
                                   + ("this sheet's own legend" if legend.get("own_sheet") else "one of them, check which applies"))
    run["flag"] = NEEDS_INPUT if run["input_needed"] else None
    if run["double"] and twin is not None:
        run["twin_id"] = twin.id
    run["calc"] = _calc(run, condition, project_settings)
    return run


def _calc(run: dict, condition, project_settings: dict) -> list[dict]:
    """How each quantity of this wall is counted, in the words an estimator uses: the formula with the numbers."""
    from app.services.takeoff.materials import _setting

    length, height = run["length_ft"], run["height_ft"]
    layers = [f"{d['side']}: {d['material'] or 'board'} × {d['layers']} {'layer' if d['layers'] == 1 else 'layers'}"
              for d in run["sides_detail"]]
    if run.get("parts"):
        rows = [{"item": f"Wall area, part {n}", "formula": f"part {n}: {p['length_ft']:g} ft x {p['height_ft']:g} ft = "
                 f"{p['length_ft'] * p['height_ft']:g} sq ft" + (f" ({p['height_label']})" if p.get("height_label") else "")}
                for n, p in enumerate(run["parts"], 1)]
        rows.append({"item": "Wall area", "formula": f"{length:g} ft long in {len(run['parts'])} parts = {run['wall_sqft']:g} sq ft"})
    else:
        rows = [{"item": "Wall area", "formula": f"{length:g} ft long × {height:g} ft high = {run['wall_sqft']:g} sq ft"
                 + (f" ({run['height_label']})" if run.get("height_label") else "")}]
    if run["board_applies"] and run["board_sqft"]:
        rows.append({"item": "Board", "formula": "; ".join(layers) + f" → {run['board_sqft']:g} sq ft (wall area × layers, "
                     "per face; openings are not cut out)"})
        from app.services.takeoff.materials import sheet_groups
        groups = sheet_groups(condition, run["sides_detail"], project_settings)
        rows.append({"item": "Sheets", "formula": "; ".join(
            f"{g['material'] or 'Board'}: {g['sqft']:g} × (1 + {condition.waste_pct:g}% waste) ÷ {g['area']:g} sq ft per sheet ({g['size']} ft)" for g in groups)
            + f" = {run['board_sheets']} sheets, rounded up"})
    if run["studs"]:
        rows.append({"item": "Studs", "formula": f"{length:g} ft × 12 ÷ {condition.stud_spacing_in:g} in spacing, "
                     f"rounded up, + 1 closing stud = {run['studs']}"})
        rows.append({"item": "Track", "formula": f"2 × {length:g} ft (top and bottom) = {run['track_lf']:g} ft"})
    if run["board_applies"] and run["board_sqft"]:
        screws = _setting(project_settings, "screws_per_sqft")
        tape = _setting(project_settings, "tape_ft_per_1000_sqft")
        mud = _setting(project_settings, "mud_buckets_per_1000_sqft")
        rows.append({"item": "Screws", "formula": f"{run['board_sqft']:g} sq ft × {screws:g} per sq ft = {run['screws']}, rounded up"})
        rows.append({"item": "Tape", "formula": f"{run['board_sqft']:g} ÷ 1000 × {tape:g} ft = {run['tape_lf']:g} ft"})
        rows.append({"item": "Mud", "formula": f"{run['board_sqft']:g} ÷ 1000 × {mud:g} buckets = {run['mud_buckets']:g} buckets"})
    return rows


def project_context(db: Session, project_id: str, project_settings: dict) -> dict:
    """What sheet_takeoff needs from the whole project, loaded once so a caller doing every sheet does not load it again
    for each: the wall types, the traces, the scales and heights, and the project-wide summary."""
    classes = [c for c in db.query(Classification).filter(Classification.project_id == project_id,
                                                          Classification.kind == "linear",
                                                          Classification.trade == "drywall") if c.tag]
    items = (trade_scope.items_of(db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None),
                     TakeoffItem.kind == "linear")).all())
    ppf = {sid: v for sid, v in db.query(Sheet.id, Sheet.pixels_per_foot).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))}
    heights = {sid: v for sid, v in db.query(Sheet.id, Sheet.wall_height_ft).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))}
    return {"classes": classes, "items": items, "ppf": ppf, "heights": heights,
            "project": summarize(classes, items, project_settings, ppf, heights)}


def sheet_takeoff(db: Session, sheet: Sheet, project_settings: dict, shared: dict | None = None) -> dict:
    """What has been traced on this floor and on the whole project, with the materials each wall type needs.
    `shared` is project_context(...) when the caller already has it (see open questions)."""
    shared = shared or project_context(db, sheet.project_id, project_settings)
    classes, items, ppf, heights = shared["classes"], shared["items"], shared["ppf"], shared["heights"]
    here = [item for item in items if item.sheet_id == sheet.id]
    floor = summarize(classes, here, project_settings, ppf, heights)
    project = shared["project"]
    project_rows = {row["classification_id"]: row for row in project["rows"]}
    by_id = {c.id: c for c in classes}
    keep = ("quantity", "item_count", "height_ft", "wall_sqft", "board_applies", "sides_detail", "board_sqft", "board_sheets",
            "board_size", "studs", "track_lf", "screws", "tape_lf", "mud_buckets", "missing_scale", "material_variants")
    rows = []
    for row in floor["rows"]:
        if not row["item_count"]:
            continue
        condition = by_id[row["classification_id"]]
        height = heights.get(sheet.id) or condition.height_ft
        rows.append({
            "classification_id": condition.id, "tag": condition.tag, "name": condition.name, "color": condition.color,
            "layers": condition.layers, "sides": condition.sides, "framing": condition.include_framing,
            "legend_sides": describe_faces(condition.notes)["label"],
            **{key: row[key] for key in keep},
            "runs": [_run(item, condition, here, project_settings, ppf, heights, height)
                     for item in here if item.classification_id == condition.id and item.quantity is not None
                     and not second_face(item, {i.id for i in here})],
            "project": {key: project_rows[condition.id][key] for key in keep},
        })
    return {"height_ft": sheet.wall_height_ft, "rows": rows,
            "totals": {"floor": floor["totals"], "project": project["totals"]}}


def offset_points(points: list, distance: float) -> list:
    """The polyline moved sideways by `distance` pixels (mitred at corners): the second face of a double-traced wall."""
    if len(points) < 2:
        return [list(p) for p in points]
    normals = []
    for a, b in zip(points, points[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        normals.append((-(b[1] - a[1]) / length, (b[0] - a[0]) / length))
    moved = []
    for n, p in enumerate(points):
        a, b = normals[max(0, n - 1)], normals[min(len(normals) - 1, n)]
        nx, ny = a[0] + b[0], a[1] + b[1]
        size = math.hypot(nx, ny)
        nx, ny = (a[0], a[1]) if size < 1e-6 else (nx / size, ny / size)
        miter = max(0.5, nx * a[0] + ny * a[1])
        moved.append([p[0] + nx * distance / miter, p[1] + ny * distance / miter])
    return moved
