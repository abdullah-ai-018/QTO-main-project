"""The open questions of a project: what the system could not settle and a person has to.

refresh() rebuilds the list from the project's real state with the checks the app already has (a floor height that was
never set, a scale nobody verified, a face with no printed material, a rated wall that stops short of the floor height).
A question that no longer applies closes by itself; one the estimator dismissed is not asked again. Nothing here changes
a quantity: suggestions are offered as options and applied only when the estimator picks one.
"""

import re
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import Classification, OpenQuestion, Project, Sheet, TakeoffItem
from app.services.takeoff import wall_runs
from app.services.takeoff.materials import second_face

# "non-rated" and "not rated" are the opposite of rated
_RATED = re.compile(r"(?<!non-)(?<!non )(?<!not )\b(?:[1-4](?:\.\d)?\s*-?\s*(?:hr|hour)s?|fire[\s-]*rated|rated)\b", re.I)
SHORT_BY_FT = 1.0  # a rated wall this much lower than its floor's height is asked about


def _wanted(db: Session, project: Project) -> dict[str, dict]:
    """dedupe_key -> the question as it should stand now."""
    sheets = db.query(Sheet).filter(Sheet.project_id == project.id, Sheet.archived_at.is_(None)).all()
    items = (trade_scope.items_of(db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project.id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None),
                     TakeoffItem.kind == "linear")).all())
    by_sheet: dict[str, list] = {}
    for item in items:
        if (item.evidence or {}).get("kind") == "wall_run":
            by_sheet.setdefault(item.sheet_id, []).append(item)
    conditions = {c.id: c for c in db.query(Classification).filter(Classification.project_id == project.id,
                                                                    Classification.trade == "drywall")}
    wanted: dict[str, dict] = {}
    for sheet in sheets:
        walls = by_sheet.get(sheet.id)
        if not walls:
            continue
        name = sheet.number or sheet.title or "this sheet"
        if not sheet.scale_verified:
            wanted[f"scale:{sheet.id}"] = dict(
                kind="scale_unverified", subject_type="sheet", subject_key=name, sheet_id=sheet.id,
                prompt=f"{name}: walls are traced but the page scale is not verified.",
                options=[{"label": "Scale is correct", "value": {"confirm_scale": True}}])
        unset = [w for w in walls if not (w.evidence or {}).get("height_ft") and not (w.evidence or {}).get("parts")]
        if unset and not sheet.wall_height_ft:
            wanted[f"height:{sheet.id}"] = dict(
                kind="height_missing", subject_type="sheet", subject_key=name, sheet_id=sheet.id,
                prompt=f"{name}: {len(unset)} traced wall(s) have no height and the floor has none saved. Enter the wall height in feet.",
                options=[])
        ids = {w.id for w in walls}
        for wall in walls:
            if second_face(wall, ids):
                continue
            condition = conditions.get(wall.classification_id)
            if condition is None:
                continue
            tag = condition.tag or condition.name
            height = (wall.evidence or {}).get("height_ft")
            floor = sheet.wall_height_ft
            if (_RATED.search(" ".join([condition.notes or "", str((condition.drywall_proof or {}).get("text") or "")]))
                    and height and floor and floor - height >= SHORT_BY_FT
                    and not (wall.evidence or {}).get("parts")):
                wanted[f"rated:{wall.id}"] = dict(
                    kind="rated_not_deck", subject_type="wall_item", subject_key=wall.id, sheet_id=sheet.id,
                    prompt=f"{name}: wall {tag} is fire rated in the legend but traced at {height:g} ft, "
                           f"{floor:g} ft is the floor height. Rated walls usually run to the deck.",
                    options=[{"label": f"Use {floor:g} ft (floor height)", "value": {"height_ft": floor}},
                             {"label": f"Keep {height:g} ft", "value": {"keep": True}}])
    # a face with no printed material (the build popup answers these): one question per wall type and sheet
    project_settings = project.settings or {}
    shared = None  # the project's wall types, traces and project-wide totals, loaded once for every sheet below
    for sheet in sheets:
        if sheet.id not in by_sheet:
            continue
        try:
            if shared is None:
                shared = wall_runs.project_context(db, project.id, project_settings)
            takeoff = wall_runs.sheet_takeoff(db, sheet, project_settings, shared)
        except Exception:  # a broken wall must not hide the other questions
            continue
        for row in takeoff["rows"]:
            needing = [run for run in row["runs"] if run.get("needs_material")]
            if needing:
                reason = (needing[0].get("input_needed") or ["material needed"])[0]
                wanted[f"build:{sheet.id}:{row['classification_id']}"] = dict(
                    kind="wall_input", subject_type="wall_type", subject_key=row["tag"], sheet_id=sheet.id,
                    prompt=f"{sheet.number or 'Sheet'}: wall {row['tag']}, {reason}. Open the wall and set its materials.",
                    options=[])
    return wanted


def refresh(db: Session, project: Project) -> list[OpenQuestion]:
    """Bring the stored questions in line with the project; returns the ones still open. The caller commits."""
    wanted = _wanted(db, project)
    stored = {q.dedupe_key: q for q in db.query(OpenQuestion).filter(OpenQuestion.project_id == project.id,
                                                                     OpenQuestion.trade == "drywall")}
    now = datetime.now(timezone.utc)
    for key, spec in wanted.items():
        spec = {**spec, "prompt": spec["prompt"][:400], "subject_key": str(spec["subject_key"])[:100]}  # column sizes
        q = stored.get(key)
        if q is None:
            try:
                with db.begin_nested():  # two requests may both find it missing: the second insert is simply dropped
                    db.add(OpenQuestion(project_id=project.id, dedupe_key=key, **spec))
            except IntegrityError:
                pass
        elif q.status == "closed":  # it came back (for example the estimator changed the wall again)
            q.status, q.prompt, q.options, q.resolved_at = "open", spec["prompt"], spec["options"], None
        elif q.status == "open":
            q.prompt, q.options = spec["prompt"], spec["options"]
    for key, q in stored.items():
        if key not in wanted and q.status == "open":
            q.status, q.resolved_at = "closed", now
    db.flush()
    return db.query(OpenQuestion).filter(OpenQuestion.project_id == project.id, OpenQuestion.trade == "drywall",
                                         OpenQuestion.status == "open").order_by(OpenQuestion.created_at).all()
