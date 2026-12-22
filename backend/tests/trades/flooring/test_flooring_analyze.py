"""The steps joined up: a verified sheet is read into proposed rooms, and accepting them makes the takeoff once."""

from types import SimpleNamespace

import fitz
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import AiRun, Classification, Organization, PlanFile, Project, Sheet
from app.trades.flooring import analyze


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


def _sheet(db, tmp_path, verified):
    path = tmp_path / "plan.pdf"
    document = fitz.open()
    document.new_page(width=612, height=792).insert_text((72, 72), "FIRST FLOOR PLAN")
    document.save(path)
    document.close()
    db.add_all([Organization(id="org", name="Org"), Project(id="p", org_id="org", name="Job", trades=["flooring"]),
                PlanFile(id="f", project_id="p", filename="plan.pdf", path=str(path), status="ready", page_count=1)])
    sheet = Sheet(id="s", project_id="p", file_id="f", page_index=0, number="A-101", image_path="i", thumb_path="t",
                  width=612, height=792, dpi=72, pixels_per_foot=10, scale_verified=verified)
    db.add(sheet)
    db.commit()
    return sheet


def accepted(kind="other", base="RB-1", floor="CPT-1", key="carpet_tile"):
    return SimpleNamespace(number="101", name="OFFICE", kind=kind, points=[[0, 0], [100, 0], [100, 100], [0, 100]],
                           floor=floor, floor_key=key, floor_text="CARPET TILE, ACME", base=base, door_width_lf=3.0)


def test_nothing_is_measured_from_a_scale_nobody_verified(db, tmp_path):
    with pytest.raises(HTTPException) as refused:
        analyze.analyze(db, "org", _sheet(db, tmp_path, verified=False), "u")
    assert refused.value.status_code == 409


def test_a_set_is_read_once_and_kept(db, tmp_path):
    sheet = _sheet(db, tmp_path, verified=True)
    analyze.analyze(db, "org", sheet, "u", use_ai=False)
    analyze.analyze(db, "org", sheet, "u", use_ai=False)
    assert db.query(AiRun).filter(AiRun.kind == analyze.SET_KIND, AiRun.trade == "flooring").count() == 1


def test_accepting_a_room_makes_floor_and_base_once_with_the_door_taken_off(db, tmp_path):
    sheet = _sheet(db, tmp_path, verified=True)
    done = analyze.apply(db, sheet, [accepted()], None, "u")
    assert [i.kind for i in done["items"]] == ["area", "linear"]
    assert done["items"][0].quantity == pytest.approx(100) and done["items"][1].quantity == pytest.approx(40)
    assert done["items"][1].evidence["door_width_ft"] == 3.0
    names = {c.name: (c.tag, c.trade) for c in db.query(Classification)}
    assert names == {"CPT-1 CARPET TILE": ("carpet_tile", "flooring"), "Wall base RB-1": ("wall_base", "flooring")}

    from app.trades.flooring import export
    base = next(r for r in export.by_sheet(db, db.get(Project, "p"))[0]["rows"] if r["tag"] == "wall_base")
    assert base["quantity"] == pytest.approx(37)  # 40 LF of outline less the 3 ft door
    assert analyze.apply(db, sheet, [accepted()], None, "u") == {"items": [], "skipped": 1}


def test_a_restroom_gets_wall_tile_only_when_a_height_was_picked(db, tmp_path):
    sheet = _sheet(db, tmp_path, verified=True)
    washroom = accepted("restroom", "", "TL-1", "porcelain_tile")
    washroom.name = "RESTROOM"
    done = analyze.apply(db, sheet, [washroom], 5.0, "u")
    tags = [db.get(Classification, i.classification_id).tag for i in done["items"]]
    assert tags == ["porcelain_tile", "wall_tile"]


def test_the_legend_decides_the_material_and_an_epoxy_coating_is_not_called_concrete():
    legend = {"FL-1": "CONCRETE FLOOR COATING, EPOXY", "TL-1": "FLOOR TILE, STONE", "CPT-2": "CARPET TILE"}
    assert [analyze.condition_key(c, legend) for c in ("FL-1", "TL-1", "CPT-2", "sealed concrete", "X-9")] == [
        "floor", "porcelain_tile", "carpet_tile", "sealed_concrete", "floor"]


def room_at(points, name="OFFICE", base="RB-1", key="carpet_tile"):
    made = accepted(base=base, key=key)
    made.points, made.name = points, name
    return made


def test_an_l_shaped_room_is_recognised_again_and_its_notch_is_not_mistaken_for_it(db, tmp_path):
    sheet = _sheet(db, tmp_path, verified=True)
    ell = [[0, 0], [300, 0], [300, 40], [40, 40], [40, 300], [0, 300]]
    notch = [[50, 50], [290, 50], [290, 290], [50, 290]]
    assert len(analyze.apply(db, sheet, [room_at(notch)], None, "u")["items"]) == 2
    assert len(analyze.apply(db, sheet, [room_at(ell, "CORRIDOR")], None, "u")["items"]) == 2
    assert analyze.apply(db, sheet, [room_at(ell, "CORRIDOR")], None, "u")["items"] == []


def test_work_under_a_floor_is_not_a_floor_and_tile_can_be_added_later(db, tmp_path):
    sheet = _sheet(db, tmp_path, verified=True)
    under = Classification(project_id="p", trade="flooring", tag="moisture_mitigation", name="MM", kind="area")
    db.add(under)
    db.commit()
    from app.models import TakeoffItem

    square = [[0, 0], [100, 0], [100, 100], [0, 100]]
    db.add(TakeoffItem(sheet_id="s", classification_id=under.id, kind="area", points=square, quantity=100))
    db.commit()
    first = analyze.apply(db, sheet, [accepted("restroom", "RB-1", "TL-1", "porcelain_tile")], None, "u")
    assert [i.kind for i in first["items"]] == ["area", "linear"]  # the name says OFFICE, so it is not a restroom
    washroom = room_at(square, "RESTROOM", base="", key="porcelain_tile")
    later = analyze.apply(db, sheet, [washroom], 5.0, "u")["items"]
    assert [db.get(Classification, i.classification_id).tag for i in later] == ["wall_tile"]  # no base was specified for it


def test_doors_come_off_only_the_line_they_were_measured_on(db, tmp_path):
    from app.trades.flooring.export import _net

    sheet = _sheet(db, tmp_path, verified=True)
    base = analyze.apply(db, sheet, [accepted()], None, "u")["items"][1]
    condition = db.get(Classification, base.classification_id)
    base.quantity = 80  # the scale was corrected: the doors double with the walls
    assert _net(condition, base) == pytest.approx(74)
    base.points = [[0, 0], [50, 0]]
    base.quantity = 5
    assert _net(condition, base) == 5


def test_a_material_code_inside_a_room_is_its_floor_and_the_plan_note_covers_the_rest():
    from app.trades.flooring.contract import Room, ScheduleResult
    from app.trades.flooring.match import match_rooms

    document = fitz.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((40, 60), "CPT1")
    page.insert_text((40, 700), "ALL FLOORING TO BE CON1 UNLESS NOTED OTHERWISE")
    box = lambda x: [[x, 20], [x + 150, 20], [x + 150, 200], [x, 200]]
    rooms = [Room(number="", name=n, points=box(x), area_sf=200, perimeter_lf=60, confidence=0.9)
             for n, x in (("OFFICE", 20), ("MAIL", 300))]
    matched = match_rooms(rooms, ScheduleResult(rows=[]))
    analyze.tag_rooms(matched, page, 72, {})
    assert [(m.floor, m.floor_source) for m in matched] == [("CPT1", "plan"), ("CON1", "plan")]
    assert analyze.condition_key("CPT1", {"CPT1": "CARPET TILE"}) == "carpet_tile"
