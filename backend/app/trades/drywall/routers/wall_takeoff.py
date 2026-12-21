"""Wall runs: the estimator traces a wall and names its legend type; the app records and counts it."""

from datetime import datetime, timezone

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_item, get_project, get_sheet
from app.models import Classification, TakeoffItem, User
from app.schemas import ClassificationOut, ItemOut, Point, WallHeightsIn, WallPartIn
from app.services.ai import wall_workflow
from app.services.ai.wall_pipeline_providers import tag_key
from app.services.documents.pdf_processing import require_processed
from app.services.facts import store as facts
from app.services.takeoff import wall_runs
from app.services.takeoff.materials import build_of
from app.services.takeoff.geometry import compute_quantity, validate_points

router = APIRouter(tags=["wall-takeoff"])


class CustomTypeIn(BaseModel):
    description: str | None = Field(default=None, max_length=300)


class WallRunIn(BaseModel):
    tag: str = Field(min_length=1, max_length=30)
    color: str | None = None
    points: list[Point] = Field(min_length=2, max_length=5000)
    # How high this wall goes: picked from the heights the drawings print for the floor (or typed).
    height_ft: float | None = Field(default=None, gt=0, le=200, allow_inf_nan=False)
    height_label: str | None = Field(default=None, max_length=120)
    # A wall type the legend does not have: the estimator names it here (and may describe it).
    custom: CustomTypeIn | None = None
    # The wall split along its length into parts with their own heights (optional; none = the one height above).
    parts: list[WallPartIn] | None = Field(default=None, min_length=1, max_length=12)


class SideIn(BaseModel):
    name: str = Field(default="", max_length=20)
    material: str | None = Field(default=None, max_length=80)
    layers: int = Field(default=0, ge=0, le=6)


class BuildIn(BaseModel):
    sides: list[SideIn] = Field(min_length=1, max_length=2)
    include_framing: bool = True
    stud_spacing_in: float = Field(default=16.0, gt=0, le=48)
    scope: Literal["type", "run"] = "run"


class TagColorIn(BaseModel):
    color: str


def _color(value: str | None) -> str | None:
    if value is not None and not wall_runs.HEX_COLOR.match(value):
        raise HTTPException(400, "A colour looks like #16a34a")
    return value


def _parts_evidence(parts: list[WallPartIn] | None) -> list[dict] | None:
    """The parts as stored in evidence (shares of the wall's length, each with its height and who set it)."""
    if not parts:
        return None
    return [{"share": round(p.share, 6), "height_ft": float(p.height_ft), "height_label": p.height_label.strip()[:120],
             "source": p.source} for p in parts]


def _catalog_entry(db: Session, sheet, tag: str) -> dict | None:
    return next((e for e in wall_workflow.catalog(db, sheet) if tag_key(e["tag"]) == tag_key(tag)), None)


@router.get("/sheets/{sheet_id}/wall-takeoff")
def wall_takeoff(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The legend wall types to pick from (with the colour already chosen for each), the palette, and the running totals."""
    from app.services.ai import section_heights

    sheet = get_sheet(db, sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    tags, legend = [], set()
    answers = section_heights.wall_type_answers(db, sheet.project_id)  # saved section heights, measured ones labelled
    for entry in wall_workflow.catalog(db, sheet):
        legend.add(tag_key(entry["tag"]))
        condition = wall_runs.find_condition(db, sheet.project_id, entry["tag"])
        if condition is not None:  # a wall type made from an earlier reading of the legend takes the better one
            wall_runs.refresh_from_legend(condition, entry, " ".join(str(entry.get("description") or "").split()))
        tags.append({"tag": entry["tag"], "description": entry.get("description"), "category": entry.get("category"),
                     "material": entry.get("material"), "color": condition.color if condition else None,
                     "requires_review": bool(entry.get("requires_review")), "custom": False,
                     "other_definitions": entry.get("other_definitions") or [],
                     "sides": wall_runs.describe_faces(entry.get("description")),
                     "height_hint": wall_runs.height_hint(entry.get("description")),
                     "section_heights": answers.get(tag_key(entry["tag"]), {}).get("variants", [])})
    for condition in db.query(Classification).filter(Classification.project_id == sheet.project_id,
                                                     Classification.kind == "linear", Classification.source == "manual",
                                                     Classification.trade == "drywall"):
        if condition.tag and tag_key(condition.tag) not in legend:  # a wall type the estimator added earlier
            tags.append({"tag": condition.tag, "description": condition.notes or None, "category": None, "material": None,
                         "color": condition.color, "requires_review": False, "custom": True,
                         "sides": wall_runs.describe_faces(condition.notes),
                         "height_hint": wall_runs.height_hint(condition.notes)})
    db.commit()
    return {"palette": list(wall_runs.PALETTE), "tags": tags, **wall_runs.sheet_takeoff(db, sheet, project.settings or {})}


@router.post("/sheets/{sheet_id}/wall-runs", status_code=201)
def create_wall_run(sheet_id: str, body: WallRunIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    sheet = get_sheet(db, sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    require_processed(db, sheet)  # 409 until the PDF's processing is done
    if not sheet.pixels_per_foot or not sheet.scale_verified:
        raise HTTPException(409, "Verify this floor plan's scale first.")
    height = body.height_ft or sheet.wall_height_ft or (
        sum(p.share * p.height_ft for p in body.parts) if body.parts else None)
    if not height:
        raise HTTPException(409, "Choose how high this wall goes (ceiling, deck or floor to floor).")
    error = validate_points("linear", body.points)
    if error:
        raise HTTPException(400, error)
    entry = _catalog_entry(db, sheet, body.tag)
    existing = wall_runs.find_condition(db, sheet.project_id, body.tag)
    if entry is None and existing is None and body.custom is None:
        raise HTTPException(400, f"{body.tag} is not a wall type in this project's legend. Add it as your own wall type.")
    if entry is None and existing is None:
        entry = {"tag": body.tag.strip(), "description": (body.custom.description or "").strip()}
        condition = wall_runs.ensure_condition(db, sheet.project_id, entry, _color(body.color), source="manual")
    else:
        condition = wall_runs.ensure_condition(db, sheet.project_id, entry or {"tag": existing.tag}, _color(body.color))
    now = datetime.now(timezone.utc).isoformat()
    parts = _parts_evidence(body.parts)
    legend = wall_runs.run_legend(entry)
    item = TakeoffItem(
        sheet_id=sheet.id, classification_id=condition.id, kind="linear", points=body.points, created_by=user.id,
        quantity=compute_quantity("linear", body.points, sheet.pixels_per_foot),
        evidence={"source": "manual", "kind": "wall_run", "tag": condition.tag, "floor_height_ft": sheet.wall_height_ft,
                  "height_ft": float(height), "height_label": (body.height_label or "").strip()[:120],
                  **({"parts": parts} if parts else {}), **({"legend": legend} if legend else {}),
                  "approved_by": user.email, "approved_at": now,
                  "history": [{"at": now, "by": user.email, "action": f"traced as wall type {condition.tag}"}]})
    db.add(item)
    db.flush()
    facts.record(db, sheet.project_id, "wall_item", item.id, "height.wall",
                 {"height_ft": float(height), "label": (body.height_label or "").strip()[:120], "tag": condition.tag,
                  "sheet": facts.sheet_key(sheet)}, by=user.email)
    db.commit()
    return {"item": ItemOut.model_validate(item), "classification": ClassificationOut.model_validate(condition),
            "takeoff": wall_runs.sheet_takeoff(db, sheet, project.settings or {})}


@router.patch("/projects/{project_id}/wall-tags/{tag}/color", response_model=ClassificationOut)
def set_tag_color(project_id: str, tag: str, body: TagColorIn, db: Session = Depends(get_db),
                  user: User = Depends(require_editor)):
    """Change the colour remembered for a wall type; every wall already traced as that type takes the new colour."""
    get_project(db, project_id, user)
    condition = wall_runs.find_condition(db, project_id, tag)
    if condition is None:
        raise HTTPException(404, "Trace a wall of this type first")
    condition.color = _color(body.color)
    db.commit()
    return condition


@router.put("/items/{item_id}/wall-build")
def set_wall_build(item_id: str, body: BuildIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """What goes on each side of a traced wall. The estimator says which materials; the app counts the quantities.

    scope "type" sets it for every wall of this wall type (and clears this wall's own choice); scope "run" sets it for
    this wall only.
    """
    item = get_item(db, item_id, user)
    if item.kind != "linear" or item.deleted_at:
        raise HTTPException(400, "Only a traced wall has materials")
    sheet = get_sheet(db, item.sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    condition = db.get(Classification, item.classification_id)
    sides = [side.model_dump() for side in body.sides]
    now = datetime.now(timezone.utc).isoformat()
    evidence = dict(item.evidence or {})
    face = evidence.get("face")
    if face:  # one trace of a double wall carries one face only, and only for this wall
        mine = 0 if face == "A" else 1
        sides = (sides + [{"name": "Side B", "material": None, "layers": 0}])[:2]
        sides = [side if n == mine else {**side, "material": None, "layers": 0} for n, side in enumerate(sides)]
        body = body.model_copy(update={"scope": "run"})
    build = wall_runs.make_build(sides, body.include_framing, body.stud_spacing_in)
    if body.scope == "type":
        wall_runs.apply_build_to_condition(condition, build, user.email, now)
        evidence.pop("build", None)
        action = f"materials set for every {condition.tag or condition.name} wall"
    else:
        evidence["build"] = build
        action = "materials set for this wall only"
    evidence["history"] = [*evidence.get("history", []), {"at": now, "by": user.email, "action": action}]
    item.evidence = evidence
    chosen = {"sides": sides, "include_framing": body.include_framing, "stud_spacing_in": body.stud_spacing_in}
    if body.scope == "type":
        facts.record(db, sheet.project_id, "wall_type", condition.tag or condition.name, "wall_type.build", chosen,
                     by=user.email)
    else:
        facts.record(db, sheet.project_id, "wall_item", item.id, "wall_item.build",
                     {**chosen, "tag": condition.tag}, by=user.email)
    db.commit()
    return {"item": ItemOut.model_validate(item), "classification": ClassificationOut.model_validate(condition),
            "takeoff": wall_runs.sheet_takeoff(db, sheet, project.settings or {})}


def _wall_for_heights(db: Session, item_id: str, user: User) -> TakeoffItem:
    item = get_item(db, item_id, user)
    if item.kind != "linear" or item.deleted_at or (item.evidence or {}).get("kind") != "wall_run":
        raise HTTPException(400, "Only a traced wall can be split into heights")
    if (item.evidence or {}).get("face") == "B":  # the parts belong to the first trace; the second face follows it
        item = db.get(TakeoffItem, (item.evidence or {}).get("twin_of")) or item
    return item


def _save_heights(db: Session, item: TakeoffItem, user: User, parts: list[dict] | None, action: str) -> dict:
    """Write (or remove) the parts of a wall, and of its second face when it is double-traced, with the history line."""
    sheet = get_sheet(db, item.sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    condition = db.get(Classification, item.classification_id)
    now = datetime.now(timezone.utc).isoformat()
    targets = [item, *[x for x in [_twin_of(db, item)] if x]]
    for target in targets:
        evidence = dict(target.evidence or {})
        if parts:
            evidence["parts"] = parts
        else:
            evidence.pop("parts", None)
        if target is item:
            evidence["history"] = [*evidence.get("history", []), {"at": now, "by": user.email, "action": action}]
        target.evidence = evidence
    if parts:
        facts.record(db, sheet.project_id, "wall_item", item.id, "height.wall",
                     {"parts": parts, "tag": condition.tag, "sheet": facts.sheet_key(sheet)}, by=user.email)
    else:
        floor = (item.evidence or {}).get("height_ft")
        facts.record(db, sheet.project_id, "wall_item", item.id, "height.wall",
                     {"height_ft": floor, "tag": condition.tag, "sheet": facts.sheet_key(sheet)}, by=user.email)
    db.commit()
    return {"item": ItemOut.model_validate(item), "classification": ClassificationOut.model_validate(condition),
            "takeoff": wall_runs.sheet_takeoff(db, sheet, project.settings or {})}


@router.put("/items/{item_id}/wall-heights")
def set_wall_heights(item_id: str, body: WallHeightsIn, db: Session = Depends(get_db),
                     user: User = Depends(require_editor)):
    """Split a traced wall along its length into parts, each with its own height (shares add up to the whole wall)."""
    item = _wall_for_heights(db, item_id, user)
    heights = ", ".join(f"{p.share * 100:.0f}% at {p.height_ft:g} ft" for p in body.parts)
    return _save_heights(db, item, user, _parts_evidence(body.parts), f"wall split into {len(body.parts)} heights ({heights})")


@router.delete("/items/{item_id}/wall-heights")
def clear_wall_heights(item_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Back to one height for the whole wall."""
    item = _wall_for_heights(db, item_id, user)
    return _save_heights(db, item, user, None, "wall back to one height")


def _twin_of(db: Session, item):
    return next((x for x in db.query(TakeoffItem).filter(TakeoffItem.sheet_id == item.sheet_id, TakeoffItem.deleted_at.is_(None))
                 if (x.evidence or {}).get("twin_of") == item.id), None)


def _face_build(start: dict, keep: int) -> dict:
    sides = (start["sides"] + [{"name": "Side B", "material": None, "layers": 0}])[:2]
    return {"sides": [{**side, "name": f"Side {'AB'[n]}"} if n == keep else {"name": f"Side {'AB'[n]}", "material": None, "layers": 0}
                      for n, side in enumerate(sides)],
            "framing": {"include": start["include_framing"], "spacing_in": start["stud_spacing_in"]}}


class DoubleTraceIn(BaseModel):
    twin_id: str | None = None  # undo and redo: bring back this wall's removed second trace instead of making a new one


@router.post("/items/{item_id}/double-trace", status_code=201)
def double_trace(item_id: str, body: DoubleTraceIn | None = None, db: Session = Depends(get_db),
                 user: User = Depends(require_editor)):
    """Make a wall two traces, one per face, so each face can have its own materials.

    The first trace keeps side A and carries the wall's length, area and framing; the second (a copy a little way off)
    carries side B's board only, so nothing is counted twice. A face the wall type leaves bare stays bare.
    """
    item = get_item(db, item_id, user)
    if item.kind != "linear" or item.deleted_at or (item.evidence or {}).get("kind") != "wall_run":
        raise HTTPException(400, "Only a wall traced from the legend can be double-traced")
    if (item.evidence or {}).get("face"):
        raise HTTPException(409, "This wall is already double-traced")
    sheet = get_sheet(db, item.sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    condition = db.get(Classification, item.classification_id)
    start = build_of(item, condition)
    if not start["explicit"] and condition.is_drywall is False:
        # Concrete or masonry: one trace counts no board, so neither face may either.
        start = {**start, "sides": [{**side, "material": None, "layers": 0} for side in start["sides"]]}
    faces = [_face_build(start, 0), _face_build(start, 1)]
    evidence = dict(item.evidence or {})
    twin = None
    if body and body.twin_id:
        twin = db.get(TakeoffItem, body.twin_id)
        if twin is None or not twin.deleted_at or (twin.evidence or {}).get("twin_of") != item.id:
            raise HTTPException(409, "That second trace cannot be brought back")
        kept = (twin.evidence or {}).get("kept_faces")
        if kept and kept["single"] == evidence.get("build"):  # nothing chosen since: each face gets its own choice back
            faces = kept["faces"]
    now = datetime.now(timezone.utc).isoformat()
    if twin is None:
        distance = max(0.6 * float(sheet.pixels_per_foot or 0), 10.0)
        twin = TakeoffItem(sheet_id=sheet.id, classification_id=condition.id, kind="linear", created_by=user.id,
                           points=wall_runs.offset_points(item.points, distance))
        db.add(twin)
    history = (twin.evidence or {}).get("history", [])
    twin.deleted_at, twin.quantity = None, item.quantity
    twin.evidence = {**evidence, "face": "B", "twin_of": item.id, "build": faces[1], "approved_by": user.email,
                     "approved_at": now,
                     "history": [*history, {"at": now, "by": user.email, "action": "second face of a double-traced wall"}]}
    # What the wall had before, so "back to one trace" leaves no trace of a double trace nobody changed.
    evidence["before_double"] = {"build": evidence.get("build"), "faces": faces}
    evidence.update({"face": "A", "build": faces[0]})
    evidence["history"] = [*evidence.get("history", []), {"at": now, "by": user.email, "action": "double-traced (faces A and B)"}]
    item.evidence = evidence
    db.commit()
    return {"item": ItemOut.model_validate(item), "twin": ItemOut.model_validate(twin),
            "classification": ClassificationOut.model_validate(condition),
            "takeoff": wall_runs.sheet_takeoff(db, sheet, project.settings or {})}


@router.delete("/items/{item_id}/double-trace")
def single_trace(item_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Back to one trace: the second face is removed and the wall keeps both faces' materials."""
    item = get_item(db, item_id, user)
    if (item.evidence or {}).get("face") == "B":
        item = db.get(TakeoffItem, (item.evidence or {}).get("twin_of")) or item
    evidence = dict(item.evidence or {})
    if evidence.get("face") != "A":
        raise HTTPException(409, "This wall is not double-traced")
    twin = _twin_of(db, item)
    sheet = get_sheet(db, item.sheet_id, user)
    project = get_project(db, sheet.project_id, user)
    condition = db.get(Classification, item.classification_id)
    build = dict(evidence.get("build") or {})
    sides = [dict(side) for side in build.get("sides", [])]
    before = evidence.pop("before_double", None)
    chosen = [evidence.get("build"), (twin.evidence or {}).get("build") if twin else None]
    untouched = bool(twin and before and before["faces"] == chosen)
    if twin:
        other = (chosen[1] or {}).get("sides", [])
        if len(sides) == 2 and len(other) == 2:
            sides[1] = other[1]
        twin.deleted_at = datetime.now(timezone.utc)
    evidence.pop("face", None)
    if untouched:  # neither face was changed: the wall goes back to exactly what it had (its type's materials, or its own)
        if before["build"] is None:
            evidence.pop("build", None)
        else:
            evidence["build"] = before["build"]
    elif sides:
        evidence["build"] = {**build, "sides": sides}
    if twin:  # kept on the removed second trace, for undo
        kept = {k: v for k, v in (twin.evidence or {}).items() if k != "kept_faces"}
        if not untouched:
            kept["kept_faces"] = {"faces": chosen, "single": evidence.get("build")}
        twin.evidence = kept
    evidence["history"] = [*evidence.get("history", []),
                           {"at": datetime.now(timezone.utc).isoformat(), "by": user.email, "action": "back to a single trace"}]
    item.evidence = evidence
    db.commit()
    return {"item": ItemOut.model_validate(item), "removed": twin.id if twin else None,
            "classification": ClassificationOut.model_validate(condition),
            "takeoff": wall_runs.sheet_takeoff(db, sheet, project.settings or {})}
