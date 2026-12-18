"""Offline API/worker integration with real PDF rendering and stubbed provider transports."""

import sys
import types

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _sheets_are_processed(monkeypatch):
    """These tests are about walls: each PDF counts as fully processed here (the processing gate has its own tests)."""
    from app.services.documents import pdf_processing

    monkeypatch.setattr(pdf_processing, "processing_state",
                        lambda db, plan: {"processing_done": True, "steps": [], "blocking": ""})
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as db_module
from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import AiRun, Organization, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.routers import ai, files, sheets, walls
from app.services import ai as ai_package
from app.services.ai import ai_tasks, llm, tag_locator, wall_pipeline_providers as providers, wall_workflow
from app.services.documents import pdf_processing


def test_uploaded_pdf_workflow_resumes_and_preserves_detection_and_review(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    user = User(id="editor", org_id="org", email="estimator@example.com", password_hash="unused")
    with session() as db:
        db.add_all([Organization(id="org", name="Org"), user, Project(id="project", org_id="org", name="Plans")])
        db.commit()
    settings = wall_workflow.settings
    for name in ("typesafe_api_key", "gemini_api_key", "anthropic_api_key"):
        monkeypatch.setattr(settings, name, "test-only")
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "ai_daily_budget_usd", 0)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "render_dpi", 72)
    monkeypatch.setattr(settings, "ocr_enabled", False)
    monkeypatch.setattr(pdf_processing, "SessionLocal", session)
    monkeypatch.setattr(ai_tasks, "SessionLocal", session)
    monkeypatch.setattr(db_module, "SessionLocal", session)
    monkeypatch.setattr(files.process_file_task, "delay", worker.process_file_task.run)
    monkeypatch.setattr(ai.run_ai_job_task, "delay", ai_tasks.run_ai_job)
    events = []

    def classify(image, lines, page, hint=""):
        events.append(("classify", page))
        assert image.size == (700, 500)
        return {"kind": "wall_schedule" if page == 1 else "floor_plan", "has_wall_types": page == 1,
                "confidence": .99}, {"model": "jev-latest"}

    def extract(image, lines, page):
        events.append(("extract", page))
        if events.count(("extract", page)) == 1:
            raise llm.AIError("Jev is temporarily unavailable.")
        assert any("150 mm" in line["text"] for line in lines)
        return [
            {"tag": "A2", "thickness": "150 mm", "material": "Gypsum Board",
             "evidence": {"text": "A2: 150 mm Gypsum Board", "box": [30, 30, 250, 60]}},
            {"tag": "B2", "material": "Concrete", "evidence": {"text": "B2: Concrete"}},
        ], {"model": "jev-latest", "input_tokens": 10}

    def identify(image, lines, types, source=None, regions=None):
        assert any("Floor" in line["text"] for line in lines) and source == "text"
        events.append(("identify", image.size))
        assert {t["tag"] for t in types} == {"A2", "B2"}
        return [{"tag": "A2", "detection_box": [70, 117, 310, 145], "confidence": .93,
                 "requires_review": False, "evidence": {"text": "Printed callout A2"}}], {"model": "jev-latest"}

    def annotate(image, batch):
        assert len(batch) == 1 and batch[0]["tag"] == "A2"
        wall_id = batch[0]["id"]
        events.append(("annotate", wall_id))
        if sum(name == "annotate" for name, _ in events) == 1:
            raise llm.AIError("Gemini timed out.")
        return {wall_id: {"boundaries": [[[70, 118], [310, 118]], [[70, 141], [310, 141]]],
                          "centerline": [], "confidence": .94, "reason": "Both sides visible"}}, {
            "model": "gemini-4-hydrogen", "output_tokens": 20,
        }

    def verify(image, batch, source_images):
        wall = batch[0]
        events.append(("verify", wall["tag"]))
        assert wall["wall_type"]["sheet_id"] in source_images
        assert len(wall["annotation"]["boundaries"]) == 2
        return {wall["id"]: {"status": "needs_review", "reason": "Check the endpoint at the column.",
                             "issues": ["Possible endpoint mismatch."], "confidence": .72}}, {
            "model": "claude-opus-5-5", "input_tokens": 20,
        }

    monkeypatch.setattr(providers, "classify_page", classify)
    monkeypatch.setattr(providers, "extract_wall_types", extract)
    monkeypatch.setattr(tag_locator, "locate_tags", identify)
    monkeypatch.setattr(providers, "annotate_walls", annotate)
    monkeypatch.setattr(providers, "verify_walls", verify)

    def test_db():
        with session() as db:
            yield db

    app = FastAPI()
    for route in (files, ai, sheets, walls):
        app.include_router(route.router)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = test_db
    with fitz.open() as document:
        document.new_page(width=700, height=500).insert_text((40, 50), "A2: 150 mm Gypsum Board\nB2: Concrete")
        for level in (1, 2):
            page = document.new_page(width=700, height=500)
            page.insert_text((30, 40), f"Floor {level}\n1/8\" = 1'-0\"\nA2")
            if level == 2:
                page.insert_text((350, 80), "SCALE: 1/4\" = 1'-0\"")
            page.draw_line((70, 118), (310, 118), width=2)
            page.draw_line((70, 141), (310, 141), width=2)
        pdf = document.tobytes()

    with TestClient(app) as client:
        uploaded = client.post("/projects/project/files", files={"file": ("plans.pdf", pdf, "application/pdf")})
        assert uploaded.status_code == 201, uploaded.text
        file_id = uploaded.json()["id"]
        project_url = "/projects/project/wall-workflow"
        failed_catalog = client.get(project_url).json()["files"][0]
        assert failed_catalog["status"] == "failed" and failed_catalog["pages_done"] == 3
        assert failed_catalog["error"] == "Jev is temporarily unavailable."
        # the pages are classified several at a time, so their order is not fixed
        assert sorted(events[:3]) == [("classify", 1), ("classify", 2), ("classify", 3)] and events[3:] == [("extract", 1)]
        done_catalog = client.post(f"/files/{file_id}/wall-workflow").json()
        assert done_catalog["status"] == "done"
        # The catalog job also marks the tags on every floor plan while the PDF is processed (one Jev call per plan).
        assert events[-2:] == [("extract", 1), ("identify", (700, 500))]
        schedule, floor, second_floor = done_catalog["pages"]
        assert [row["kind"] for row in done_catalog["pages"]] == ["wall_schedule", "floor_plan", "floor_plan"]
        type_a, type_b = done_catalog["wall_types"]
        assert type_a["page_number"] == 1 and type_a["sheet_id"] == schedule["sheet_id"]
        assert type_a["thickness"] == "150 mm" and type_a["color"] != type_b["color"]
        assert client.post(f"/sheets/{schedule['sheet_id']}/wall-workflow").status_code == 409

        sheet_id = floor["sheet_id"]
        sheet_url = f"/sheets/{sheet_id}"
        workflow_url = sheet_url + "/wall-workflow"
        automatic = client.get(sheet_url).json()
        assert automatic["scale_verified"] and automatic["pixels_per_foot"] == 9
        assert automatic["scale_verification"]["method"] == "automatic"
        assert automatic["scale_verification"]["evidence"].startswith("1/8")
        assert automatic["scale_verified_by"] is None
        # Run Takeoff can recheck a scaled page whose earlier classification missed the floor-plan type.
        with session() as db:
            page = db.get(WallPage, sheet_id)
            page.classification = {"kind": "other", "reason": "Earlier classification", "evidence": {}}
            db.commit()
        rechecked = client.post(workflow_url + "/rescan").json()
        assert rechecked["page_kind"] == "floor_plan"
        failed_annotation = client.post(workflow_url).json()
        assert failed_annotation["status"] == "failed" and failed_annotation["stage"] == "gemini_annotation"
        assert failed_annotation["scale_verification"]["method"] == "automatic"
        with session() as db:
            stable_wall_id = db.query(WallInstance).filter_by(sheet_id=sheet_id).one().id
        assert failed_annotation["red_ready"] and failed_annotation["walls"][0]["id"] == stable_wall_id
        assert failed_annotation["walls"][0]["annotation"] is None
        complete = client.post(workflow_url).json()
        assert complete["status"] == "done" and complete["stage"] == "estimator_review"
        wall = complete["walls"][0]
        assert wall["id"] == stable_wall_id and wall["color"] == type_a["color"]
        assert wall["detection_box"] == [70, 117, 310, 145]
        assert len(wall["annotation"]["boundaries"]) == 2
        assert wall["verification"]["status"] == "needs_review" and wall["review_status"] == "pending"
        assert [value for name, value in events if name == "identify"] == [(700, 500)]  # the unscaled plan is waiting
        assert client.get(workflow_url).json()["walls"] == complete["walls"]

        review_url = f"{sheet_url}/walls/{stable_wall_id}/review"
        removed = client.post(review_url, json={"action": "remove", "note": "Check the plans"}).json()
        assert removed["stage"] == "final_results" and removed["red_ready"]
        assert removed["walls"][0]["review_status"] == "removed" and removed["walls"][0]["detection_box"]
        changed = client.post(review_url, json={"action": "change_type", "tag": "B2"}).json()["walls"][0]
        assert changed["review_tag"] == "B2" and changed["tag"] == "A2" and changed["color"] == type_b["color"]
        reverified = client.post(review_url, json={"action": "reverify"}).json()
        assert reverified["status"] == "done" and events[-1] == ("verify", "B2")
        kept = client.post(review_url, json={"action": "keep"}).json()["walls"][0]
        assert kept["review_status"] == "kept"
        assert [entry["action"] for entry in kept["history"]] == [
            "remove", "change_type", "reverify_requested", "reverified", "keep",
        ]
        assert client.get(workflow_url).json()["walls"][0] == kept
        assert sum(name == "annotate" for name, _ in events) == 2
        rescanned = client.post(workflow_url + "/rescan").json()
        assert rescanned["status"] == "done"
        assert rescanned["walls"] == [kept]
        assert sum(name == "identify" for name, _ in events) == 2  # the catalog mark plus this explicit rescan
        assert sum(name == "annotate" for name, _ in events) == 2

        other = f"/sheets/{second_floor['sheet_id']}"
        assert not client.get(other + "/wall-workflow").json()["scale_verified"]
        # Its tags were not marked by the PDF because its scale is unresolved.
        early = client.post(other + "/wall-workflow/rescan")
        assert early.status_code == 409 and "scale" in early.json()["detail"]
        paused = client.post(other + "/wall-workflow").json()
        assert paused["status"] == "waiting_scale"
        assert paused["stage"] == "scale_verification" and not paused["red_ready"] and paused["walls"] == []
        assert paused["scale_verification"]["method"] == "unresolved"
        assert sum(name == "identify" for name, _ in events) == 2
        client.patch(other, json={"pixels_per_foot": 10, "scale_source": "calibrated"})
        second_wall = client.post(other + "/wall-workflow").json()["walls"][0]
        assert second_wall["id"] != stable_wall_id and second_wall["color"] == kept["wall_type"]["color"]
        client.patch(sheet_url, json={"scale_verified": False})
        hidden = client.get(workflow_url).json()
        assert hidden["status"] == "waiting_scale" and not hidden["red_ready"] and hidden["walls"] == []
        assert client.post(review_url, json={"action": "remove"}).status_code == 409
        assert client.post(f"{sheet_url}/detect-doors", json={}).status_code == 404
        assert client.post("/projects/project/ai/sheet-info", json={}).status_code == 404
        from app.services.ai import qto_assistant
        from app.services.context import indexing
        refreshed = []
        monkeypatch.setattr(indexing, "index_saved_pdf",
                            lambda file_id, **options: refreshed.append(options["page_ids"]) or True)
        rechecks = []

        def recheck(*args):
            rechecks.append(True)
            if len(rechecks) == 1:
                from celery.exceptions import SoftTimeLimitExceeded
                raise SoftTimeLimitExceeded()
            return ([
                {"tag": "C3", "description": "MOISTURE RESISTANT GWB ON METAL STUDS", "material": "GWB",
                 "requires_review": True, "evidence": {"text": "MOISTURE RESISTANT GWB ON METAL STUDS"}}
            ], {"model": "gemini-test", "calls": 1})

        monkeypatch.setattr(providers, "recheck_wall_types", recheck)
        with session() as db:
            reply = qto_assistant._document_rescan(db, "project", user, "Rescan page 1", sheet_id)
            assert "rescan requested" in reply["answer"]
        assert refreshed == [[schedule["sheet_id"]]]
        with session() as db:
            pending = db.query(AiRun).filter_by(kind=wall_workflow.CATALOG, status="queued").one()
            assert pending.result["rescan_classified"] == [schedule["sheet_id"]]
            assert {entry["tag"] for entry in db.get(WallPage, schedule["sheet_id"]).wall_types} == {"A2", "B2"}
            pending_id = pending.id
        # A timeout during extraction must retry that stage, without reclassifying or losing earlier definitions.
        classifications = events.count(("classify", 1))
        ai_tasks.run_ai_job(pending_id)
        assert len(rechecks) == 2 and events.count(("classify", 1)) == classifications
        assert refreshed == [[schedule["sheet_id"]]]
        recovered = client.get(project_url).json()["files"][0]
        assert {entry["tag"] for entry in recovered["wall_types"]} == {"A2", "B2", "C3"}
        with session() as db:
            assert db.get(WallInstance, stable_wall_id).review_status == "kept"


# --- vector geometry annotation -------------------------------------------------------------------------------------


def _vector_fixture(monkeypatch, tmp_path, tags):
    """A vector PDF page with one drawn two-line wall and a diamond tag per entry of `tags` (centre x, leader?)."""
    settings = wall_workflow.settings
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "gemini_api_key", "test-only")
    monkeypatch.setattr(settings, "ai_daily_budget_usd", 0)
    path = tmp_path / "vector.pdf"
    with fitz.open() as document:
        page = document.new_page(width=700, height=500)
        for i in range(450):  # enough drawing objects for the page to count as vector
            x, y = 20 + (i % 30) * 20, 300 + (i // 30) * 10
            page.draw_line((x, y), (x + 3, y + 5), width=0.3)
        page.draw_line((70, 140), (310, 140), width=2)
        page.draw_line((70, 146), (310, 146), width=2)
        for cx, leader in tags:
            points = [(cx, 92), (cx + 8, 100), (cx, 108), (cx - 8, 100)]
            for a, b in zip(points, points[1:] + points[:1]):
                page.draw_line(a, b, width=0.5)
            if leader:
                page.draw_line((cx, 108), (cx, 140), width=0.5)
        document.save(path)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans"),
                PlanFile(id="file", project_id="project", filename="v.pdf", path=str(path), status="ready")])
    db.flush()
    sheet = Sheet(id="sheet", project_id="project", file_id="file", page_index=0, image_path="x", thumb_path="x",
                  width=700, height=500, dpi=72, pixels_per_foot=9, scale_verified=True)
    run = AiRun(id="run", project_id="project", sheet_id="sheet", kind=wall_workflow.WORKFLOW, status="running",
                input_tokens=0, output_tokens=0)
    walls = [WallInstance(id=f"w{i}", sheet_id="sheet", position=i, wall_type={"tag": "A2"},
                          detection={"tag": "A2", "detection_box": [cx - 8, 92, cx + 8, 108]})
             for i, (cx, _) in enumerate(tags)]
    db.add_all([sheet, run, *walls])
    db.commit()
    return db, sheet, run, walls


def _forbid_gemini_drawing(monkeypatch):
    def forbidden(*args):
        raise AssertionError("Gemini drawing must not be called")

    monkeypatch.setattr(providers, "annotate_walls", forbidden)


def test_vector_page_walls_are_traced_without_any_ai_call(monkeypatch, tmp_path):
    db, sheet, run, walls = _vector_fixture(monkeypatch, tmp_path, [(190, True)])
    _forbid_gemini_drawing(monkeypatch)
    monkeypatch.setattr(wall_workflow.settings, "gemini_api_key", "")  # not needed when every wall is traced
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    annotation = walls[0].annotation
    assert annotation["model"] == "vector-geometry" and len(annotation["boundaries"]) == 2
    assert annotation["method"] == "leader" and annotation["confidence"] >= 0.9 and annotation["processed_at"]
    assert (run.cost_usd or 0) == 0 and "usage" not in (run.result or {})


def test_untraceable_tags_fall_back_to_gemini_only_for_those_walls(monkeypatch, tmp_path):
    db, sheet, run, walls = _vector_fixture(monkeypatch, tmp_path, [(190, True), (500, False)])
    asked = []

    def annotate(image, batch):
        asked.append([wall["id"] for wall in batch])
        return {wall["id"]: {"boundaries": [[[1, 1], [2, 2]], [[1, 3], [2, 4]]], "centerline": [],
                             "confidence": .8, "reason": "drawn"} for wall in batch}, {"model": "gemini-x"}

    monkeypatch.setattr(providers, "annotate_walls", annotate)
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    assert asked == [["w1"]]
    assert walls[0].annotation["model"] == "vector-geometry" and walls[1].annotation["model"] == "gemini-x"


def test_scanned_page_uses_gemini_for_every_wall(monkeypatch, tmp_path):
    db, sheet, run, walls = _vector_fixture(monkeypatch, tmp_path, [(190, True)])
    from app.services.detection import tag_walls

    monkeypatch.setattr(tag_walls, "is_vector_page", lambda page: False)
    monkeypatch.setattr(providers, "annotate_walls", lambda image, batch: (
        {batch[0]["id"]: {"boundaries": [], "centerline": [], "confidence": .5, "reason": "scan"}},
        {"model": "gemini-x"}))
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    assert walls[0].annotation["model"] == "gemini-x"


def _ambiguous(monkeypatch, choice):
    from app.services.detection import tag_walls

    geometry = {"boundaries": [[[0, 0], [9, 0]], [[0, 5], [9, 5]]], "centerline": [[0, 2], [9, 2]]}
    other = {"boundaries": [[[0, 20], [9, 20]], [[0, 25], [9, 25]]], "centerline": [[0, 22], [9, 22]]}
    monkeypatch.setattr(tag_walls, "trace_tags", lambda page, dpi, ppf, tags: {tags[0]["id"]: {
        **geometry, "confidence": .75, "method": "leader", "reason": "leader", "ambiguous": True,
        "candidates": [geometry, other]}})
    stub = types.ModuleType("app.services.ai.wall_choice")
    stub.choose_wall = choice

    def claude_unavailable(*args):
        raise llm.AIError("Claude is not available in this test.")

    stub.choose_wall_claude = claude_unavailable
    monkeypatch.setitem(sys.modules, "app.services.ai.wall_choice", stub)
    monkeypatch.setattr(ai_package, "wall_choice", stub, raising=False)
    return other


def test_ambiguous_tag_is_resolved_by_the_cheap_choice_call(monkeypatch, tmp_path):
    db, sheet, run, walls = _vector_fixture(monkeypatch, tmp_path, [(190, True)])
    calls = []

    def choose(image, box, tag, candidates):
        calls.append((tag, len(candidates)))
        return 1, {"model": "gemini-2.5-flash-lite", "input_tokens": 100, "output_tokens": 5}

    other = _ambiguous(monkeypatch, choose)
    _forbid_gemini_drawing(monkeypatch)
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    assert calls == [("A2", 2)]
    assert walls[0].annotation["boundaries"] == other["boundaries"]
    assert walls[0].annotation["model"] == "gemini-2.5-flash-lite"
    assert run.result["usage"]["gemini"]["calls"] == 1


def test_unsure_or_failed_choice_keeps_the_best_guess_for_review(monkeypatch, tmp_path):
    db, sheet, run, walls = _vector_fixture(monkeypatch, tmp_path, [(190, True)])
    _ambiguous(monkeypatch, lambda *a: (None, {"model": "gemini-2.5-flash-lite"}))
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    assert walls[0].annotation["confidence"] == 0.3 and len(walls[0].annotation["boundaries"]) == 2
    assert walls[0].annotation["reason"] == "The model could not tell which wall the tag names."

    def failing(*args):
        raise llm.AIError("Gemini timed out.")

    walls[0].annotation = None
    _ambiguous(monkeypatch, failing)
    with Image.new("RGB", (700, 500), "white") as image:
        assert wall_workflow._annotate(run, db, sheet, image, walls)
    assert walls[0].annotation["confidence"] <= 0.3 and "review" in walls[0].annotation["reason"]
    assert len(walls[0].annotation["boundaries"]) == 2


def test_one_page_that_breaks_does_not_stop_the_other_pages(monkeypatch):
    """Any failure while reading one page (not only a model error) becomes that page's error; the others are kept."""
    from types import SimpleNamespace

    from app.services.ai import llm, wall_workflow

    monkeypatch.setattr(wall_workflow, "_check_budget", lambda db, run: None)
    db = SimpleNamespace(commit=lambda: None)
    run = SimpleNamespace(result={}, input_tokens=0, output_tokens=0, cost_usd=0.0, model=None)

    def read(path):
        if path == "broken.png":
            raise OSError("cannot identify image file")
        return {"page": path}, {"model": "jev-test", "input_tokens": 1, "output_tokens": 1}

    results = wall_workflow._call_many(db, run, "jev", read, [("a.png",), ("broken.png",), ("c.png",)])
    assert results[0][0] == {"page": "a.png"} and results[2][0] == {"page": "c.png"}
    assert isinstance(results[1], llm.AIError) and "could not be read" in str(results[1])
