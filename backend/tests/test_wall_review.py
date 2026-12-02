"""Estimator decisions on a wall mark: only a run that is going on blocks them. A plan whose tags were marked while
the PDF was processed has no sheet run and no model check, and its marks can still be kept, removed or retyped."""

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.routers import walls
from app.schemas import WallReviewIn
from app.services.ai import wall_workflow as workflow


def _entry(tag):
    return {"tag": tag, "description": f"{tag} PARTITION", "file_id": "file", "confidence": .8,
            "requires_review": False}


@pytest.fixture
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    user = User(id="u", org_id="org", email="e@example.com", password_hash="unused")
    db.add_all([Organization(id="org", name="Org"), user, Project(id="project", org_id="org", name="Plans"),
                PlanFile(id="file", project_id="project", filename="a.pdf", path="a.pdf", status="ready")])
    db.flush()
    db.add_all([
        Sheet(id="sheet", project_id="project", file_id="file", page_index=0, image_path="x", thumb_path="x",
              width=700, height=500, dpi=72, pixels_per_foot=9, scale_verified=True,
              scale_verification={"method": "manual"}),
        WallPage(sheet_id="sheet", classification={"kind": workflow.FLOOR_PLAN}, wall_types=[_entry("A1"), _entry("B1")],
                 detected_at=workflow.now()),
        AiRun(id="catalog", project_id="project", file_id="file", kind=workflow.CATALOG, status="done", result={},
              input_tokens=0, output_tokens=0),
        WallInstance(id="wall", sheet_id="sheet", position=0, wall_type=_entry("A1"),
                     detection={"tag": "A1", "detection_box": [1, 1, 20, 10]}),
    ])
    db.commit()
    return db, user


def review(db, user, **body):
    return walls.review_wall("sheet", "wall", WallReviewIn(**body), db=db, user=user)


def test_a_mark_with_no_sheet_run_can_be_decided(world):
    db, user = world
    if not workflow.scale_verified(db.get(Sheet, "sheet")):
        pytest.fail("the fixture's sheet must count as verified")
    assert review(db, user, action="keep")["walls"][0]["review_status"] == "kept"
    assert review(db, user, action="remove")["walls"][0]["review_status"] == "removed"
    changed = review(db, user, action="change_type", tag="B1")["walls"][0]
    assert changed["review_tag"] == "B1" and changed["verification"] is None  # a later page run still checks it


def test_reverify_needs_a_checked_wall(world):
    db, user = world
    with pytest.raises(HTTPException) as error:
        review(db, user, action="reverify")
    assert error.value.status_code == 409 and "not been checked" in error.value.detail


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_run_that_is_going_on_still_blocks(world, status):
    db, user = world
    db.add(AiRun(id="run", project_id="project", file_id="file", sheet_id="sheet", kind=workflow.WORKFLOW,
                 status=status, result={}, input_tokens=0, output_tokens=0, updated_at=workflow.now()))
    db.commit()
    with pytest.raises(HTTPException) as error:
        review(db, user, action="keep")
    assert error.value.status_code == 409 and "Wait for the current wall workflow" in error.value.detail
