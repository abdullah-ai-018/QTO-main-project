"""The flooring download: its own rows, in its own units, with the unconfirmed assumptions listed beside them."""

import io
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.trades.flooring import export as flooring_export


@pytest.fixture
def project():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([Organization(id="org", name="Org"), User(id="u", org_id="org", email="e@x.test", password_hash="x"),
                    Project(id="p", org_id="org", name="Lake Grove"),
                    PlanFile(id="f", project_id="p", filename="f.pdf", path="f.pdf", status="ready", page_count=1),
                    Sheet(id="s", project_id="p", file_id="f", page_index=0, number="A-6", image_path="i",
                          thumb_path="t", width=100, height=100, dpi=72, pixels_per_foot=10.0, scale_verified=True)])
        db.add_all([
            Classification(id="floor", project_id="p", name="Porcelain tile", kind="area", trade="flooring", tag="floor"),
            Classification(id="base", project_id="p", name="Rubber base", kind="linear", trade="flooring", tag="wall_base"),
            Classification(id="sill", project_id="p", name="Entry saddle", kind="count", trade="flooring",
                           tag="exterior_threshold"),
            Classification(id="empty", project_id="p", name="Carpet, not drawn yet", kind="area", trade="flooring",
                           tag="floor"),
            Classification(id="wall", project_id="p", name="Wall 2A", kind="linear", trade="drywall"),
        ])
        db.add_all([
            TakeoffItem(id="a1", sheet_id="s", classification_id="floor", kind="area", points=[[0, 0], [10, 0], [10, 10]],
                        quantity=120.5),
            TakeoffItem(id="a2", sheet_id="s", classification_id="floor", kind="area", points=[[0, 0], [5, 0], [5, 5]],
                        quantity=80.25),
            TakeoffItem(id="b1", sheet_id="s", classification_id="base", kind="linear", points=[[0, 0], [40, 0]],
                        quantity=44.0),
            TakeoffItem(id="t1", sheet_id="s", classification_id="sill", kind="count", points=[[3, 3]], quantity=1),
            TakeoffItem(id="t2", sheet_id="s", classification_id="sill", kind="count", points=[[9, 9]], quantity=1),
            TakeoffItem(id="gone", sheet_id="s", classification_id="floor", kind="area", points=[[0, 0], [9, 9], [9, 0]],
                        quantity=999.0, deleted_at=datetime.now(UTC)),
            TakeoffItem(id="d1", sheet_id="s", classification_id="wall", kind="linear", points=[[0, 0], [20, 0]],
                        quantity=500.0),
        ])
        db.commit()
        yield db, db.get(Project, "p")


def test_each_condition_is_totalled_in_the_unit_it_is_billed_in(project):
    db, p = project
    rows = {r["condition"]: r for r in flooring_export.summary_rows(db, p)}
    assert rows["Porcelain tile"]["quantity"] == 200.75 and rows["Porcelain tile"]["unit"] == "SF"  # deleted left out
    assert rows["Rubber base"]["quantity"] == 44.0 and rows["Rubber base"]["unit"] == "LF"
    assert rows["Entry saddle"]["quantity"] == 2 and rows["Entry saddle"]["unit"] == "EA"  # counted, not measured
    assert all(r["trade"] == "flooring" for r in rows.values())


def test_the_download_never_carries_another_trades_work(project):
    db, p = project
    rows = flooring_export.summary_rows(db, p)
    assert "Wall 2A" not in {r["condition"] for r in rows}
    assert 500.0 not in {r["quantity"] for r in rows}


def test_a_condition_nobody_has_drawn_yet_is_left_out_of_the_summary(project):
    db, p = project
    assert "Carpet, not drawn yet" not in {r["condition"] for r in flooring_export.summary_rows(db, p)}


def test_the_excel_lists_the_quantities_and_the_assumptions_on_their_own_sheet(project):
    db, p = project
    data, media, name = flooring_export.export(db, p, None, "xlsx")
    assert name == "Lake_Grove_flooring_takeoff.xlsx" and media.endswith("spreadsheetml.sheet")

    book = load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["Flooring", "Assumptions"]
    rows = list(book["Flooring"].values)
    assert rows[0] == ("Condition", "Type", "Kind", "Quantity", "Unit", "Pieces", "Note", "Waste %", "Total with waste", "Attic stock")
    assert ("Porcelain tile", "Floor finish", "area", 200.75, "SF", 2, None, 10, round(200.75 * 1.1, 2), 0) in rows
    assert ("Carpet, not drawn yet", "Floor finish", "area", 0, "SF", 0, None, 10, 0, 0) in rows  # nothing looks forgotten

    notes = "\n".join(str(c) for row in book["Assumptions"].values for c in row if c)
    assert "porcelain tile" in notes and "Division 08" in notes and "6'-8\"" in notes
    assert "Confirm each of these" in notes


def test_the_csv_holds_the_same_rows(project):
    db, p = project
    data, media, name = flooring_export.export(db, p, None, "csv")
    text = data.decode("utf-8").lstrip("\ufeff")
    assert name.endswith("_flooring_takeoff.csv") and media.startswith("text/csv")
    assert text.splitlines()[0] == "Condition,Type,Kind,Quantity,Unit,Pieces,Note,Waste %,Total with waste,Attic stock"
    assert "Porcelain tile,Floor finish,area,200.75,SF,2," in text


def test_the_pdf_says_plainly_that_it_is_not_built_rather_than_sending_an_empty_file(project):
    db, p = project
    with pytest.raises(HTTPException) as refused:
        flooring_export.export(db, p, None, "pdf")
    assert refused.value.status_code == 409 and "not built yet" in refused.value.detail


def test_work_drawn_on_a_sheet_with_no_scale_is_reported_unmeasured_not_counted_as_nothing(project):
    """A nought would read as "there is no floor here". The estimator must see that a piece could not be measured."""
    db, p = project
    unscaled = Sheet(id="s2", project_id="p", file_id="f", page_index=1, number="A-7", image_path="i", thumb_path="t",
                     width=100, height=100, dpi=72, pixels_per_foot=None)
    db.add(unscaled)
    db.add(TakeoffItem(id="a3", sheet_id="s2", classification_id="floor", kind="area",
                       points=[[0, 0], [9, 0], [9, 9]], quantity=None))
    db.commit()

    row = next(r for r in flooring_export.summary_rows(db, p) if r["condition"] == "Porcelain tile")
    assert row["quantity"] == 200.75 and row["items"] == 3  # the known feet, and the piece is not hidden
    assert row["details"]["unmeasured_pieces"] == 1

    text = flooring_export.export(db, p, None, "csv")[0].decode("utf-8")
    assert "1 of them could not be measured: that sheet has no scale set" in text


def test_wall_tile_is_the_traced_length_times_its_height(project):
    db, p = project
    db.add(Classification(id="tile", project_id="p", name="Restroom tile", kind="linear", trade="flooring",
                          tag="wall_tile", height_ft=7.0))
    db.add(TakeoffItem(id="w1", sheet_id="s", classification_id="tile", kind="linear", points=[[0, 0], [100, 0]],
                       quantity=10.0))
    db.commit()
    row = next(r for r in flooring_export.summary_rows(db, p) if r["condition"] == "Restroom tile")
    assert row["quantity"] == 70.0 and row["unit"] == "SF" and "7.00 ft" in row["note"]


def test_work_that_can_not_be_measured_is_blank_not_nought(project):
    db, p = project
    db.add(TakeoffItem(id="u1", sheet_id="s", classification_id="empty", kind="area",
                       points=[[0, 0], [5, 0], [5, 5]], quantity=None))
    db.commit()
    row = next(r for r in flooring_export.summary_rows(db, p) if r["condition"] == "Carpet, not drawn yet")
    assert row["quantity"] is None and "no scale" in row["note"]


def test_a_condition_name_can_not_run_as_a_formula_and_odd_project_names_download(project):
    db, p = project
    db.get(Classification, "floor").name = '=HYPERLINK("x")'
    p.name = 'Lake Grove \u2014 "Ph 2"'
    db.commit()
    data, _, filename = flooring_export.export(db, p, None, "csv")
    assert "'=HYPERLINK" in data.decode("utf-8-sig")
    assert filename == "Lake_Grove_Ph_2_flooring_takeoff.csv"
