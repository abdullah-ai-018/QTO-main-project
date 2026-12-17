"""Meaning search: pages are cut into chunks, embedded once, and found by what a question means."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import pytest

from app.core.context_db import ContextBase
from app.services.context import models as cm
from app.services.context import semantic
from app.services.context import store


@pytest.fixture(autouse=True)
def vector_dimensions(monkeypatch):
    monkeypatch.setattr(semantic.settings, "embedding_dims", 4)

TOPICS = {"gypsum": 0, "sheetrock": 0, "drywall": 0, "board": 0, "height": 1, "tall": 1, "floor-to-floor": 1,
          "door": 2, "hardware": 2}


def fake_embed(texts, task):
    """Words with the same meaning share a dimension, like a real embedding model does."""
    vectors = []
    for text in texts:
        vector = [0.01, 0.01, 0.01, 0.01]
        for word in text.lower().replace(",", " ").split():
            if word in TOPICS:
                vector[TOPICS[word]] += 1
        vectors.append(vector)
    return vectors, {"provider": "gemini", "model": "gemini-embedding-2", "input_tokens": 10 * len(texts), "output_tokens": 0}


def _context():
    engine = create_engine("sqlite://")
    ContextBase.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(cm.ContextDocument(id="doc", project_id="p", filename="plans.pdf", page_count=2))
    for number, sheet, lines in ((1, "A-401", ["WALL TYPES", "5/8 GYPSUM BOARD EACH SIDE"]),
                                 (2, "A-301", ["BUILDING SECTION", "FLOOR-TO-FLOOR 10'-0\""])):
        db.add(cm.ContextPage(id=f"page{number}", document_id="doc", page_number=number, sheet_number=sheet, title="",
                              status="ready", width=100, height=100, dpi=72))
        for position, line in enumerate(lines):
            db.add(cm.ContextText(id=f"t{number}{position}", page_id=f"page{number}", position=position, text=line,
                                  search_text=line.lower(), source="pdf"))
    db.commit()
    return db


def test_pages_are_embedded_once_and_found_by_meaning(monkeypatch):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    monkeypatch.setattr(semantic, "configured", lambda: True)
    db = _context()
    assert semantic.missing(db, ["doc"]) == ["doc"]
    usage = semantic.embed_document(db, "doc")
    assert usage["chunks"] == 2 and semantic.missing(db, ["doc"]) == []
    assert semantic.embed_document(db, "doc") is None                       # nothing new: no second payment

    hits, usage = semantic.search(db, ["doc"], "what sheetrock goes on the wall?")   # no word shared with the page
    assert hits[0]["page_number"] == 1 and "GYPSUM" in hits[0]["text"] and usage["model"] == "gemini-embedding-2"
    hits, _ = semantic.search(db, ["doc"], "how tall is a storey, the height?")
    assert hits[0]["page_number"] == 2
    hits, _ = semantic.search(db, ["doc"], "door hardware")                  # nothing about it: nothing returned
    assert hits == []


def test_long_pages_are_cut_into_short_chunks_of_whole_lines():
    chunks = semantic._chunks(["x" * 300, "y" * 300, "z" * 300])
    assert len(chunks) == 2 and chunks[0] == "x" * 300 + " " + "y" * 300 and chunks[1] == "z" * 300



def _save_first_page(db, text="1/2 GYPSUM BOARD EACH SIDE"):
    store.save_page_context(db, document_id="doc", page_id="page1", page_number=1,
                           sheet_number="A-401", title="", width=100, height=100, dpi=72,
                           text_source="pdf", texts=[{"text": "WALL TYPES", "kind": "line"},
                                                    {"text": text, "kind": "line"}])
    db.commit()


def test_updated_page_invalidates_only_its_own_embeddings(monkeypatch):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    untouched = db.query(cm.ContextChunk).filter_by(page_id="page2").one().id
    _save_first_page(db)
    assert db.query(cm.ContextChunk).filter_by(page_id="page1").count() == 0
    assert semantic.missing(db, ["doc"]) == ["doc"]
    assert semantic.embed_document(db, "doc")["chunks"] == 1
    assert db.query(cm.ContextChunk).filter_by(page_id="page2").one().id == untouched
    hits, _ = semantic.search(db, ["doc"], "gypsum board")
    assert "1/2 GYPSUM" in hits[0]["text"] and "5/8" not in hits[0]["text"]
    _save_first_page(db)
    assert semantic.embed_document(db, "doc") is None


def test_legacy_stale_chunks_are_not_returned_even_before_reindexing(monkeypatch):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    db.query(cm.ContextText).filter_by(id="t11").update({"text": "1/2 GYPSUM BOARD EACH SIDE"})
    db.commit()  # older writers did not invalidate chunks
    assert semantic.missing(db, ["doc"]) == ["doc"]
    hits, _ = semantic.search(db, ["doc"], "gypsum board")
    assert all(hit["page_id"] != "page1" for hit in hits)
    assert semantic.embed_document(db, "doc")["chunks"] == 1


def test_model_change_and_partial_pages_are_queued_for_reembedding(monkeypatch):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    db.query(cm.ContextChunk).filter_by(page_id="page2").delete()
    db.commit()
    assert semantic.missing(db, ["doc"]) == ["doc"]
    assert semantic.embed_document(db, "doc")["chunks"] == 1
    monkeypatch.setattr(semantic.settings, "embedding_model", "another-embedding-model")
    assert semantic.missing(db, ["doc"]) == ["doc"]
    assert semantic.search(db, ["doc"], "gypsum board") == ([], None)
    assert semantic.embed_document(db, "doc")["chunks"] == 2
    assert {row.model for row in db.query(cm.ContextChunk)} == {"another-embedding-model"}


@pytest.mark.parametrize("bad", [[1, 2], [float("nan"), 0, 0, 0], [True, 0, 0, 0]])
def test_corrupt_or_old_dimension_vectors_are_not_used(monkeypatch, bad):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    row = db.query(cm.ContextChunk).filter_by(page_id="page1").one()
    row.embedding = bad
    db.commit()
    assert semantic.missing(db, ["doc"]) == ["doc"]
    hits, _ = semantic.search(db, ["doc"], "gypsum board")
    assert all(hit["page_id"] != "page1" for hit in hits)
    assert semantic.embed_document(db, "doc")["chunks"] == 1


def test_source_changed_while_embedding_cannot_publish_stale_vectors(monkeypatch):
    db = _context()
    def changing_source(texts, task):
        _save_first_page(db)
        return fake_embed(texts, task)
    monkeypatch.setattr(semantic, "_embed", changing_source)
    result = semantic.embed_document(db, "doc")
    assert result["chunks"] == 1  # unchanged second page is still usable; usage is retained
    assert db.query(cm.ContextChunk).filter_by(page_id="page1").count() == 0
    assert semantic.missing(db, ["doc"]) == ["doc"]


def test_embedding_failure_never_deletes_the_previous_cache(monkeypatch):
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    ids = {row.id for row in db.query(cm.ContextChunk)}
    monkeypatch.setattr(semantic.settings, "embedding_dims", 3)
    with pytest.raises(semantic.AIError, match="dimensions") as caught:
        semantic.embed_document(db, "doc")
    assert caught.value.usage["input_tokens"] > 0
    assert {row.id for row in db.query(cm.ContextChunk)} == ids


def test_empty_pages_do_not_create_a_reembedding_loop(monkeypatch):
    db = _context()
    db.query(cm.ContextText).delete()
    db.commit()
    monkeypatch.setattr(semantic, "_embed", lambda *args: pytest.fail("No text requires no paid request"))
    assert semantic.missing(db, ["doc"]) == []
    assert semantic.embed_document(db, "doc") is None


def test_a_later_batch_failure_keeps_the_usage_of_successful_batches(monkeypatch):
    import httpx
    monkeypatch.setattr(semantic, "BATCH", 1)
    replies = iter([httpx.Response(200, json={"embeddings": [{"values": [1, 0, 0, 0]}],
                                           "usageMetadata": {"promptTokenCount": 9}}),
                    httpx.Response(503)])
    monkeypatch.setattr(semantic.llm, "http_post", lambda *a, **k: next(replies))
    with pytest.raises(semantic.AIError) as failed:
        semantic._embed(["first page", "second page"], "RETRIEVAL_DOCUMENT")
    assert failed.value.usage["input_tokens"] == 9 and failed.value.usage["calls"] == 1
    assert failed.value.usage["input_tokens_estimated"] is False


def test_snapshot_retains_compact_vectors_and_marks_estimated_usage(monkeypatch):
    import httpx
    import numpy as np
    monkeypatch.setattr(semantic, "_embed", fake_embed)
    db = _context()
    semantic.embed_document(db, "doc")
    assert all(row.embedding.dtype == np.float32 for row in semantic.snapshot(db, ["doc"])["rows"])
    monkeypatch.undo()
    monkeypatch.setattr(semantic.settings, "embedding_dims", 4)
    reply = httpx.Response(200, json={"embeddings": [{"values": [1, 0, 0, 0]}]})
    monkeypatch.setattr(semantic.llm, "http_post", lambda *a, **k: reply)
    _, usage = semantic._embed(["saved drawing text"], "RETRIEVAL_QUERY")
    assert usage["input_tokens_estimated"] is True
