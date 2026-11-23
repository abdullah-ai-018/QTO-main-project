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
