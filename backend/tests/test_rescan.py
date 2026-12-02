"""A rescan of a floor plan replaces the marks the app can no longer support, and keeps what a person decided."""

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.services.ai import llm, wall_workflow as workflow

BOXES = {"A1": [10, 10, 30, 22], "B1": [110, 10, 130, 22], "C1": [210, 10, 230, 22], "D1": [310, 10, 330, 22],
         "E1": [410, 10, 430, 22]}


def _entry(tag, description="5/8\" GWB ON METAL STUDS"):
    return {"tag": tag, "description": description, "file_id": "file", "confidence": .8, "requires_review": False}


def _mark(tag, source="text", status="pending", history=(), review_type=None):
    return WallInstance(id=f"w-{tag}", sheet_id="sheet", position=list(BOXES).index(tag), wall_type=_entry(tag),
                        detection={"tag": tag, "detection_box": BOXES[tag], "evidence": {"source": source}},
                        review_status=status, history=list(history), review_type=review_type)


def _found(tag):
    return {"tag": tag, "detection_box": BOXES[tag], "confidence": .9, "evidence": {"source": "text"}}


@pytest.fixture
def project():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans"),
                User(id="u", org_id="org", email="e@example.com", password_hash="unused"),
                PlanFile(id="file", project_id="project", filename="a.pdf", path="a.pdf", status="ready")])
    db.flush()
    sheet = Sheet(id="sheet", project_id="project", file_id="file", page_index=0, image_path="x", thumb_path="x",
                  width=700, height=500, dpi=72)
    page = WallPage(sheet_id="sheet", wall_types=[_entry("A1", "NEW DESCRIPTION: 2 HOUR RATED PARTITION"),
                                                  _entry("B1"), _entry("D1"), _entry("E1")])
    run = AiRun(id="run", project_id="project", sheet_id="sheet", kind=workflow.WORKFLOW, status="running",
                result={"rescan": True}, input_tokens=0, output_tokens=0)
    db.add_all([sheet, page, run])
    db.commit()
    return db, sheet, page, run


def _rows(db):
    return {wall.id: wall for wall in db.query(WallInstance).filter_by(sheet_id="sheet")}


def test_a_rescan_retires_stale_marks_and_takes_the_new_definition(project):
    db, sheet, page, run = project
    person = [{"action": "keep", "user_id": "u"}]
    db.add_all([_mark("A1"),                                   # read again, the legend now says something else
                _mark("B1"),                                   # still listed, but the plan no longer reads it
                _mark("C1"),                                   # C1 left the wall-type list
                _mark("D1", status="kept", history=person),    # not read again, but the estimator kept it
                _mark("E1", source="jev")])                    # boxed on the picture: a second look may miss it
    db.commit()
    workflow._apply_detections(run, db, sheet, page, [_found("A1")], {"coverage": {}})
    assert [wall.review_status for key, wall in sorted(_rows(db).items()) if key != "w-D1"] == ["pending"] * 4
    workflow._finish_rescan(db, run, page)  # the whole run succeeded
    walls = _rows(db)
    assert {key: wall.review_status for key, wall in walls.items()} == {
        "w-A1": "pending", "w-B1": "removed", "w-C1": "removed", "w-D1": "kept", "w-E1": "pending"}
    assert walls["w-A1"].wall_type["description"].startswith("NEW DESCRIPTION")
    assert walls["w-A1"].history[-1]["action"] == "definition_updated_on_rescan"
    assert walls["w-B1"].history[-1]["action"] == workflow.STALE and run.result["rescan_complete"]

    # Read again on a later rescan, a retired mark comes back.
    run.result = {"rescan": True}
    workflow._apply_detections(run, db, sheet, page, [_found("A1"), _found("B1")], {"coverage": {}})
    assert _rows(db)["w-B1"].review_status == "pending" and len(_rows(db)) == 5


@pytest.mark.parametrize("usage,rescan", [({"coverage": {"verification_warning": "Jev failed"}}, True),
                                          ({"coverage": {"search_warning": "Jev failed"}}, True),
                                          ({"coverage": {}}, False)])
def test_nothing_is_retired_by_an_incomplete_search_or_a_first_marking(project, usage, rescan):
    db, sheet, page, run = project
    run.result = {"rescan": rescan}
    db.add(_mark("B1"))
    db.commit()
    workflow._apply_detections(run, db, sheet, page, [], usage)
    workflow._finish_rescan(db, run, page)
    assert _rows(db)["w-B1"].review_status == "pending"


@pytest.mark.parametrize("probability,status", [(0.54, "pending"), (None, "pending"), (0.4, "pending"), (0.05, "removed")])
def test_a_score_near_its_floor_never_retires_a_mark(project, probability, status):
    db, sheet, page, run = project
    db.add(_mark("B1"))
    db.commit()
    below = {"tag": "B1", "box": BOXES["B1"], "floor": 0.55, "probability": probability}
    workflow._apply_detections(run, db, sheet, page, [], {"coverage": {"below_floor": [below]}})
    workflow._finish_rescan(db, run, page)
    assert _rows(db)["w-B1"].review_status == status


def _scale(monkeypatch):
    monkeypatch.setattr(workflow, "check_saved_pdf_scale", lambda db, sheet: None)
    monkeypatch.setattr(workflow, "_verified_scale", lambda db, run, sheet: True)
    monkeypatch.setattr(workflow, "_annotate", lambda *args: True)
    monkeypatch.setattr(workflow, "_load_floor_plan",
                        lambda run, db: (db.get(Sheet, "sheet"), db.get(WallPage, "sheet")))
    monkeypatch.setattr(workflow, "configured", lambda provider=None: True)


def test_marks_are_retired_only_when_the_run_succeeds_and_only_changed_marks_are_verified(project, monkeypatch, tmp_path):
    """A rescan that fails in verification retires nothing; resumed, it retires the stale mark. Claude is asked only
    about the mark the rescan added, never about the ones that were there and did not change."""
    db, sheet, page, run = project
    sheet.image_path = str(tmp_path / "sheet.png")
    Image.new("RGB", (700, 500), "white").save(sheet.image_path)
    unchanged = _mark("D1")
    checked = _mark("E1")
    checked.verification = {"status": "verified", "reason": "ok", "issues": [], "confidence": .9}
    page.wall_types = [_entry("A1"), _entry("B1"), _entry("D1"), _entry("E1")]
    unchanged.wall_type, checked.wall_type = _entry("D1"), _entry("E1")
    db.add_all([unchanged, checked, _mark("B1")])
    db.commit()
    for wall in db.query(WallInstance):
        wall.wall_type = next(entry for entry in workflow.catalog(db, sheet) if entry["tag"] == wall.detection["tag"])
    db.commit()
    _scale(monkeypatch)

    def search(run_, db_, sheet_, page_, image):
        workflow._apply_detections(run_, db_, sheet_, page_, [_found("A1"), _found("D1"), _found("E1")], {"coverage": {}})

    monkeypatch.setattr(workflow, "_detect", search)
    asked = []

    def broken(run_, db_, sheet_, image, batch):
        raise llm.AIError("Could not reach the Anthropic API.")

    monkeypatch.setattr(workflow, "_review_batch", broken)
    with pytest.raises(llm.AIError):
        workflow._floor_job(run, db)
    assert {wall.review_status for wall in db.query(WallInstance)} == {"pending"}  # nothing was retired

    def review(run_, db_, sheet_, image, batch):
        asked.extend(wall.detection["tag"] for wall in batch)
        return {wall.id: {"status": "verified", "reason": "ok", "issues": [], "confidence": .9} for wall in batch}, {}

    monkeypatch.setattr(workflow, "_review_batch", review)
    run.result = {"rescan": True, "rescan_complete": True, "stage": "claude_verification"}  # resumed
    workflow._floor_job(run, db)
    walls = {wall.detection["tag"]: wall for wall in db.query(WallInstance)}
    assert asked == ["A1"]
    assert walls["B1"].review_status == "removed" and walls["B1"].history[-1]["action"] == workflow.STALE
    assert walls["D1"].verification["reason"] == workflow.UNCHECKED and walls["E1"].verification["status"] == "verified"


def test_a_mark_the_estimator_removed_is_not_brought_back(project):
    db, sheet, page, run = project
    db.add(_mark("A1", status="removed", history=[{"action": "remove", "user_id": "u"}]))
    db.commit()
    workflow._apply_detections(run, db, sheet, page, [_found("A1")], {"coverage": {}})
    assert _rows(db)["w-A1"].review_status == "removed"
