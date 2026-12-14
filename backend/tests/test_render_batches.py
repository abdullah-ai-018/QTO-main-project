"""Pages of a PDF are rendered in background processes, all at once; any trouble leaves those pages to the caller."""

import json
import subprocess
import threading

import fitz

from app.services.documents import pdf_processing as pp


def _jobs(n, folder="/x"):
    return [{"index": i, "image": f"{folder}/{i}.png", "thumb": f"{folder}/{i}_t.png", "max_px": 1000, "dpi": 150}
            for i in range(n)]


class FakeProcess:
    """Stands in for subprocess.Popen: `script(jobs)` gives the stdout lines, `block` keeps stdout open until killed."""
    script = None
    block = False
    started = []

    def __init__(self, cmd, stdout=None, **kwargs):
        jobs = json.loads(cmd[-1])
        FakeProcess.started.append(jobs)
        self._done = threading.Event()
        self.stdout = self._lines(jobs)

    def _lines(self, jobs):
        for line in (FakeProcess.script(jobs) if FakeProcess.script else []):
            yield line
        if FakeProcess.block:
            self._done.wait(5)

    def poll(self):
        return 0 if self._done.is_set() else None

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self._done.set()


class NoRender:
    """A renderer that renders nothing: every page is rendered by the caller."""

    def take(self, index):
        return None

    def close(self):
        pass


def _report(jobs, skip=()):
    return [json.dumps({"index": j["index"], "w": 100, "h": 50, "dpi": 150.0}) + "\n" for j in jobs if j["index"] not in skip]


def test_renderer_takes_each_page_as_its_process_reports_it(monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 2)
    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    FakeProcess.script, FakeProcess.block, FakeProcess.started = (lambda jobs: ["noise\n"] + _report(jobs)), False, []
    renderer = pp.PageRenderer("a.pdf", _jobs(5))
    try:
        assert [renderer.take(i)["w"] for i in range(5)] == [100] * 5
    finally:
        renderer.close()
    # Every page went to one of the two processes, each taking every second page.
    assert sorted(j["index"] for chunk in FakeProcess.started for j in chunk) == [0, 1, 2, 3, 4]
    assert len(FakeProcess.started) == 2


def test_a_page_no_process_rendered_is_left_to_the_caller(monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 2)
    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    FakeProcess.script, FakeProcess.block = (lambda jobs: _report(jobs, skip={3})), False
    renderer = pp.PageRenderer("a.pdf", _jobs(4))
    try:
        assert renderer.take(3) is None  # the process finished without it: the caller renders it
        page = renderer.take(0)
        assert page["h"] == 50 and page["dpi"] == 150.0
    finally:
        renderer.close()


def test_a_process_that_cannot_start_leaves_its_pages_to_the_caller(monkeypatch):
    def cannot_start(*args, **kwargs):
        raise OSError("no python")

    monkeypatch.setattr(pp, "RENDER_PROCS", 2)
    monkeypatch.setattr(subprocess, "Popen", cannot_start)
    renderer = pp.PageRenderer("a.pdf", _jobs(4))
    assert [renderer.take(i) for i in range(4)] == [None] * 4
    renderer.close()


def test_a_stalled_render_is_stopped_and_its_pages_go_to_the_caller(monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 1)
    monkeypatch.setattr(pp, "RENDER_STALL_S", 0)
    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    FakeProcess.script, FakeProcess.block = None, True
    renderer = pp.PageRenderer("a.pdf", _jobs(2))
    try:
        assert renderer.take(0) is None and renderer.take(1) is None
    finally:
        renderer.close()
        FakeProcess.block = False


def test_real_render_processes_write_the_images(tmp_path):
    doc = fitz.open()
    for n in range(3):
        doc.new_page(width=1200, height=800).insert_text((100, 100), f"A-10{n}")
    pdf = tmp_path / "three.pdf"
    doc.save(pdf)
    jobs = _jobs(3, folder=str(tmp_path))
    for job in jobs:
        job["tables"] = True
    renderer = pp.PageRenderer(str(pdf), jobs)
    try:
        rendered = [renderer.take(i) for i in range(3)]
    finally:
        renderer.close()
    assert all(item is not None for item in rendered)
    for job, item in zip(jobs, rendered):
        assert (tmp_path / f"{job['index']}.png").is_file() and (tmp_path / f"{job['index']}_t.png").is_file()
        assert max(item["w"], item["h"]) <= 1000 and item["dpi"] <= 150
        assert item["tables"] == [] and item["table_note"] == "no tables"  # asked for, found none on a page of plain text
        assert item["read"]["index"] == job["index"]  # the page's one read travels with its image


def test_tables_found_by_the_render_process_are_the_ones_the_context_would_find(tmp_path):
    from app.services.context.extract import _tables

    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    for row in range(4):
        page.draw_line((50, 100 + row * 40), (350, 100 + row * 40))
    for col in range(4):
        page.draw_line((50 + col * 100, 100), (50 + col * 100, 220))
    for row in range(3):
        for col in range(3):
            page.insert_text((60 + col * 100, 125 + row * 40), f"R{row}C{col}")
    pdf = tmp_path / "table.pdf"
    doc.save(pdf)
    jobs = [{"index": 0, "image": str(tmp_path / "0.png"), "thumb": str(tmp_path / "0_t.png"), "max_px": 1000,
             "dpi": 150, "tables": True}]
    renderer = pp.PageRenderer(str(pdf), jobs)
    try:
        item = renderer.take(0)
    finally:
        renderer.close()
    with fitz.open(pdf) as check:
        expected = _tables(check[0], check[0].rotation_matrix * fitz.Matrix(item["dpi"] / 72, item["dpi"] / 72))
    assert expected and item["tables"] == expected


def test_a_pdf_is_checked_before_it_is_accepted(tmp_path):
    import fitz

    good = tmp_path / "good.pdf"
    doc = fitz.open()
    doc.new_page(width=600, height=400)
    doc.save(good)
    assert pp.check_pdf(str(good)) == (1, "")

    locked = tmp_path / "locked.pdf"
    doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="secret")
    assert "password" in pp.check_pdf(str(locked))[1]

    # Encrypted with an empty user password (only printing or editing is restricted): it opens and is read.
    restricted = tmp_path / "restricted.pdf"
    doc.save(restricted, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="owner")
    assert pp.check_pdf(str(restricted)) == (1, "")

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nthis is not a pdf")
    assert pp.check_pdf(str(broken))[0] == 0 and "damaged" in pp.check_pdf(str(broken))[1]


def test_a_page_and_its_thumbnail_come_from_one_render(tmp_path):
    import fitz
    from PIL import Image

    doc = fitz.open()
    page = doc.new_page(width=3000, height=2000)
    page.insert_text((100, 100), "A-101")
    big, small = tmp_path / "p.png", tmp_path / "t.png"
    width, height, dpi = pp._render(page, str(big), 1500, 150, str(small))
    assert max(width, height) <= 1501 and dpi < 150
    assert max(Image.open(small).size) == pp.THUMB_PX


def test_one_unreadable_page_does_not_lose_the_others(monkeypatch):
    calls = []

    def add(db, f, page, read, i, *args):
        calls.append(i)
        if i == 1:
            raise RuntimeError("damaged page")
        return False

    # process_file only needs the loop: run it against a tiny in-memory PDF and a stub session
    import fitz
    import tempfile

    from app.models import PlanFile

    class Query:
        def __init__(self, plan): self.plan = plan
        def filter_by(self, **kw): return self
        def filter(self, *a): return self
        def order_by(self, *a): return self
        def populate_existing(self): return self
        def with_for_update(self): return self
        def one_or_none(self): return self.plan
        def first(self): return None
        def all(self): return []
        def count(self): return 0
        def __iter__(self): return iter([])

    class Session:
        def __init__(self, plan): self.plan = plan
        def get(self, model, key): return self.plan
        def query(self, *a): return Query(self.plan)
        def commit(self): pass
        def rollback(self): pass
        def close(self): pass

    with tempfile.TemporaryDirectory() as folder:
        path = f"{folder}/three.pdf"
        doc = fitz.open()
        for _ in range(3):
            doc.new_page()
        doc.save(path)
        plan = PlanFile(id="f", project_id="p", filename="three.pdf", path=path, size_bytes=1)
        monkeypatch.setattr(pp, "SessionLocal", lambda: Session(plan))
        monkeypatch.setattr(pp, "_add_page", add)
        monkeypatch.setattr(pp, "_start_context_capture", lambda *a: False)
        monkeypatch.setattr(pp, "PageRenderer", lambda *a, **k: NoRender())
        monkeypatch.setattr(pp.settings, "storage_dir", folder)
        pp.process_file("f")
    assert calls == [0, 1, 2]
    assert plan.status == "ready" and "1 page(s) could not be read" in plan.error and "2" in plan.error
