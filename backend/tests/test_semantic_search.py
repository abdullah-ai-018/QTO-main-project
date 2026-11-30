"""Meaning search: pages are cut into chunks, embedded once, and found by what a question means."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.context_db import ContextBase
from app.services.context import models as cm
from app.services.context import semantic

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
