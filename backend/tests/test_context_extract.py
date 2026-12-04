import json
from types import SimpleNamespace

import cv2
import fitz
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import worker
from app.core.config import settings
from app.core.db import Base
from app.core import context_db
from app.models import Organization, PlanFile, Project, Sheet, User
from app.services.context import extract, indexing, models as context_models, store
from app.services.documents import ocr, ocr_fallback
from app.services.documents import pdf_processing as pdf


def _sheet(*, title="First Floor Plan", width=600, height=800):
    return Sheet(id="floor", project_id="project", file_id="pdf", page_index=0, number="A-101.00", title=title,
                 width=width, height=height, dpi=72, image_path="floor.png", thumb_path="thumb.png",
                 scale_source="none", scale_verified=False)


def test_keeps_all_page_lines_with_construction_evidence_and_native_link():
    with fitz.open() as pdf_file:
        page = pdf_file.new_page(width=1720, height=1260)
        pdf_file.new_page()
        page = pdf_file[0]
        page.insert_text((40, 30), "FIRST FLOOR PLAN")
        page.insert_text((40, 48), "General Notes")
        page.insert_text((40, 66), "Wall Type WT-11 gypsum board, 150 mm")
        page.insert_text((40, 85), "See sheet A-401.00")
        for index in range(100):
            page.insert_text((40, 105 + index * 10), f"Source note {index:02} " + "detail text " * 22, fontsize=8)
        page.insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(39, 70, 145, 90),
                          "page": 1, "to": fitz.Point(0, 0)})
        page.set_rotation(90)
        with fitz.open(stream=pdf_file.tobytes(), filetype="pdf") as original:
            payload = extract.extract_page_context(original[0], _sheet(width=1260, height=1720))

    assert len(payload["texts"]) == 104
    assert len(" ".join(row["text"] for row in payload["texts"])) > 25000
    assert payload["text_source"] == "pdf" and payload["metadata"]["pdf_rotation"] == 90
    assert {"floor_plan", "general_notes"} <= {row["kind"] for row in payload["categories"]}
    dimension = next(entry for entry in payload["entities"] if entry["value"] == "150 mm")
    assert payload["texts"][dimension["text_index"]]["box"] == dimension["box"]
    assert any(ref.get("target_entity_value") == "WT-11" for ref in payload["references"])
    assert any(ref.get("target_sheet_number") == "A-401.00" for ref in payload["references"])
    native = next(ref for ref in payload["references"] if ref["kind"] == "pdf_page_link")
    assert native["target_page_index"] == 1
    assert native["box"] == [1170.0, 39.0, 1190.0, 145.0]


def test_scanned_page_keeps_ocr_confidence_and_reports_unreadable_images(monkeypatch):
    with fitz.open() as pdf_file:
        page = pdf_file.new_page(width=600, height=800)
        raster = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 80), False)
        raster.clear_with(255)
        page.insert_image(page.rect, pixmap=raster)
        monkeypatch.setattr(extract, "ocr_enabled", lambda: False)
        missing = extract.extract_page_context(page, _sheet(), ocr_words=[])
        supplied = extract.extract_page_context(page, _sheet(), ocr_words=[
            {"text": "Wall type WT-12", "score": 0.92, "box": [20, 20, 110, 49]},
        ])

    assert missing["status"] == "needs_ocr" and not missing["texts"]
    assert supplied["status"] == "ok" and supplied["text_source"] == "ocr"
    assert supplied["texts"][0]["confidence"] == 0.92
    assert supplied["references"][0]["target_entity_value"] == "WT-12"


def test_context_retry_replaces_empty_ocr_cache_but_reuses_saved_words(tmp_path, monkeypatch):
    image_path = str(tmp_path / "scan.png")
    assert cv2.imwrite(image_path, np.full((20, 20, 3), 255, dtype=np.uint8))
    with open(ocr.cache_path(image_path), "w") as cache:
        json.dump([], cache)
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: True)
    calls = []
    words = [{"text": "Recovered OCR", "score": 0.93, "box": [1, 1, 12, 6]}]

    def read_image(image):
        calls.append(image.shape)
        return words

    monkeypatch.setattr(ocr, "ocr_image", read_image)
    assert ocr.sheet_ocr(image_path) == [] and calls == []
    assert ocr.sheet_ocr(image_path, retry_empty=True) == words
    assert ocr.sheet_ocr(image_path, retry_empty=True) == words
    assert calls == [(20, 20, 3)]


def test_retry_keeps_original_sheet_ids_and_renders_despite_context_outage(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(pdf, "SessionLocal", sessions)
    monkeypatch.setattr(pdf.settings, "storage_dir", str(tmp_path))
    monkeypatch.setattr(pdf.settings, "render_dpi", 72)
    monkeypatch.setattr(pdf.settings, "ocr_enabled", False)
    monkeypatch.setattr(pdf, "_start_context_capture", lambda *_: True)
    captures = []

    def first_write(_db, _read, sheet, _ocr):
        captures.append(sheet.id)
        return False

    monkeypatch.setattr(pdf, "_save_rendered_context", first_write)
    filename = tmp_path / "drawings.pdf"
    with fitz.open() as doc:
        for index in range(3):
            doc.new_page().insert_text((30, 30), f"Floor Plan {index + 1}")
        doc.save(filename)
    with sessions.begin() as db:
        db.add(Organization(id="org", name="Demo"))
        db.add(User(id="user", org_id="org", email="context-demo@example.invalid", name="Demo", password_hash="none"))
        db.add(Project(id="project", org_id="org", name="Fixture"))
        db.add(PlanFile(id="pdf", project_id="project", filename=filename.name, path=str(filename)))

    pdf.process_file("pdf")
    with sessions.begin() as db:
        plan = db.get(PlanFile, "pdf")
        pages = db.query(Sheet).filter_by(file_id="pdf").order_by(Sheet.page_index).all()
        expected = [sheet.id for sheet in pages]
        assert plan.status == "ready" and plan.pages_done == len(expected) == 3
        assert captures == expected[:1]
        pages[0].scale_source = "calibrated"
        pages[0].pixels_per_foot = 12

    def save_context(_db, _read, sheet, _ocr):
        captures.append(sheet.id)
        return True

    captures.clear()
    monkeypatch.setattr(pdf, "_save_rendered_context", save_context)
    pdf.process_file("pdf")
    with sessions() as db:
        pages = db.query(Sheet).filter_by(file_id="pdf").order_by(Sheet.page_index).all()
        assert [sheet.id for sheet in pages] == captures == expected
        assert pages[0].scale_source == "calibrated" and pages[0].pixels_per_foot == 12


def test_render_commits_context_to_a_separate_database_page_by_page(tmp_path, monkeypatch):
    source_engine = create_engine("sqlite://")
    context_engine = create_engine("sqlite://")
    Base.metadata.create_all(source_engine)
    context_db.ContextBase.metadata.create_all(context_engine)
    source_sessions = sessionmaker(source_engine, expire_on_commit=False)
    context_sessions = sessionmaker(context_engine)
    monkeypatch.setattr(pdf, "SessionLocal", source_sessions)
    monkeypatch.setattr(context_db, "ContextSessionLocal", context_sessions)
    monkeypatch.setattr(context_db, "init_context_database", lambda: True)
    monkeypatch.setattr(indexing, "SessionLocal", source_sessions)
    monkeypatch.setattr(indexing, "ContextSessionLocal", context_sessions)
    monkeypatch.setattr(indexing, "init_context_database", lambda: True)
    monkeypatch.setattr(pdf.settings, "storage_dir", str(tmp_path))
    monkeypatch.setattr(pdf.settings, "render_dpi", 72)
    monkeypatch.setattr(extract, "ocr_enabled", lambda: True)
    ocr_calls = []

    def context_ocr(image_path, run=True, *, retry_empty=False):
        if not run:
            return None
        ocr_calls.append((image_path, retry_empty))
        return [{"text": "Embedded image note", "score": 0.91, "box": [45, 75, 180, 90]}]

    monkeypatch.setattr(extract, "sheet_ocr", context_ocr)
    filename = tmp_path / "source.pdf"
    with fitz.open() as doc:
        doc.new_page()
        doc.new_page()
        doc[0].insert_text((40, 40), "Floor Plan")
        doc[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(35, 25, 145, 46),
                            "page": 1, "to": fitz.Point(0, 0)})
        raster = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 80), False)
        raster.clear_with(255)
        doc[1].insert_image(doc[1].rect, pixmap=raster)
        doc[1].insert_text((40, 40), "General Notes: gypsum board")
        doc.save(filename)
    with source_sessions.begin() as db:
        db.add(Organization(id="org", name="Demo"))
        db.add(Project(id="project", org_id="org", name="Fixture"))
        db.add(PlanFile(id="pdf", project_id="project", filename=filename.name, path=str(filename)))

    saved = []
    save_page = store.save_page_context

    def observe_commit(context, **payload):
        with source_sessions() as source:
            assert source.get(PlanFile, "pdf").pages_done == payload["page_number"]
        saved.append(payload["page_id"])
        return save_page(context, **payload)

    monkeypatch.setattr(store, "save_page_context", observe_commit)
    pdf.process_file("pdf")

    with context_sessions() as context:
        pages = context.query(context_models.ContextPage).order_by(context_models.ContextPage.page_number).all()
        ref = context.query(context_models.ContextReference).filter_by(kind="pdf_page_link").one()
        assert [page.id for page in pages] == saved
        assert [page.full_text for page in pages] == ["Floor Plan", "General Notes: gypsum board"]
        assert ref.source_page_id == saved[0] and ref.target_page_id == saved[1] and ref.status == "resolved"
        assert pages[1].status == "needs_ocr" and not ocr_calls
        ocr_image = pages[1].image_path
    assert "context_pages" not in Base.metadata.tables

    monkeypatch.setattr(store, "save_page_context", save_page)
    queued = []
    monkeypatch.setattr(worker, "retry_page_ocr_task",
                        SimpleNamespace(delay=lambda sheet_id, limit: queued.append((sheet_id, limit))))
    indexing.index_saved_pdf("pdf")  # indexing never runs OCR: the page's OCR is queued instead
    assert queued == [(saved[1], settings.ocr_page_timeout_s)] and ocr_calls == []
    with context_sessions() as context:
        assert context.get(context_models.ContextPage, saved[1]).status == "needs_ocr"

    # The queued OCR task then reads the page (the read itself is stubbed) and saves the page's context again.
    words = [{"text": "Embedded image note", "score": 0.91, "box": [45, 75, 180, 90]}]
    monkeypatch.setattr(ocr, "reread_sheet", lambda image_path, timeout_s: words)
    with source_sessions() as source:
        ocr_fallback.retry_page(source, source.get(Sheet, saved[1]), settings.ocr_page_timeout_s)
    with context_sessions() as context:
        page = context.get(context_models.ContextPage, saved[1])
        assert page.status == "ok" and "Embedded image note" in page.full_text
    assert ocr_calls == []  # the read ran in the OCR task, not through the indexing's OCR call


def _grid_page(pdf_file, rows):
    page = pdf_file.new_page(width=900, height=700)
    page.insert_text((40, 40), "WALL TYPE SCHEDULE")
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            rect = fitz.Rect(40 + c * 150, 60 + r * 30, 190 + c * 150, 90 + r * 30)
            page.draw_rect(rect)
            page.insert_text((rect.x0 + 5, rect.y0 + 20), cell, fontsize=9)
    return page


def test_heights_elevations_fire_ratings_and_tables_are_saved_with_their_source_lines():
    with fitz.open() as pdf_file:
        page = _grid_page(pdf_file, [["TYPE", "HEIGHT", "RATING"], ["A1", "9'-0\" A.F.F.", "1 HR"], ["B2", "12'-0\"", "2 HR"]])
        page.insert_text((40, 300), "CLG HT 9'-0\" A.F.F.")
        page.insert_text((40, 320), "EL. 76.04")
        payload = extract.extract_page_context(page, _sheet())

    kinds = {entry["kind"] for entry in payload["entities"]}
    assert {"height", "elevation", "fire_rating", "table"} <= kinds
    height = next(e for e in payload["entities"] if e["kind"] == "height" and "CLG" in e["metadata"]["line"])
    assert height["value"].startswith("9'-0") and payload["texts"][height["text_index"]]["box"] == height["box"]
    rows = [row for row in payload["texts"] if row.get("kind") == "table_row"]
    assert [row["text"] for row in rows][1] == "A1 | 9'-0\" A.F.F. | 1 HR"
    table = next(e for e in payload["entities"] if e["kind"] == "table")
    assert table["metadata"]["header"] == ["TYPE", "HEIGHT", "RATING"]
    assert payload["metadata"]["extractor_version"] == extract.EXTRACTOR_VERSION


def test_a_drawing_page_whose_text_is_outlined_runs_ocr_on_its_own(monkeypatch):
    with fitz.open() as pdf_file:
        page = pdf_file.new_page(width=1000, height=800)
        page.insert_text((40, 40), "A-101")
        for index in range(900):  # text converted to curves leaves a big drawing and almost no text layer
            page.draw_line((10 + index % 90, 100 + index // 2), (30 + index % 90, 110 + index // 2))
        calls = []

        def run(image_path, run=True, *, retry_empty=False):
            calls.append(run)
            return [{"text": "Wall height 9'-0\"", "score": 0.9, "box": [300, 300, 420, 320]}] if run else None

        monkeypatch.setattr(extract, "ocr_enabled", lambda: True)
        monkeypatch.setattr(extract, "sheet_ocr", run)
        payload = extract.extract_page_context(page, _sheet(), allow_ocr=True)

    assert calls == [True] and payload["status"] == "ok" and payload["text_source"] == "pdf_and_ocr"
    assert any(e["kind"] == "height" for e in payload["entities"])


def test_a_plain_text_page_is_not_sent_to_ocr(monkeypatch):
    with fitz.open() as pdf_file:
        page = pdf_file.new_page()
        page.insert_text((40, 40), "Cover page")
        monkeypatch.setattr(extract, "sheet_ocr", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no OCR")))
        assert extract.extract_page_context(page, _sheet(), allow_ocr=True)["status"] == "ok"


def test_ocr_text_inside_a_picture_stays_linked_to_that_picture(monkeypatch):
    with fitz.open() as pdf_file:
        page = pdf_file.new_page(width=600, height=800)
        raster = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 80), False)
        raster.clear_with(255)
        page.insert_image(fitz.Rect(0, 0, 600, 800), pixmap=raster)
        monkeypatch.setattr(extract, "ocr_enabled", lambda: False)
        payload = extract.extract_page_context(page, _sheet(), ocr_words=[
            {"text": "Wall type WT-12", "score": 0.9, "box": [20, 20, 110, 49]}])

    assert any(e["kind"] == "image" and e["value"] == "p1-image-1" for e in payload["entities"])
    link = next(r for r in payload["references"] if r["kind"] == "text_in_image")
    assert link["target_entity_value"] == "p1-image-1" and payload["texts"][link["text_index"]]["source"] == "ocr"


def test_section_marks_link_a_plan_to_its_section_sheet_and_floor_heights_bind_to_their_levels():
    def text(page, x, y, value, rotate=0):
        page.insert_text((x, y), value, fontsize=9, rotate=rotate)

    with fitz.open() as pdf_file:
        plan = pdf_file.new_page(width=1000, height=800)
        text(plan, 300, 300, "1")
        text(plan, 300, 312, "A-301")
        text(plan, 100, 100, "SEE A-501 FOR DETAILS")
        text(plan, 800, 770, "A-102")  # the plan's own number in its title block is not a link
        section = pdf_file.new_page(width=1000, height=800)
        for label, y in (("CELLAR", 700), ("1ST FL.", 500), ("2ND FL.", 300), ("ROOF", 100)):
            text(section, 100, y, label)
        for value, y in (("10'-0\"", 620), ("14'-10\"", 420), ("10'-0\"", 220)):
            text(section, 200, y, value, rotate=90)
        plan = pdf_file[0]  # a page object is invalidated when another page is added
        found = extract.extract_page_context(plan, _sheet(width=1000, height=800))
        sections = extract.extract_page_context(section, _sheet(width=1000, height=800), allow_ocr=False)

    marks = [r for r in found["references"] if r["kind"] == "section_reference"]
    assert [(r["target_sheet_number"], r["label"]) for r in marks] == [("A-301", "1/A-301")]
    assert any(r.get("target_sheet_number") == "A-501" for r in found["references"])
    assert not any(r.get("target_sheet_number") == "A-102" for r in found["references"])
    heights = [(e["metadata"]["from_level"], e["metadata"]["to_level"], e["value"])
               for e in sections["entities"] if e["kind"] == "floor_height"]
    assert heights == [("CELLAR", "1ST FL.", "10'-0\""), ("1ST FL.", "2ND FL.", "14'-10\""), ("2ND FL.", "ROOF", "10'-0\"")]


def test_a_second_vertical_dimension_in_a_floor_is_kept_as_a_ceiling_candidate_and_ceiling_notes_are_labelled():
    def text(page, x, y, value, rotate=0):
        page.insert_text((x, y), value, fontsize=9, rotate=rotate)

    with fitz.open() as pdf_file:
        section = pdf_file.new_page(width=1000, height=800)
        for label, y in (("1ST FL.", 700), ("2ND FL.", 500), ("3RD FL.", 300)):
            text(section, 100, y, label)
        for value, y in (("14'-10\"", 620), ("10'-0\"", 420)):
            text(section, 200, y, value, rotate=90)
        text(section, 300, 640, "9'-6 3/4\"", rotate=90)   # inside the first floor
        text(section, 300, 440, "10'-0\"", rotate=90)      # same as the floor-to-floor value: not a new candidate
        text(section, 300, 590, "3'-0\"", rotate=90)       # a door: too short to be a ceiling height
        text(section, 500, 100, "CLG HT 9'-0\" A.F.F.")
        payload = extract.extract_page_context(section, _sheet(width=1000, height=800), allow_ocr=False)

    candidates = [(e["metadata"]["from_level"], e["value"]) for e in payload["entities"] if e["kind"] == "floor_dimension"]
    assert candidates == [("1ST FL.", "9'-6 3/4\"")]
    assert [e["value"] for e in payload["entities"] if e["kind"] == "ceiling_height"] == ["9'-0\""]


def test_a_stacked_inch_fraction_is_rebuilt_from_its_numerator_and_denominator():
    with fitz.open() as pdf_file:
        page = pdf_file.new_page(width=800, height=400)
        page.insert_text((40, 100), "PROPOSED BUILDING HEIGHT = 84'-103", fontsize=20)
        page.insert_text((40, 200), "WIDTH 5'-61", fontsize=20)
        page.insert_text((40, 300), "KEEP 12'-0\" AND 3\" AND 84'-103 ALONE", fontsize=12)
        words = {w[4]: fitz.Rect(w[:4]) for w in page.get_text("words")}
        main, narrow = words["84'-103"], words["5'-61"]
        page.insert_text((main.x1 - 9, main.y1 - 1), '4"', fontsize=9)    # denominator drawn on the numerator's end
        page.insert_text((narrow.x1 - 9, narrow.y1 - 1), '2"', fontsize=9)
        payload = extract.extract_page_context(page, _sheet(width=800, height=400), allow_ocr=False)

    lines = [row["text"] for row in payload["texts"]]
    assert "PROPOSED BUILDING HEIGHT = 84'-10 3/4\"" in lines and "WIDTH 5'-6 1/2\"" in lines
    assert not any(line in ('4"', '2"') for line in lines)                  # the stray denominators are gone
    assert "KEEP 12'-0\" AND 3\" AND 84'-103 ALONE" in lines                  # nothing near them: left untouched
    assert {"84'-10 3/4\"", "5'-6 1/2\""} <= {e["value"] for e in payload["entities"] if e["kind"] == "dimension"}


def test_a_dimension_longer_than_one_storey_is_not_taken_as_a_floor_height():
    def text(page, x, y, value, rotate=0):
        page.insert_text((x, y), value, fontsize=9, rotate=rotate)

    with fitz.open() as pdf_file:
        section = pdf_file.new_page(width=1000, height=800)
        for label, y in (("1ST FL.", 700), ("2ND FL.", 500), ("3RD FL.", 300)):
            text(section, 100, y, label)
        text(section, 200, 620, "74'-10 3/4\"", rotate=90)   # the overall height of the building, drawn beside the levels
        text(section, 200, 420, "10'-0\"", rotate=90)
        payload = extract.extract_page_context(section, _sheet(width=1000, height=800), allow_ocr=False)

    heights = [(e["metadata"]["from_level"], e["value"]) for e in payload["entities"] if e["kind"] == "floor_height"]
    assert heights == [("2ND FL.", "10'-0\"")]


# ---- heights worked out from the printed levels of a section ----

def _lines_at(*rows):
    return [{"text": text, "box": [x, y, x + w, y + 29]} for text, x, y, w in rows]


def test_floor_to_deck_and_to_ceiling_are_worked_out_from_the_printed_levels():
    """Real section of a one-storey building (A-210): T.O. SLAB 71'-8", B.O. CEILING 79'-8", B.O. STEEL 80'-7 1/2", with
    the value printed just under each label. The drawing prints the ceiling height (8'-0") but never the deck height."""
    from app.services.context.extract import _level_heights

    lines = _lines_at(("T.O. SLAB", 2276, 2444, 126), ("71' - 8\"", 2321, 2471, 81),
                      ("B.O. CEILING", 2237, 1844, 165), ("79' - 8\"", 2321, 1872, 81),
                      ("T.O. SLAB", 4551, 2444, 125), ("71' - 8\"", 4596, 2471, 81),
                      ("B.O. STEEL", 4533, 1772, 143), ("80' - 7 1/2\"", 4552, 1800, 125))
    found = {(entity["metadata"]["label"], entity["value"]) for entity in _level_heights(lines)}
    assert found == {("floor to ceiling", "8'-0\""), ("floor to deck", "8'-11 1/2\"")}
    entity = [e for e in _level_heights(lines) if e["value"] == "8'-11 1/2\""][0]
    assert entity["kind"] == "computed_height" and entity["metadata"]["computed"] is True
    assert "80' - 7 1/2\"" in entity["metadata"]["line"] and "71' - 8\"" in entity["metadata"]["line"]


def test_level_marks_in_decimal_feet_a_tall_building_and_titles_are_handled():
    from app.services.context.extract import _level_heights, _level_marks

    decimal = _lines_at(("T.O. SLAB EL. 71.65'", 100, 100, 300), ("U/S DECK EL. 80.40'", 100, 400, 300))
    assert [e["value"] for e in _level_heights(decimal)] == ["8'-9\""]
    storeys = _lines_at(("FIN. FLR. EL. 100'-0\"", 100, 100, 300), ("FIN. FLR. EL. 112'-6\"", 100, 500, 300),
                        ("B.O. DECK EL. 124'-0\"", 100, 900, 300))
    assert [e["value"] for e in _level_heights(storeys)] == ["11'-6\""]  # paired with the nearest floor under it
    assert _level_marks(_lines_at(("FLOOR PLAN 1/2\" = 1'-0\"", 100, 100, 300))) == []  # a drawing title is not a level
    assert _level_heights(_lines_at(("T.O. SLAB 71'-8\"", 100, 100, 200), ("B.O. CEILING 72'-0\"", 100, 300, 200))) == []  # 4 in: not a room


def test_a_level_without_a_printed_elevation_gives_nothing():
    from app.services.context.extract import _level_heights

    assert _level_heights(_lines_at(("T.O. SLAB", 100, 100, 120), ("B.O. STEEL", 100, 400, 120))) == []
