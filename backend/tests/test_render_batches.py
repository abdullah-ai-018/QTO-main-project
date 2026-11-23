"""Pages of a big PDF are rendered several at once; any trouble falls back to rendering one by one."""

import json
import subprocess

from app.services.documents import pdf_processing as pp


def _jobs(n):
    return [{"index": i, "image": f"/x/{i}.png", "thumb": f"/x/{i}_t.png"} for i in range(n)]


def test_parallel_render_merges_what_each_process_reports(monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 2)

    def fake(cmd, **kwargs):
        jobs = json.loads(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="noise\n" + json.dumps({str(j["index"]): [100, 50, 150.0] for j in jobs}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake)
    assert pp._prerender("a.pdf", _jobs(5)) == {i: (100, 50, 150.0) for i in range(5)}


def test_a_failing_render_process_just_leaves_those_pages_to_the_caller(monkeypatch):
    monkeypatch.setattr(pp, "RENDER_PROCS", 2)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="boom"))
    assert pp._prerender("a.pdf", _jobs(4)) == {}

    def raises(*a, **k):
        raise OSError("no python")

    monkeypatch.setattr(subprocess, "run", raises)
    assert pp._prerender("a.pdf", _jobs(4)) == {}
    assert pp._prerender("a.pdf", _jobs(1)) == {}      # one page is not worth a process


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

    def add(db, f, page, i, *args):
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
        monkeypatch.setattr(pp, "_prerender", lambda *a: {})
        monkeypatch.setattr(pp.settings, "storage_dir", folder)
        pp.process_file("f")
    assert calls == [0, 1, 2]
    assert plan.status == "ready" and "1 page(s) could not be read" in plan.error and "2" in plan.error
