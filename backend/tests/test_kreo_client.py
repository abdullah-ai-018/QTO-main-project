"""Kreo AI Search client against a fake server (httpx MockTransport): no network, no key needed."""

import httpx
import pytest

from app.services.detection.kreo_client import BASE, KreoClient, KreoError


def _client(handler, **kwargs) -> KreoClient:
    return KreoClient("test-key", client=httpx.Client(transport=httpx.MockTransport(handler)), poll_seconds=0, **kwargs)


def test_full_flow_counts_each_call_and_sends_the_key():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-API-KEY"))
        path = request.url.path.removeprefix("/api/ai-search/v1/takeoff2D")
        if path == "/upload":
            return httpx.Response(200, text="temp/abc")
        if path == "/project":
            assert b'"fileKey":"temp/abc"' in request.content.replace(b" ", b"")
            return httpx.Response(200, json={"projectId": 7, "status": "Calculating"})
        if path == "/projects/7/status":
            return httpx.Response(200, json={"id": 7, "status": "Ready"})
        if path == "/projects/7/search":
            return httpx.Response(200, json={"jobId": "j1", "status": "Calculating"})
        if path == "/projects/7/search/j1":
            return httpx.Response(200, json={"status": "Ready", "lines": [{"p1": [0, 0], "p2": [10, 0], "length": 1.0,
                                                                         "thickness": 0.1}]})
        return httpx.Response(404)

    kreo = _client(handler)
    key = kreo.upload("page.pdf", b"%PDF")
    project = kreo.create_project(key, page_index=0, scale_ratio=64)
    kreo.wait_for_project(project)
    result = kreo.search(project, "wall", dpi=300)
    assert result["lines"][0]["length"] == 1.0
    assert kreo.counts == {"uploads": 1, "projects": 1, "searches": 1}
    assert set(seen) == {"test-key"}
    assert BASE.startswith("https://takeoff.kreo.net")


def test_polls_until_ready_then_times_out_on_a_stuck_job():
    states = iter(["Calculating", "Calculating", "Ready"])
    ready = _client(lambda r: httpx.Response(200, json={"status": next(states)}))
    assert ready.wait_for_project(1)["status"] == "Ready"
    stuck = _client(lambda r: httpx.Response(200, json={"status": "Calculating"}), timeout_seconds=0.01)
    with pytest.raises(KreoError, match="Timed out"):
        stuck.wait_for_project(1)


def test_failed_status_and_http_errors_become_kreo_errors():
    with pytest.raises(KreoError, match="Failed"):
        _client(lambda r: httpx.Response(200, json={"status": "Failed"})).wait_for_project(1)
    with pytest.raises(KreoError, match="HTTP 403"):
        _client(lambda r: httpx.Response(403, text="no access")).upload("p.pdf", b"x")


def test_a_missing_key_and_bad_search_arguments_are_refused():
    with pytest.raises(KreoError, match="KREO_API_KEY"):
        KreoClient("")
    kreo = _client(lambda r: httpx.Response(200, json={}))
    with pytest.raises(KreoError):
        kreo.search(1, "roof")
    with pytest.raises(KreoError):
        kreo.search(1, "wall", dpi=200)
    assert kreo.searches == 0  # a refused search is not counted as a launch
