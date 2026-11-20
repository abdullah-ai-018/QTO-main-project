"""Offline API/worker integration with real PDF rendering and stubbed provider transports."""

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as db_module
from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Organization, Project, User, WallInstance
from app.routers import ai, files, sheets, walls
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

    def classify(image, lines, page):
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
        assert events == [("classify", 1), ("classify", 2), ("classify", 3), ("extract", 1)]
        done_catalog = client.post(f"/files/{file_id}/wall-workflow").json()
        assert done_catalog["status"] == "done" and events[-1] == ("extract", 1)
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
        assert [value for name, value in events if name == "identify"] == [(700, 500)]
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
        assert sum(name == "identify" for name, _ in events) == 2
        assert sum(name == "annotate" for name, _ in events) == 2

        other = f"/sheets/{second_floor['sheet_id']}"
        assert not client.get(other + "/wall-workflow").json()["scale_verified"]
        paused = client.post(other + "/wall-workflow").json()
        assert paused["status"] == "waiting_scale"
        assert paused["stage"] == "scale_verification" and not paused["red_ready"] and paused["walls"] == []
        assert paused["scale_verification"]["method"] == "unresolved"
        client.patch(other, json={"pixels_per_foot": 10, "scale_source": "calibrated"})
        second_wall = client.post(other + "/wall-workflow").json()["walls"][0]
        assert second_wall["id"] != stable_wall_id and second_wall["color"] == kept["wall_type"]["color"]
        client.patch(sheet_url, json={"scale_verified": False})
        hidden = client.get(workflow_url).json()
        assert hidden["status"] == "waiting_scale" and not hidden["red_ready"] and hidden["walls"] == []
        assert client.post(review_url, json={"action": "remove"}).status_code == 409
        assert client.post(f"{sheet_url}/detect-doors", json={}).status_code == 404
        assert client.post("/projects/project/ai/sheet-info", json={}).status_code == 404
