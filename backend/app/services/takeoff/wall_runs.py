"""Wall tracing by the estimator: pick a legend wall type and a colour, and the app keeps the running takeoff.

The estimator draws the wall (corner to corner). Everything else is the app's job: the length comes from the drawn
line and the sheet scale, the area from the floor's saved wall height, and the materials from the wall type's
legend (layers, sides, framing, and whether it takes board at all).
"""

import math
import re

from sqlalchemy.orm import Session

from app.models import Classification, Sheet, TakeoffItem
from app.services.ai.wall_pipeline_providers import STUDS, tag_key, wall_category
from app.services.takeoff.materials import second_face, side_status, summarize

# Twelve colours the estimator chooses from. Green first: it is the colour of the tag marks on the plans.
PALETTE = ("#16a34a", "#2563eb", "#e11d48", "#ea580c", "#9333ea", "#0891b2",
           "#ca8a04", "#db2777", "#65a30d", "#0d9488", "#4f46e5", "#78716c")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
LAYERS = re.compile(r"\(?\b(one|two|three|[123])\)?\s+layers?\b", re.I)
ONE_SIDE = re.compile(r"\b(?:one|1)\s+side\b|\bone-sided\b", re.I)
LAYER_WORDS = {"one": 1, "two": 2, "three": 3, "1": 1, "2": 2, "3": 3}
NO_BOARD = ("masonry (CMU) wall", "concrete wall")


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
    return {"layers": LAYER_WORDS[layers.group(1).lower()] if layers else 1, "sides": 1 if ONE_SIDE.search(text) else 2,
            "include_framing": framing, "is_drywall": drywall, "category": category}


def find_condition(db: Session, project_id: str, tag: str) -> Classification | None:
    key = tag_key(tag)
    for condition in db.query(Classification).filter(Classification.project_id == project_id,
                                                     Classification.kind == "linear"):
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


def ensure_condition(db: Session, project_id: str, entry: dict, color: str | None,
                     source: str = "ai") -> Classification:
    """The takeoff condition for a legend wall type: created once, with its colour remembered for the project."""
    tag = str(entry["tag"]).strip()
    condition = find_condition(db, project_id, tag)
    if condition is not None:
        if color and color.lower() != condition.color.lower():
            condition.color = color
        return condition
    defaults = condition_defaults(entry)
    description = " ".join(str(entry.get("description") or "").split())
    condition = Classification(
        project_id=project_id, name=(f"{tag} - {description[:80]}" if description else tag)[:200], kind="linear",
        color=color or next_color(db, project_id), tag=tag[:30], notes=description[:2000], source=source,
        layers=defaults["layers"], sides=defaults["sides"], include_framing=defaults["include_framing"],
        is_drywall=defaults["is_drywall"],
        drywall_proof={"source": "wall legend", "category": defaults["category"], "text": description[:300]},
        sort_order=db.query(Classification).filter(Classification.project_id == project_id).count(),
    )
    db.add(condition)
    db.flush()
    return condition


NUMBERS = ("board_sqft", "board_sheets", "board_size", "studs", "track_lf", "screws", "tape_lf", "mud_buckets")


def _run(item, condition, here, project_settings, ppf, heights, height) -> dict:
    """One traced wall: its length, area, the materials counted for it alone, and (when it was double-traced) each face."""
    twin = next((x for x in here if (x.evidence or {}).get("twin_of") == item.id), None)
    own = summarize([condition], [item, *([twin] if twin else [])], project_settings, ppf, heights)["rows"][0]
    run = {"id": item.id, "length_ft": round(item.quantity, 2), "wall_sqft": round(item.quantity * height, 2),
           "own_build": bool((item.evidence or {}).get("build")), "double": (item.evidence or {}).get("face") == "A",
           "board_applies": own["board_applies"], "sides_detail": own["sides_detail"], **{key: own[key] for key in NUMBERS}}
    if own["board_applies"]:
        status = side_status(item, condition)
        run["needs_material"] = status["missing"]
        run["needs_double"] = status["differs"] and not run["double"]
    else:
        run["needs_material"] = run["needs_double"] = False
    if run["double"] and twin is not None:
        run["twin_id"] = twin.id
    return run


def sheet_takeoff(db: Session, sheet: Sheet, project_settings: dict) -> dict:
    """What has been traced on this floor and on the whole project, with the materials each wall type needs."""
    classes = [c for c in db.query(Classification).filter(Classification.project_id == sheet.project_id,
                                                          Classification.kind == "linear") if c.tag]
    items = (db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == sheet.project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None),
                     TakeoffItem.kind == "linear").all())
    ppf = {sid: v for sid, v in db.query(Sheet.id, Sheet.pixels_per_foot).filter(Sheet.project_id == sheet.project_id, Sheet.archived_at.is_(None))}
    heights = {sid: v for sid, v in db.query(Sheet.id, Sheet.wall_height_ft).filter(Sheet.project_id == sheet.project_id, Sheet.archived_at.is_(None))}
    here = [item for item in items if item.sheet_id == sheet.id]
    floor = summarize(classes, here, project_settings, ppf, heights)
    project = summarize(classes, items, project_settings, ppf, heights)
    project_rows = {row["classification_id"]: row for row in project["rows"]}
    by_id = {c.id: c for c in classes}
    keep = ("quantity", "item_count", "height_ft", "wall_sqft", "board_applies", "sides_detail", "board_sqft", "board_sheets",
            "board_size", "studs", "track_lf", "screws", "tape_lf", "mud_buckets", "missing_scale")
    rows = []
    for row in floor["rows"]:
        if not row["item_count"]:
            continue
        condition = by_id[row["classification_id"]]
        height = heights.get(sheet.id) or condition.height_ft
        rows.append({
            "classification_id": condition.id, "tag": condition.tag, "name": condition.name, "color": condition.color,
            "layers": condition.layers, "sides": condition.sides, "framing": condition.include_framing,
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
