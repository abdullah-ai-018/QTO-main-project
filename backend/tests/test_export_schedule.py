"""The Excel and marked-up PDF of a synthetic project: every traced wall once, with its tag, length, heights, the board
on each face, board / studs / track, and totals per sheet and for the project that agree with each other."""
import io
from types import SimpleNamespace as NS

import fitz
import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem
from app.routers import reports
from app.services.takeoff.export import HEADER_ROW

USER = NS(id="u", org_id="org", role="estimator", email="e@x.test")


def _wall(item_id, sheet, condition, feet, y, **evidence):
    return TakeoffItem(id=item_id, sheet_id=sheet, classification_id=condition, kind="linear",
                       points=[[50, y], [250, y]], quantity=feet, evidence={"kind": "wall_run", **evidence})


def _build(side_a, side_b, include=True):
    def side(name, material):
        return {"name": name, "material": material, "layers": 1 if material else 0}

    return {"sides": [side("Side A", side_a), side("Side B", side_b)], "framing": {"include": include, "spacing_in": 16}}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "plans.pdf"
    with fitz.open() as doc:
        for _ in range(2):
            doc.new_page(width=600, height=400)
        doc.save(path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([Organization(id="org", name="Org"), Project(id="p", org_id="org", name="Demo job"),
                         PlanFile(id="f", project_id="p", filename="plans.pdf", path=str(path), status="ready",
                                  page_count=2)])
        for n, (number, height) in enumerate((("A-101", 10.0), ("A-102", 9.0))):
            session.add(Sheet(id=f"s{n}", project_id="p", file_id="f", page_index=n, number=number,
                              title=f"FLOOR {n + 1} PLAN", image_path="x", thumb_path="x", width=600, height=400, dpi=72,
                              pixels_per_foot=10, wall_height_ft=height, sort_order=n))
        session.add_all([
            Classification(id="a", project_id="p", name="2A partition", tag="2A", kind="linear", color="#dc2626",
                           notes='5/8" TYPE X GWB EACH SIDE ON 3-5/8" METAL STUDS'),
            Classification(id="c", project_id="p", name="3C masonry", tag="3C", kind="linear", color="#2563eb",
                           notes="8 INCH CMU WALL", is_drywall=False),
        ])
        session.add_all([
            # a plain wall, a wall split into two heights, a double-traced wall, a masonry wall, one with no scale
            _wall("w1", "s0", "a", 20.0, 40),
            _wall("w2", "s0", "a", 30.0, 80, parts=[
                {"share": 0.5, "height_ft": 10, "height_label": "to deck"},
                {"share": 0.5, "height_ft": 4, "height_label": "partial"}]),
            _wall("w3", "s1", "a", 12.0, 40, face="A", build=_build('5/8" GWB', None)),
            _wall("w3b", "s1", "a", 12.0, 52, face="B", twin_of="w3", build=_build(None, '1/2" cement board')),
            _wall("w4", "s1", "c", 15.0, 90),
            _wall("w5", "s1", "a", None, 130),
        ])
        session.commit()
        yield session
    engine.dispose()


def _rows(ws) -> dict[str, dict]:
    values = [list(row) for row in ws.iter_rows(min_row=HEADER_ROW, values_only=True)]
    return {row[0]: dict(zip(values[0], row)) for row in values[1:] if row and row[0]}


def test_excel_lists_every_wall_once_and_totals_agree(db):
    data = reports.export_xlsx("p", db, USER).body
    book = load_workbook(io.BytesIO(data))
    assert {"Summary", "Walls", "By sheet", "Boards", "Items", "Project"} <= set(book.sheetnames)

    walls = _rows(book["Walls"])
    ids = [key for key in walls if key.startswith("W")]
    assert ids == ["W1", "W2", "W3", "W4", "W5"]  # the second face is not a sixth wall
    by_length = {walls[key]["Length LF"]: walls[key] for key in ids}
    plain, split, double, masonry, unscaled = (by_length[n] for n in (20, 30, 12, 15, "No scale"))
    assert plain["Tag"] == "2A" and plain["Height"] == "10'-0\""
    assert plain["Side A"] == plain["Side B"] == '5/8" Type X GWB, 1 layer'
    assert plain["Board SF"] == 400 and plain["Studs"] == 16 and plain["Track LF"] == 40
    assert split["Height"] == "50% at 10'-0\" (to deck) + 50% at 4'-0\" (partial)"
    assert split["Wall SF"] == 210 and split["Board SF"] == 420
    assert double["Side A"] == '5/8" GWB, 1 layer' and double["Side B"] == '1/2" cement board, 1 layer'
    assert double["Board SF"] == 216 and double["Studs"] == 10 and double["Track LF"] == 24
    assert "counted once" in double["Note"]
    assert masonry["Side A"] == masonry["Side B"] == "No board" and masonry["Board SF"] == 0
    assert "No scale" in unscaled["Note"] and unscaled["Board SF"] == 0

    total = walls["TOTAL"]
    floors = _rows(book["By sheet"])
    project = floors["PROJECT TOTAL"]
    for column in ("Length LF", "Wall SF", "Board SF", "Studs", "Track LF"):
        assert total[column] == pytest.approx(project[column])
        assert floors["A-101"][column] + floors["A-102"][column] == pytest.approx(project[column])
    assert project["Length LF"] == 77 and project["Walls"] == 5
    summary = _rows(book["Summary"])
    assert summary["TOTAL"]["Board SF"] == project["Board SF"] == 1036
    assert summary["TOTAL"]["Board sheets"] == project["Board sheets"]
    assert summary["2A partition"]["Tag"] == "2A" and summary["2A partition"]["Heights"] == "4'-0\" / 9'-0\" / 10'-0\""
    boards = _rows(book["Boards"])
    assert boards["TOTAL (walls)"]["Board SF"] == 1036
    assert boards['1/2" cement board']["Board SF"] == 108


def test_excel_is_the_qa_template(db):
    book = load_workbook(io.BytesIO(reports.export_xlsx("p", db, USER).body))
    assert book.sheetnames == ["Cover", "Summary", "Walls", "By sheet", "Boards", "Items", "QA check", "Project"]
    assert book["Cover"]._images  # our logo
    cover = [cell for row in book["Cover"].iter_rows(values_only=True) for cell in row if cell]
    for expected in ("Drywall takeoff - QA submission", "Demo job", "e@x.test", "Plans taken off", "A-101", "NO",
                     "Estimator", "QA reviewer", "QA result"):
        assert expected in cover, expected
    for name in ("Summary", "Walls", "By sheet", "Boards", "QA check"):
        header = [cell.value for cell in book[name][HEADER_ROW]]
        assert header[-2:] == ["QA status", "QA comment"], name
        assert book[name].data_validations.dataValidation, name
    checks = {row["Check"]: row["System result"] for row in _rows(book["QA check"]).values() if row.get("Check")}
    assert checks["Scale verified on every plan taken off"] == "2 to check: A-101, A-102"
    assert checks["Every wall has a length (scale set)"] == "1 to check: W5"
    assert checks["Every wall type used has a legend tag"] == "Pass"
    assert checks["Wall tags match the legend / wall schedule"] == "By QA"


def test_every_pdf_page_carries_the_logo(db):
    with fitz.open(stream=reports.export_markup_pdf("p", False, db, USER).body, filetype="pdf") as doc:
        assert all(page.get_images() for page in doc)


def test_pdf_numbers_the_walls_and_prints_the_schedule(db):
    data = reports.export_markup_pdf("p", False, db, USER).body
    with fitz.open(stream=data, filetype="pdf") as doc:
        assert len(doc) >= 3  # two marked plans, then the schedule
        first, second = doc[0].get_text(), doc[1].get_text()
        assert "W1" in first and "W2" in first and "50.0 LF" in first
        assert "W3" in second and "W4" in second
        schedule = " ".join(" ".join(page.get_text() for page in list(doc)[2:]).split())
    for expected in ("Wall schedule", "W1", "W2", "W3", "W4", "W5", "2A", "3C", "(to deck)", "cement board",
                     "PROJECT TOTAL", "1,036", "No board", "no scale", "Board by material"):
        assert expected in schedule, expected
    assert "W6" not in schedule


def test_a_face_given_another_type_is_flagged_not_hidden(db):
    db.get(TakeoffItem, "w3b").classification_id = "c"
    db.commit()
    book = load_workbook(io.BytesIO(reports.export_xlsx("p", db, USER).body))
    walls = _rows(book["Walls"])
    assert len([k for k in walls if k.startswith("W")]) == 6
    assert any("count it as a second wall" in (walls[k]["Note"] or "") for k in walls if k.startswith("W"))
    assert walls["TOTAL"]["Length LF"] == _rows(book["By sheet"])["PROJECT TOTAL"]["Length LF"] == 89


def test_csv_ends_with_tag_and_heights(db):
    text = reports.export_csv("p", db, USER).body.decode("utf-8-sig")
    header, *rows = text.splitlines()
    assert header.startswith("Condition,Kind,Quantity") and header.endswith("Mud buckets,Tag,Heights")
    assert len(rows) == 2 and any(",2A," in row for row in rows)
