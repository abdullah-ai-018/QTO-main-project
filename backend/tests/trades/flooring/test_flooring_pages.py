"""On a job without drywall, flooring marks each floor plan and verifies its scale from the PDF's own text."""

import fitz
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db as core_db
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet
from app.trades.flooring import processing


@pytest.mark.parametrize("trades, expected", [(["flooring"], True), (["drywall", "flooring"], False)])
def test_a_floor_plan_gets_its_kind_and_a_verified_scale(tmp_path, monkeypatch, trades, expected):
    path = tmp_path / "plan.pdf"
    document = fitz.open()
    page = document.new_page(width=1224, height=792)
    for y, text in ((600, "PROPOSED FLOOR PLAN"), (614, 'SCALE: 1/4" = 1\'-0"'), (100, "RESTROOM"),
                    (130, "CORRIDOR"), (160, "OFFICE"), (190, "STORAGE")):
        page.insert_text((100, y), text, fontsize=11)
    document.save(path)
    document.close()

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="p", org_id="org", name="Job", trades=trades),
                    PlanFile(id="f", project_id="p", filename="plan.pdf", path=str(path), status="ready", page_count=1),
                    Sheet(id="s", project_id="p", file_id="f", page_index=0, number="A-101", title="PROPOSED FLOOR PLAN",
                          image_path="i", thumb_path="t", width=1224, height=792, dpi=72, scale_source="none")])
        db.commit()
    monkeypatch.setattr(core_db, "SessionLocal", sessions)

    processing.check_pages("f", "u")

    with sessions() as db:
        sheet = db.get(Sheet, "s")
        assert (sheet.sheet_type == "floor_plan") is expected
        assert bool(sheet.scale_verified) is expected
        if expected:
            assert sheet.pixels_per_foot == pytest.approx(18.0)  # 1/4 inch to the foot at 72 dpi


def test_a_markup_belongs_to_the_trade_that_drew_it(tmp_path):
    """Flooring's pen lines and notes are its own: drywall neither sees them nor loses its own."""
    from types import SimpleNamespace

    from app.routers import markups
    from app.schemas import MarkupIn

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    user = SimpleNamespace(id="u", org_id="org", role="owner")
    with sessionmaker(engine, expire_on_commit=False)() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="p", org_id="org", name="Job"),
                    PlanFile(id="f", project_id="p", filename="a.pdf", path="a.pdf", status="ready", page_count=1),
                    Sheet(id="s", project_id="p", file_id="f", page_index=0, number="A-101", image_path="i",
                          thumb_path="t", width=10, height=10, dpi=72)])
        db.commit()
        note = MarkupIn(kind="note", points=[[1, 1]], text="check")
        markups.create_markup("s", note, db=db, user=user)  # nothing said: drywall, as before
        markups.create_markup("s", note, db=db, user=user, trade="flooring")
        assert [m.trade for m in markups.list_markups("s", db=db, user=user)] == ["drywall"]
        assert [m.trade for m in markups.list_markups("s", db=db, user=user, trade="flooring")] == ["flooring"]
