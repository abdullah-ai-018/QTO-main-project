"""A rescan of a floor plan replaces the marks the app can no longer support, and keeps what a person decided."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.services.ai import wall_workflow as workflow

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
    assert _rows(db)["w-B1"].review_status == "pending"


def test_a_mark_the_estimator_removed_is_not_brought_back(project):
    db, sheet, page, run = project
    db.add(_mark("A1", status="removed", history=[{"action": "remove", "user_id": "u"}]))
    db.commit()
    workflow._apply_detections(run, db, sheet, page, [_found("A1")], {"coverage": {}})
    assert _rows(db)["w-A1"].review_status == "removed"
