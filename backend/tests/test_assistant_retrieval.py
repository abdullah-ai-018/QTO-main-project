import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.context_db import ContextBase
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallInstance, WallPage
from app.services.ai import assistant_retrieval as ar
from app.services.context import store


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans")])
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def context():
    engine = create_engine("sqlite://")
    ContextBase.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _plan(db, context, file_id="file", name="queens.pdf", pages=()):
    """pages: (sheet_number, title, [text lines]) per PDF page; returns the sheets in page order."""
    db.add(PlanFile(id=file_id, project_id="project", filename=name, path=f"/data/{file_id}.pdf", status="ready",
                    page_count=len(pages)))
    store.ensure_document(context, document_id=file_id, project_id="project", filename=name, page_count=len(pages))
    sheets = []
    for index, (number, title, lines) in enumerate(pages):
        sheet = Sheet(id=f"{file_id}-s{index + 1}", project_id="project", file_id=file_id, page_index=index,
                      number=number, title=title, image_path="p.png", thumb_path="t.png", width=100, height=80, dpi=72)
        db.add(sheet)
        sheets.append(sheet)
        texts = [{"text": line, "box": [10, 10 + 20 * i, 200, 25 + 20 * i], "source": "pdf"} for i, line in enumerate(lines)]
        store.save_page_context(context, document_id=file_id, page_id=sheet.id, page_number=index + 1,
                                sheet_number=number, title=title, width=100, height=80, dpi=72, texts=texts,
                                categories=["floor_plan"] if "PLAN" in title else ["detail"])
    db.commit()
    context.commit()
    return sheets


def _catalog(db, sheet, *entries):
    db.add(WallPage(sheet_id=sheet.id, classification={"kind": "wall_schedule"}, wall_types=[{
        "file_id": sheet.file_id, "sheet_id": sheet.id, "page_number": sheet.page_index + 1, "confidence": 0.8,
        "requires_review": False, **entry} for entry in entries]))
    db.commit()


def _mark(db, sheet, tag, *, status="pending", source="text", review_type=None, position=0):
    db.add(WallInstance(
        sheet_id=sheet.id, position=position, review_status=status, review_type=review_type,
        wall_type={"tag": tag}, detection={"tag": tag, "detection_box": [5, 5, 20, 15], "requires_review": False,
                                           "evidence": {"kind": "tag_callout", "source": source}}))
    db.commit()


def _project(db, context):
    sheets = _plan(db, context, pages=[
        ("A-101", "1ST FLOOR PLAN", ["1ST FLOOR PLAN", "2A at the corridor", "gypsum board note", "stud note"]),
        ("A-102", "2ND FLOOR PLAN", ["2ND FLOOR PLAN", "gypsum board in the office", "more notes"]),
        ("A-401", "WALL TYPES", ["WALL TYPES", "2a", "2 HOUR RATED PARTITION", "5/8\" GWB ON METAL STUDS"]),
    ])
    _catalog(db, sheets[2], {"tag": "2A", "description": "2a\n2 HOUR RATED PARTITION", "material": "GWB",
                             "thickness": "5/8\"", "assembly": None})
    return sheets


def test_the_open_sheet_leads_even_with_fewer_matches(db, context):
    first, second, _ = _project(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=second.id, terms=["gypsum board", "stud"], tags=[])
    pages = [item for item in result if item["kind"] == "page_text"]
    assert pages[0]["sheet_id"] == second.id and pages[0]["sheet_number"] == "A-102"
    assert {first.id, second.id} <= {item["sheet_id"] for item in pages}
    assert [item["id"] for item in result] == [f"E{i}" for i in range(1, len(result) + 1)]


def test_the_open_sheet_is_included_with_its_title_when_nothing_matches(db, context):
    _, second, _ = _project(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=second.id, terms=["elevator"], tags=[])
    assert len(result) == 1 and result[0]["sheet_id"] == second.id
    assert "2ND FLOOR PLAN" in result[0]["text"] and "No text matching" in result[0]["text"]


def test_hits_group_by_page_and_the_total_stays_inside_the_budget(db, context):
    lines = [f"gypsum board stud note number {i} " + "x" * 60 for i in range(60)]
    _plan(db, context, pages=[(f"A-{i}", f"PLAN {i}", lines) for i in range(1, 9)])
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["gypsum", "stud"], tags=[],
                                budget_chars=2500)
    assert sum(len(item["text"]) for item in result) <= 2500
    pages = [item["page_number"] for item in result if item["kind"] == "page_text"]
    assert len(pages) == len(set(pages)) > 0
    assert all(len(item["text"]) <= ar.PAGE_CAP for item in result)


def test_tags_are_matched_ignoring_case_and_separators_and_whole_tokens_only(db, context):
    sheets = _project(db, context)
    store.save_page_context(context, document_id="file", page_id="file-s2", page_number=2, sheet_number="A-102",
                            title="2ND FLOOR PLAN", width=100, height=80, dpi=72,
                            texts=[{"text": text, "source": "pdf"} for text in (
                                "tag 12a is not it", "filler one", "filler two", "filler three", "filler four",
                                "wall 2a here")])  # The 12a line sits beyond the neighbors of the real hit.
    context.commit()
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[], tags=[" 2 a "])
    definition = [item for item in result if item["kind"] == "wall_definition"]
    assert len(definition) == 1 and "Wall type 2A is defined on sheet A-401 (WALL TYPES, page 3)" in definition[0]["text"]
    assert "Material: GWB" in definition[0]["text"] and definition[0]["sheet_id"] == sheets[2].id
    pages = {item["sheet_number"]: item["text"] for item in result if item["kind"] == "page_text"}
    assert "wall 2a here" in pages["A-102"] and "12a" not in pages["A-102"]


def test_marks_are_counted_per_sheet_and_in_total_without_removed_ones(db, context):
    first, second, _ = _project(db, context)
    for position in range(3):
        _mark(db, first, "2A", position=position)
    for position in range(2):
        _mark(db, second, "2A", position=position)
    _mark(db, second, "2A", status="removed", position=5)
    _mark(db, second, "5A", position=6)
    _mark(db, first, "5A", position=7, review_type={"tag": "2A"})  # The estimator changed the type to 2A.
    result = ar.gather_evidence(db, context, "project", sheet_id=second.id, terms=[], tags=["2a"])
    marks = next(item for item in result if item["kind"] == "wall_marks")
    assert "6 times in total across the project" in marks["text"]
    assert "A-101 (1ST FLOOR PLAN, page 1): 4 marks" in marks["text"]
    assert "A-102 (2ND FLOOR PLAN, page 2): 2 marks" in marks["text"]
    assert "On the sheet that is open now it is marked 2 times" in marks["text"]
    assert "detected by this app" in marks["text"] and "the PDF text layer" in marks["text"]
    assert marks["sheet_id"] == second.id and marks["box"] == [5, 5, 20, 15]


def test_a_tag_that_is_not_in_the_catalog_or_marks_gives_no_wall_evidence(db, context):
    _project(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[], tags=["ZZ9"])
    assert not [item for item in result if item["kind"] in ("wall_definition", "wall_marks")]


def test_the_outline_lists_every_page_and_the_catalog(db, context):
    sheets = _project(db, context)
    _mark(db, sheets[0], "2A")
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[], tags=[], want_outline=True)
    outline = next(item for item in result if item["kind"] == "outline")["text"]
    for number, title in (("A-101", "1ST FLOOR PLAN"), ("A-102", "2ND FLOOR PLAN"), ("A-401", "WALL TYPES")):
        assert number in outline and title in outline
    assert "queens.pdf" in outline and "2A (2a / 2 HOUR RATED PARTITION)" in outline and "2A x1" in outline
    small = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[], tags=[], want_outline=True,
                               budget_chars=1000)
    assert sum(len(item["text"]) for item in small) <= 1000


def test_suggestions_come_from_the_project_and_are_unique_and_limited(db, context):
    first, second, _ = _project(db, context)
    _mark(db, first, "2A")
    questions = ar.suggest_questions(db, context, "project", second.id, limit=3)
    assert questions == ["What is wall type 2A?", "Give me a summary of this PDF", "What is on sheet A-102?"]
    many = ar.suggest_questions(db, context, "project", second.id, limit=20)
    assert len(many) == len({q.casefold() for q in many}) and many[:3] == questions
    assert ar.suggest_questions(db, context, "project", None, limit=1) == ["What is wall type 2A?"]
    assert ar.known_tags(db, "project") == ["2A"]


def test_an_empty_project_has_no_evidence_a_context_status_and_safe_suggestions(db, context):
    assert ar.gather_evidence(db, context, "project", sheet_id=None, terms=["wall"], tags=["2A"]) == []
    assert ar.project_context_status(db, "project", context=context) == {
        "available": False, "documents": 0, "pages_ready": 0, "pages_total": 0}
    questions = ar.suggest_questions(db, context, "project", None, limit=3)
    assert len(questions) == 3 and questions[0] == "Give me a summary of this PDF"
    assert ar.known_tags(db, "project") == []


def test_without_a_context_database_wall_evidence_still_works_and_status_counts_ready_pages(db, context):
    sheets = _project(db, context)
    _mark(db, sheets[0], "2A")
    result = ar.gather_evidence(db, None, "project", sheet_id=None, terms=["gypsum"], tags=["2A"], want_outline=True)
    assert {item["kind"] for item in result} == {"wall_definition", "wall_marks", "outline"}
    assert "A-102" in next(item for item in result if item["kind"] == "outline")["text"]
    assert ar.project_context_status(db, "project", context=context) == {
        "available": True, "documents": 1, "pages_ready": 3, "pages_total": 3}
    store.save_page_context(context, document_id="file", page_id="file-s2", page_number=2, sheet_number="A-102",
                            title="2ND FLOOR PLAN", width=100, height=80, dpi=72, status="needs_ocr")
    context.commit()
    assert ar.project_context_status(db, "project", context=context)["pages_ready"] == 2


def test_control_characters_are_stripped_from_evidence(db, context):
    _plan(db, context, pages=[("A-101", "PLAN", ["note\x07 with\x1b control\x00 chars gypsum", "next\tline"])])
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["gypsum"], tags=[])
    text = result[0]["text"]
    assert all(ord(char) >= 32 or char == "\n" for char in text) and "control" in text
