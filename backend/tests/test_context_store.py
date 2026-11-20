import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from app.core.context_db import ContextBase
from app.services.context import store
from app.services.context.models import ContextAsset, ContextDocument, ContextEntity, ContextPage, ContextReference, ContextText


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite://")

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    ContextBase.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _document(db, key="drawing", page_count=3, project="project"):
    store.ensure_document(db, document_id=key, project_id=project, filename=f"{key}.pdf", page_count=page_count,
                          original_path=f"/data/storage/{key}.pdf")


def _page(db, page_id, number, sheet, *, document_id="drawing", **fields):
    store.save_page_context(
        db, document_id=document_id, page_id=page_id, page_number=number, sheet_number=sheet, title=f"Sheet {sheet}",
        width=2400, height=1800, dpi=150, **fields,
    )
    db.commit()


def test_links_resolve_as_pages_arrive_without_crossing_pdf_boundaries(db):
    _document(db)
    _document(db, "other-revision", 1)
    _page(db, "outside", 1, "A-401.00", document_id="other-revision",
          entities=[{"kind": "wall_definition", "value": "WT-11"}])
    line = {"text": "Review detail A-401 and wall type WT-11", "box": [100, 20, 300, 40], "source": "pdf"}
    references = [
        {"kind": "sheet_callout", "target_sheet_number": "A-401", "text_index": 0, "evidence": line["text"]},
        {"kind": "pdf_go_to", "target_page_index": 2, "text_index": 0},
        {"kind": "wall_type_uses", "target_entity_kind": "wall_definition", "target_entity_value": "WT – 11",
         "text_index": 0},
    ]
    _page(db, "floor", 1, "A-101", texts=[line], categories=[{"kind": "Floor Plan", "text_index": 0}],
          references=references)
    before = store.page_detail(db, "drawing", "floor")
    assert store.document_summary(db, "drawing")["status"] == "indexing"
    assert all(ref["status"] == "pending" and ref["text_id"] == before["texts"][0]["id"]
               for ref in before["references"])

    _page(db, "detail", 2, "A-401.00", entities=[{"kind": "wall_definition", "value": "WT-11"}])
    _page(db, "notes", 3, "A-003", status="needs_ocr")
    done = store.page_detail(db, "drawing", "floor")
    resolved = {ref["kind"]: ref for ref in done["references"]}
    assert resolved["sheet_callout"]["target_page_id"] == "detail"
    assert resolved["pdf_go_to"]["target_page_id"] == "notes"
    assert resolved["wall_type_uses"]["target_entity_id"] == store.page_detail(db, "drawing", "detail")["entities"][0]["id"]
    assert all(ref["status"] == "resolved" for ref in resolved.values())
    assert [ref["id"] for ref in before["references"]] == [ref["id"] for ref in done["references"]]
    assert store.page_statuses(db, "drawing") == {"floor": "ready", "detail": "ready", "notes": "needs_ocr"}
    assert store.document_summary(db, "drawing")["status"] == "partial"


def test_page_retry_keeps_ids_search_and_scope_and_tracks_ambiguous_references(db):
    _document(db)
    first = {"text": "Partition WT ‑ 11", "source": "pdf", "box": [1, 2, 3, 4]}
    entities = [{"kind": "wall_tag", "value": "WT-11", "text_index": 0}]
    links = [{"kind": "detail_reference", "target_sheet_number": "A401", "text_index": 0}]
    fields = {"texts": [first], "entities": entities, "categories": ["floor_plan"], "references": links,
              "image_path": "/data/storage/floor.png", "thumbnail_path": "/data/storage/floor-thumb.png"}
    _page(db, "floor", 1, "A101", **fields)
    before = store.page_detail(db, "drawing", "floor")
    _page(db, "page-two", 2, "A-401.00")
    _page(db, "page-three", 3, "A-401")
    _page(db, "floor", 1, "A101", **fields)
    after = store.page_detail(db, "drawing", "floor")
    assert after["text_count"] == 1
    assert after["texts"][0]["id"] == before["texts"][0]["id"]
    assert after["entities"][0]["id"] == before["entities"][0]["id"]
    assert after["categories"][0]["id"] == before["categories"][0]["id"]
    assert after["references"][0]["id"] == before["references"][0]["id"]
    assert after["assets"] == before["assets"] and len(after["assets"]) == 2
    assert store_count(db, ContextAsset) == 3
    assert db.get(ContextAsset, store.document_summary(db, "drawing")["original_pdf_id"]).kind == "original_pdf"
    assert after["references"][0]["status"] == "ambiguous"
    assert after["references"][0]["target_page_id"] is None
    assert store.document_summary(db, "drawing")["status"] == "ready"
    assert store.search_document(db, ["drawing"], "WT-11", category="Floor Plan")[0]["id"] == before["texts"][0]["id"]
    assert not store.search_document(db, ["some-other-document"], "Partition")
    assert not store.search_document(db, ["drawing"], "Partition", category="detail")
    assert store.page_detail(db, "some-other-document", "floor") is None
    assert [item["page_number"] for item in store.list_pages(db, "drawing", offset=1, limit=1)] == [2]


def test_document_and_project_cleanup_use_context_database_foreign_keys(db):
    _document(db, page_count=1)
    _document(db, key="second", page_count=1, project="other")
    _page(db, "first", 1, "A-101", texts=[{"text": "Wall type"}],
          entities=[{"kind": "wall_definition", "value": "WT-11", "text_index": 0}],
          references=[{"kind": "sheet_reference", "target_page_number": 1, "text_index": 0}])
    _page(db, "another", 1, "B-101", document_id="second", texts=[{"text": "General notes"}])
    store.delete_document(db, "drawing")
    db.commit()
    assert [store_count(db, table) for table in (ContextDocument, ContextPage, ContextText,
                                                 ContextEntity, ContextReference)] == [1, 1, 1, 0, 0]
    assert store.document_summary(db, "drawing") is None
    store.delete_project(db, "other")
    db.commit()
    assert store_count(db, ContextPage) == 0


def store_count(db, table):
    return db.scalar(select(func.count()).select_from(table))
