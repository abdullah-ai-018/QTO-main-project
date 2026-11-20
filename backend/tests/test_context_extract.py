import json

import cv2
import fitz
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.db import Base
from app.core import context_db
from app.models import Organization, PlanFile, Project, Sheet, User
from app.services.context import extract, indexing, models as context_models, store
from app.services.documents import ocr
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
    assert supplied["status"] == "ready" and supplied["text_source"] == "ocr"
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

    def first_write(_db, _page, sheet, _ocr):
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

    def save_context(_db, _page, sheet, _ocr):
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
    indexing.index_saved_pdf("pdf")
    with context_sessions() as context:
        page = context.get(context_models.ContextPage, saved[1])
        assert page.status == "ready" and "Embedded image note" in page.full_text
    assert ocr_calls == [(ocr_image, True)]
