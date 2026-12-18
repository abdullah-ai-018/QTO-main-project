import fitz
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core import context_db
from app.core.config import settings
from app.core.db import Base
from app.models import ContextDeletion, Organization, PlanFile, Project, Sheet
from app.services.context import indexing, store


def test_retry_indexes_an_existing_pdf_and_cleans_up_its_context(monkeypatch, tmp_path):
    main_engine = create_engine("sqlite://")
    Base.metadata.create_all(main_engine)
    primary = sessionmaker(bind=main_engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "SessionLocal", primary)

    path = tmp_path / "sheets.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((50, 100), "FLOOR PLAN - SEE SHEET A-401.00")
        pdf.new_page().insert_text((50, 100), "WALL SCHEDULE - GYPSUM BOARD")
        pdf.save(path)
    with primary.begin() as db:
        db.add_all([Organization(id="org", name="Example"), Project(id="project", org_id="org", name="Example"),
                    PlanFile(id="pdf", project_id="project", filename="sheets.pdf", path=str(path),
                             status="ready", page_count=2, pages_done=2)])
        for i, number in enumerate(("A-101.00", "A-401.00")):
            db.add(Sheet(id=f"page-{i+1}", project_id="project", file_id="pdf", page_index=i,
                         number=number, image_path=f"{i}.png", thumb_path=f"{i}-thumb.png",
                         width=595, height=842, dpi=72))

    indexing.index_saved_pdf("pdf")
    with secondary() as db:
        summary = store.document_summary(db, "pdf")
        assert summary["ready_pages"] == summary["page_count"] == 2
        record = store.page_detail(db, "pdf", "page-1")
        assert record["texts"][0]["text"] == "FLOOR PLAN - SEE SHEET A-401.00"
        assert record["references"][0]["target_page_id"] == "page-2"
    indexing.index_saved_pdf("pdf")
    with secondary() as db:
        assert store.page_detail(db, "pdf", "page-1")["texts"][0]["id"] == record["texts"][0]["id"]
    seen = []
    original_index = indexing._index_sheet
    def indexed(source, context, file_id, page, sheet):
        seen.append(sheet.id)
        return original_index(source, context, file_id, page, sheet)
    monkeypatch.setattr(indexing, "_index_sheet", indexed)
    assert indexing.index_saved_pdf("pdf", force=True, page_ids=["page-2"])
    assert seen == ["page-2"]
    with secondary() as db:
        assert store.page_detail(db, "pdf", "page-1")["texts"][0]["id"] == record["texts"][0]["id"]

    with primary.begin() as db:
        indexing.remember_context_deletion(db, "document", "pdf")
        db.delete(db.get(PlanFile, "pdf"))
    indexing.purge_deleted_context()
    with secondary() as db:
        assert store.document_summary(db, "pdf") is None
    with primary() as db:
        assert db.query(ContextDeletion).count() == 0


def test_pages_saved_by_an_older_extractor_are_indexed_again(monkeypatch, tmp_path):
    from sqlalchemy import update

    from app.services.context import extract
    from app.services.context.models import ContextPage

    main_engine = create_engine("sqlite://")
    Base.metadata.create_all(main_engine)
    primary = sessionmaker(bind=main_engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "SessionLocal", primary)
    path = tmp_path / "sheets.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((50, 100), "CLG HT 9'-0\" A.F.F.")
        pdf.save(path)
    with primary.begin() as db:
        db.add_all([Organization(id="org", name="Example"), Project(id="project", org_id="org", name="Example"),
                    PlanFile(id="pdf", project_id="project", filename="sheets.pdf", path=str(path),
                             status="ready", page_count=1, pages_done=1),
                    Sheet(id="page-1", project_id="project", file_id="pdf", page_index=0, number="A-101.00",
                          image_path="0.png", thumb_path="0-thumb.png", width=595, height=842, dpi=72)])
    indexing.index_saved_pdf("pdf")
    with secondary() as db:
        assert store.stale_pages(db, "pdf", extract.EXTRACTOR_VERSION) == set()
        db.execute(update(ContextPage).values(details={"extractor_version": 1}))
        db.commit()
        assert store.stale_pages(db, "pdf", extract.EXTRACTOR_VERSION) == {"page-1"}
    indexing.index_saved_pdf("pdf")
    with secondary() as db:
        assert store.stale_pages(db, "pdf", extract.EXTRACTOR_VERSION) == set()
        assert any(e["kind"] == "height" for e in store.page_detail(db, "pdf", "page-1")["entities"])
