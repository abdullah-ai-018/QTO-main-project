"""Any PDF ends in a clear state (ready, or failed with a message), each page is saved as soon as it is done, and the
references between sheets are stored and can be read back."""

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image

from app.core.config import settings
from app.models import PlanFile, Sheet
from app.routers.files import pdf_file_name
from app.services.context import extract, store
from app.services.documents import pdf_processing as pp
from tests.test_processing_wall_tags import env  # noqa: F401 - the fixture


class NoRender:
    def take(self, index):
        return None

    def close(self):
        pass


@pytest.fixture()
def world(env, monkeypatch):  # noqa: F811
    session, secondary, tmp_path = env[:3]
    monkeypatch.setattr(pp, "SessionLocal", session)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))
    monkeypatch.setattr(pp, "PageRenderer", lambda path, jobs: NoRender())
    return session, secondary, tmp_path


def _save(tmp_path, build, name="plans.pdf", **save):
    path = tmp_path / name
    with fitz.open() as doc:
        build(doc)
        doc.save(path, **save)
    return path


def _run(world, path, file_id="pdf", filename="plans.pdf"):
    session = world[0]
    with session.begin() as db:
        db.add(PlanFile(id=file_id, project_id="project", filename=filename, path=str(path)))
    pp.process_file(file_id)
    with session() as db:
        plan = db.get(PlanFile, file_id)
        sheets = db.query(Sheet).filter_by(file_id=file_id).order_by(Sheet.page_index).all()
        return plan, sheets


def _statuses(world, file_id="pdf"):
    with world[1]() as context:
        return store.page_statuses(context, file_id)


@pytest.mark.parametrize("content, words", [
    ("password", "password protected"),
    ("broken", "damaged"),
    ("missing", "damaged"),
])
def test_a_file_that_cannot_be_opened_ends_failed_with_a_plain_message(world, content, words):
    tmp_path = world[2]
    if content == "password":
        path = _save(tmp_path, lambda doc: doc.new_page(), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="x")
    else:
        path = tmp_path / f"{content}.pdf"
        if content == "broken":
            path.write_bytes(b"%PDF-1.4\nnot a pdf")
    with pytest.raises(ValueError):
        _run(world, path)
    with world[0]() as db:
        plan = db.get(PlanFile, "pdf")
        assert plan.status == "failed" and words in plan.error
        state = pp.processing_state(db, plan)
    assert not any(step["state"] == pp.RUNNING for step in state["steps"])


def test_a_pdf_with_no_pages_is_refused(tmp_path):
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
                     b"trailer<</Root 1 0 R>>\n%%EOF")
    pages, problem = pp.check_pdf(str(path))
    assert pages == 0 and problem


def test_huge_rotated_thin_and_blank_pages_are_rendered_within_the_pixel_cap(world, monkeypatch):
    monkeypatch.setattr(settings, "max_render_px", 1200)

    def build(doc):
        doc.new_page(width=200000, height=200000)
        rotated = doc.new_page(width=800, height=400)
        rotated.insert_text((100, 100), "SEE SHEET A-300")
        rotated.set_rotation(90)
        doc.new_page(width=14400, height=3)
        doc.new_page()

    plan, sheets = _run(world, _save(world[2], build))
    assert plan.status == "ready" and plan.error is None and len(sheets) == 4
    assert all(max(sheet.width, sheet.height) <= 1201 for sheet in sheets)
    assert sheets[1].height > sheets[1].width  # the rotation is applied
    for sheet in sheets:
        with Image.open(sheet.image_path) as image:
            assert image.size == (sheet.width, sheet.height)
    statuses = _statuses(world)
    assert statuses[sheets[3].id] == store.PAGE_NO_TEXT and set(statuses.values()) <= set(store.PAGE_FINAL)


def test_a_page_with_a_damaged_drawing_stream_does_not_stop_the_pdf(world):
    def build(doc):
        for n in range(3):
            doc.new_page().insert_text((50, 50), f"PAGE {n}")
        xref = doc[1].get_contents()[0]
        doc.update_stream(xref, b"\x00garbage that is not deflate", compress=False)
        doc.xref_set_key(xref, "Filter", "/FlateDecode")

    plan, sheets = _run(world, _save(world[2], build))
    assert plan.status == "ready" and len(_statuses(world)) == 3


def test_a_big_set_with_a_non_ascii_name_is_read_to_the_end(world, monkeypatch):
    monkeypatch.setattr(settings, "max_render_px", 100)
    name = "Plän – 図面 №1.pdf"
    assert pdf_file_name(name) == name

    def build(doc):
        for _ in range(305):
            doc.new_page(width=100, height=100)

    plan, sheets = _run(world, _save(world[2], build, name=name), filename=name)
    assert plan.status == "ready" and plan.page_count == plan.pages_done == len(sheets) == 305
    assert len(_statuses(world)) == 305


def test_a_long_job_list_reaches_the_render_process_on_stdin(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 1)
    monkeypatch.setattr(pp, "ARGV_JOBS_CHARS", 10)
    path = _save(tmp_path, lambda doc: doc.new_page(width=200, height=100), name="図面.pdf")
    job = {"index": 0, "image": str(tmp_path / "é.png"), "thumb": str(tmp_path / "é_t.png"), "max_px": 200, "dpi": 72}
    renderer = pp.PageRenderer(str(path), [job])
    try:
        assert renderer.take(0)["w"] == 200
    finally:
        renderer.close()


def test_each_page_and_its_context_are_saved_before_the_next_page_is_waited_for(world, monkeypatch):
    saved_before = []

    class Watching(NoRender):
        def take(self, index):
            with world[0]() as db:
                saved_before.append((db.query(Sheet).count(), len(_statuses(world))))
            return None

    monkeypatch.setattr(pp, "PageRenderer", lambda path, jobs: Watching())
    _run(world, _save(world[2], lambda doc: [doc.new_page().insert_text((50, 50), "NOTE") for _ in range(3)]))
    assert saved_before == [(0, 0), (1, 1), (2, 2)]


def test_the_time_limit_ends_the_pdf_failed_and_is_not_taken_for_a_bad_page(world, monkeypatch):
    class Slow(NoRender):
        def take(self, index):
            if index == 1:
                raise SoftTimeLimitExceeded()

    monkeypatch.setattr(pp, "PageRenderer", lambda path, jobs: Slow())
    with pytest.raises(SoftTimeLimitExceeded):
        _run(world, _save(world[2], lambda doc: [doc.new_page() for _ in range(3)]))
    with world[0]() as db:
        plan = db.get(PlanFile, "pdf")
        assert plan.status == "failed" and plan.error == pp.TOOK_TOO_LONG
        assert db.query(Sheet).count() == 1


def test_the_title_the_whole_set_gives_replaces_the_one_read_from_the_page(world):
    names = {"A-101": "FIRST FLOOR PLAN", "A-102": "SECOND FLOOR PLAN", "A-103": "ROOF PLAN", "A-104": "WALL SECTIONS",
             "A-105": "WALL DETAILS"}

    def build(doc):
        cover = doc.new_page(width=1000, height=800)
        cover.insert_text((50, 50), "DRAWING LIST")
        for row, (number, name) in enumerate(names.items()):
            cover.insert_text((50, 80 + 20 * row), f"{number}  {name}")
        sheet = doc.new_page(width=1000, height=800)
        sheet.insert_text((750, 700), "MAPLE STREET RESIDENCES PLAN", fontsize=14)
        sheet.insert_text((900, 760), "A-103", fontsize=28)

    _, sheets = _run(world, _save(world[2], build))
    assert sheets[1].title == "ROOF PLAN"
    with world[1]() as context:
        assert store.page_detail(context, "pdf", sheets[1].id)["title"] == "ROOF PLAN"


def _numbered(number, *notes):
    def build(doc):
        page = doc.new_page(width=1000, height=800)
        page.insert_text((900, 760), number, fontsize=28)
        for row, note in enumerate(notes):
            page.insert_text((50, 100 + 40 * row), note)
    return build


def test_callouts_and_see_sheet_notes_are_resolved_to_sheets_across_pdfs(world):
    tmp_path = world[2]

    def plans(doc):
        _numbered("A-101", "3/A-300", "SEE SHEETS A-5.1, A-300 AND AT 24 O.C.", "SEE DWG A-900", "R2.5")(doc)
        _numbered("A-300", "WALL SECTIONS")(doc)

    _, first = _run(world, _save(tmp_path, plans))
    _, second = _run(world, _save(tmp_path, _numbered("A-5.1", "WALL DETAILS"), name="more.pdf"), file_id="more")
    with world[1]() as context:
        links = store.sheet_relations(context, ["pdf", "more"])
        targets = {(row["target_sheet_number"], row["status"]) for row in links}
        assert targets == {("A-300", "resolved"), ("A-5.1", "resolved"), ("A-900", "pending")}
        callout = next(row for row in links if row["label"] == "3/A-300")
        assert callout["source_sheet_number"] == "A-101" and callout["target_page_id"] == first[1].id
        into = store.sheet_relations(context, ["pdf", "more"], page_id=second[0].id)
        assert [(row["source_page_id"], row["target_document_id"]) for row in into] == [(first[0].id, "more")]
        assert store.sheet_relations(context, ["pdf"], page_id=second[0].id) == []


def test_extractor_version_covers_the_new_references():
    assert extract.EXTRACTOR_VERSION >= 12
