import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.context_db import ContextBase
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallInstance, WallPage
from app.services.ai import assistant_retrieval as ar
from app.services.context import store


def test_failed_meaning_search_still_books_usage_and_keeps_keyword_search_available(monkeypatch):
    from app.services.context import semantic
    from app.services.ai import llm, qto_assistant
    usage = {"provider": "gemini", "model": "gemini-embedding-2", "input_tokens": 15, "output_tokens": 0}
    failure = llm.AIError("The embedding response has invalid dimensions")
    failure.usage = usage
    seen = []
    monkeypatch.setattr(semantic, "configured", lambda: True)
    monkeypatch.setattr(semantic, "snapshot", lambda *a: {})
    monkeypatch.setattr(semantic, "missing", lambda *a, **kw: [])
    def fail(*a, **kw):
        raise failure
    monkeypatch.setattr(semantic, "search", fail)
    monkeypatch.setattr(qto_assistant, "_log_usage", lambda step, value: seen.append(value))
    assert ar._meaning_hits(None, ["file"], "wall height") == {}
    assert seen == [usage]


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
    assert [item["kind"] for item in result] == ["page_text", "not_found"] and result[0]["sheet_id"] == second.id
    assert "2ND FLOOR PLAN" in result[0]["text"] and "No text matching" in result[0]["text"]
    assert "all 3 saved pages" in result[1]["text"] and "elevator" in result[1]["text"]


def test_a_phrase_printed_in_other_words_is_found_word_by_word_in_text_and_tables(db, context):
    _plan(db, context, pages=[("A-101", "1ST FLOOR PLAN", ["the wall notes"]),
                              ("A-601", "SCHEDULES", ["SEALANT: ACOUSTIC, AT ALL HEADS"])])
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["acoustic sealants"], tags=[],
                                budget_chars=2000)
    assert not any(item["kind"] == "not_found" for item in result)
    assert any("SEALANT: ACOUSTIC" in item["text"] and item["sheet_number"] == "A-601" for item in result)
    assert sum(len(item["text"]) for item in result) <= 2000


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


def _with_heights(db, context):
    sheets = _project(db, context)
    first, second, _ = sheets
    for sheet, lines in ((first, ["CLG HT 9'-0\" A.F.F.", "EL. 76.04"]), (second, ["CLG HT 10'-6\" A.F.F."])):
        page = store.page_detail(context, "file", sheet.id)
        texts = [{"text": row["text"], "box": row["box"], "source": "pdf"} for row in page["texts"]]
        base = len(texts)
        texts += [{"text": line, "box": [10, 300 + 20 * i, 200, 315 + 20 * i], "source": "pdf"} for i, line in enumerate(lines)]
        entities = [{"kind": "height", "value": line.split(" ")[2] if "CLG" in line else line, "text_index": base + i,
                     "box": texts[base + i]["box"], "metadata": {"line": line}} for i, line in enumerate(lines)
                    if "CLG" in line]
        entities += [{"kind": "elevation", "value": "EL. 76.04", "text_index": base + 1, "box": texts[base + 1]["box"]}
                     for line in lines if line.startswith("EL.")]
        store.save_page_context(context, document_id="file", page_id=sheet.id, page_number=sheet.page_index + 1,
                                sheet_number=sheet.number, title=sheet.title, width=100, height=80, dpi=72,
                                texts=texts, categories=["floor_plan"], entities=entities,
                                metadata={"extractor_version": 2})
    context.commit()
    return sheets


def test_a_height_question_gets_the_printed_height_from_the_floor_plan_it_names(db, context):
    first, second, _ = _with_heights(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["first floor plan", "wall height"], tags=[])
    entities = [item for item in result if item["kind"] == "page_entities"]
    assert entities and entities[0]["sheet_id"] == first.id and entities[0]["page_number"] == 1
    assert "9'-0\"" in entities[0]["text"] and "CLG HT 9'-0\" A.F.F." in entities[0]["text"]
    assert all("10'-6" not in item["text"] for item in entities if item["sheet_id"] == first.id)


def test_a_floor_is_found_by_any_of_its_names(db, context):
    first, second, _ = _with_heights(db, context)
    for name in ("first floor plan", "1st floor plan", "level 1 plan"):
        result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[name, "height"], tags=[])
        assert result and next(i for i in result if i["kind"] == "page_entities")["sheet_id"] == first.id
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["second floor plan", "height"], tags=[])
    assert next(i for i in result if i["kind"] == "page_entities")["sheet_id"] == second.id


def test_text_near_a_match_is_included_even_when_it_is_far_in_reading_order(db, context):
    sheets = _plan(db, context, pages=[("A-101", "1ST FLOOR PLAN", [f"filler {i}" for i in range(30)])])
    page = store.page_detail(context, "file", sheets[0].id, limit=500)
    texts = [{"text": row["text"], "box": [900, 900 + 40 * i, 990, 920 + 40 * i], "source": "pdf"} for i, row in enumerate(page["texts"])]
    texts += [{"text": "GWB partition", "box": [10, 10, 60, 20], "source": "pdf"},
              {"text": "label of that partition 5/8\"", "box": [12, 22, 90, 32], "source": "pdf"}]
    store.save_page_context(context, document_id="file", page_id=sheets[0].id, page_number=1, sheet_number="A-101",
                            title="1ST FLOOR PLAN", width=100, height=80, dpi=72, texts=texts)
    context.commit()
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["gwb partition"], tags=[])
    assert "label of that partition" in " ".join(item["text"] for item in result)


def _plan_and_section(db, context):
    plan, section = _plan(db, context, pages=[
        ("A-102", "1ST FLOOR PLAN", ["1ST FLOOR PLAN", "NOTE: letters 6 INCHES HIGH", "A-301"]),
        ("A-301", "BUILDING SECTION", ["1ST FL.", "2ND FL.", "3RD FL.", "14'-10\"", "10'-0\""]),
    ])
    store.save_page_context(
        context, document_id="file", page_id=plan.id, page_number=1, sheet_number="A-102", title="1ST FLOOR PLAN",
        width=100, height=80, dpi=72, texts=[{"text": "A-301", "box": [5, 5, 40, 15], "source": "pdf"}],
        entities=[{"kind": "height", "value": "6 INCHES", "metadata": {"line": "letters 6 INCHES HIGH"}}],
        references=[{"kind": "section_reference", "target_sheet_number": "A-301", "label": "1/A-301", "box": [5, 5, 40, 15]}])
    store.save_page_context(
        context, document_id="file", page_id=section.id, page_number=2, sheet_number="A-301", title="BUILDING SECTION",
        width=100, height=80, dpi=72, texts=[{"text": "14'-10\"", "box": [50, 40, 60, 60], "source": "pdf"},
                                              {"text": "10'-0\"", "box": [50, 10, 60, 30], "source": "pdf"}],
        entities=[{"kind": "floor_height", "value": "14'-10\"", "box": [50, 40, 60, 60],
                   "metadata": {"from_level": "1ST FL.", "to_level": "2ND FL."}},
                  {"kind": "floor_height", "value": "10'-0\"", "box": [50, 10, 60, 30],
                   "metadata": {"from_level": "2ND FL.", "to_level": "3RD FL."}}])
    context.commit()
    return plan, section


def test_a_floor_height_question_follows_the_plans_section_marks_to_the_sheet_with_the_heights(db, context):
    plan, section = _plan_and_section(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["first floor plan", "height"], tags=[])
    cited = next(item for item in result if item["kind"] == "page_entities" and item["sheet_id"] == section.id)
    assert "floor height from 1ST FL. to 2ND FL.: 14'-10\"" in cited["text"]
    assert "floor height from 2ND FL. to 3RD FL.: 10'-0\"" in cited["text"]
    assert "A-102" in cited["text"] and "1/A-301" in cited["text"]
    # Bottom of the building first, and the plan's own unrelated "6 INCHES" is not offered as its height.
    assert cited["text"].index("1ST FL.") < cited["text"].index("2ND FL. to 3RD")
    assert all("6 INCHES" not in item["text"] for item in result if item["kind"] == "page_entities")


def test_a_height_question_without_a_named_plan_still_finds_the_sheet_with_floor_heights(db, context):
    _, section = _plan_and_section(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=["wall height"], tags=[])
    assert any(item["kind"] == "page_entities" and item["sheet_id"] == section.id for item in result)


def test_a_sheet_that_prints_several_plans_keeps_its_own_title_block_name(db, context):
    sheets = _plan(db, context, pages=[("Z-104", "6TH FLOOR PLAN", ["a"]), ("Z-110", "ZONING DIAGRAMS", ["b"])])
    db.add_all([WallPage(sheet_id=sheets[0].id, classification={"evidence": {"plan_title": ["SECOND FLOOR CONSTRUCTION PLAN"]}}),
                WallPage(sheet_id=sheets[1].id, classification={"evidence": {"plan_title": ["CELLAR PLAN"]}})])
    db.commit()
    lookup = ar._Sheets(db, "project", ar._plans(db, "project"))
    assert lookup.title_of(sheets[0]) == "6TH FLOOR PLAN"      # its title block already names a plan
    assert lookup.title_of(sheets[1]) == "CELLAR PLAN"         # no plan in the title block: the drawn title is used


def test_notes_that_mention_a_tag_do_not_make_its_legend_row_look_contradictory(db):
    from app.services.ai import wall_workflow as wf

    sheet = Sheet(id="s", project_id="project", file_id="file", page_index=0, number="A-401", title="TYPES",
                  image_path="p", thumb_path="t", width=10, height=10, dpi=72)
    legend = {"tag": "2A", "file_id": "file", "sheet_id": "s", "page_number": 1, "confidence": .8, "requires_review": False,
              "legend_row": True, "material": "GWB", "description": "2 HOUR RATED PARTITION"}
    note = {**legend, "legend_row": False, "material": "CONCRETE", "description": "3-HR RATED REINFORCED CONCRETE SLAB"}
    db.add_all([sheet, WallPage(sheet_id="s", classification={"kind": "wall_schedule"}, wall_types=[note, legend])])
    db.commit()
    entry = wf.catalog(db, sheet)[0]
    assert entry["material"] == "GWB" and not entry["conflicting_sources"] and len(entry["sources"]) == 2


def test_a_legend_tag_with_no_marks_is_reported_as_unfound_instead_of_zero(db, context):
    _project(db, context)
    result = ar.gather_evidence(db, context, "project", sheet_id=None, terms=[], tags=["2A"])
    note = next(item for item in result if item["kind"] == "wall_marks")
    assert "defined in the wall legend, but has no marks on the floor plans" in note["text"]
    assert "may be missing or printed in a way I could not read" in note["text"]


def test_of_two_equally_trusted_legend_rows_the_one_with_more_printed_detail_is_the_definition(db):
    from app.services.ai import wall_workflow as wf

    sheet = Sheet(id="s2", project_id="project", file_id="file", page_index=0, number="A-401", title="TYPES",
                  image_path="p", thumb_path="t", width=10, height=10, dpi=72)
    thin = {"tag": "2A", "file_id": "file", "sheet_id": "s2", "page_number": 1, "confidence": .8, "requires_review": False,
            "legend_row": True, "material": None, "description": "2 HOUR RATED PARTITION"}
    full = {**thin, "material": "GWB, METAL STUDS", "description": "2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" GWB"}
    db.add_all([sheet, WallPage(sheet_id="s2", classification={"kind": "wall_schedule"}, wall_types=[thin, full])])
    db.commit()
    assert wf.catalog(db, sheet)[0]["description"].startswith("2 HOUR RATED PARTITION w/ TWO LAYERS")


def test_text_that_only_mentions_a_tag_is_not_read_as_its_definition_when_a_legend_row_exists():
    entry = {"tag": "2A", "sources": [
        {"description": "2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" TYPE X GWB", "material": "GWB", "legend_row": True, "sheet_id": "s"},
        {"description": "PLUMBING CHASE BY 2 HOUR RATED PARTITION. REFER TO WALL TYPE #2a", "material": "METAL STUDS", "legend_row": False, "sheet_id": "s"},
        {"description": "2 HOUR RATED PARTITION GA FILE: WP 1524", "legend_row": True, "sheet_id": "s"}]}
    ranked = ar._ranked_sources(entry)
    assert len(ranked) == 2 and all(source["legend_row"] for source in ranked)
    only_mention = {"tag": "9", "sources": [{"description": "SEE WALL 9", "legend_row": False, "sheet_id": "s"}]}
    assert len(ar._ranked_sources(only_mention)) == 1         # with no legend row, a mention is all there is


def test_named_heights_are_read_with_both_ends():
    from app.services.context.extract import LABELED_HEIGHT, height_label

    cases = {'FLOOR TO DECK 12\'-6"': "floor to deck", "F.F. TO F.F.": "floor to floor", "DECK TO DECK": "deck to deck",
             "CLG. TO CLG.": "ceiling to ceiling", "FIN. FLR. TO U/S OF SLAB": "floor to deck",
             "FLOOR TO HIGH ROOF": "floor to high roof"}
    for text, label in cases.items():
        assert height_label(LABELED_HEIGHT.search(text)) == label
    assert LABELED_HEIGHT.search("REFER TO FLOOR PLAN") is None
