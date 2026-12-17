"""Duplicating a drawing: the copy is a new plan of the same PDF page and scale, and it starts with no measurements."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.routers.sheets import duplicate_sheet


@pytest.fixture
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    user = User(id="u", org_id="org", email="e@example.com", password_hash="unused", role="owner")
    db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans"), user,
                PlanFile(id="file", project_id="project", filename="a.pdf", path="a.pdf", status="ready")])
    db.flush()
    db.add(Sheet(id="sheet", project_id="project", file_id="file", page_index=2, number="A101", title="Ground Floor",
                 image_path="page.png", thumb_path="thumb.png", width=700, height=500, dpi=72,
                 scale_text='1/4" = 1\'-0"', pixels_per_foot=18.0, scale_source="preset", scale_verified=True,
                 sort_order=0, wall_height_ft=10.0))
    db.add(Classification(id="c", project_id="project", name="Wall", kind="linear"))
    db.flush()
    db.add(TakeoffItem(id="item", sheet_id="sheet", classification_id="c", kind="linear", points=[[0, 0], [10, 0]], quantity=10.0))
    db.commit()
    return db, user


def test_the_copy_is_a_new_plan_of_the_same_page_with_the_same_scale(world):
    db, user = world
    copy = duplicate_sheet("sheet", db, user)
    assert copy.id != "sheet"
    assert copy.file_id == "file" and copy.page_index == 2
    assert copy.image_path == "page.png" and copy.thumb_path == "thumb.png"
    assert copy.pixels_per_foot == 18.0 and copy.scale_verified is True and copy.wall_height_ft == 10.0
    assert copy.number == "A101 copy" and copy.title == "Ground Floor"
    assert copy.sort_order == 1
    assert copy.project_id == "project"


def test_measurements_are_not_copied(world):
    db, user = world
    copy = duplicate_sheet("sheet", db, user)
    assert db.query(TakeoffItem).filter_by(sheet_id=copy.id).count() == 0
    assert db.query(TakeoffItem).filter_by(sheet_id="sheet").count() == 1


def test_the_original_is_left_as_it_was(world):
    db, user = world
    duplicate_sheet("sheet", db, user)
    original = db.get(Sheet, "sheet")
    assert original.number == "A101" and original.sort_order == 0
    assert db.query(Sheet).filter_by(project_id="project").count() == 2
