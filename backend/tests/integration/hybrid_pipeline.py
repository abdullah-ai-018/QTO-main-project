"""Legacy wall runs cannot start or bypass the selected-page AI workflow."""

import json
import urllib.request

from app.core.db import SessionLocal
from app.models import AiRun, Project, Sheet, User
from app.seed import main as seed
from app.services.ai.ai_tasks import run_ai_job
from app.services.detection.runs import detect_job

API = "http://localhost:8000"


def call(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, None


seed()
_, login = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
with SessionLocal() as db:
    user = db.query(User).filter(User.email == "demo@example.com").first()
    project = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
    sheet = db.query(Sheet).filter(Sheet.project_id == project.id).order_by(Sheet.sort_order).first()
    legacy = AiRun(project_id=project.id, sheet_id=sheet.id, kind="wall_detect", status="queued")
    db.add(legacy)
    db.commit()
    old_check = AiRun(project_id=project.id, sheet_id=sheet.id, kind="wall_check", parent_id=legacy.id, status="queued")
    db.add(old_check)
    db.commit()

    detect_job(legacy.id)
    run_ai_job(old_check.id)
    db.refresh(legacy)
    db.refresh(old_check)
    assert legacy.result is None
    assert old_check.status == "failed" and old_check.result is None
    assert call("POST", f"/ai/runs/{legacy.id}/wall-check", {}, login["token"])[0] == 404
    assert call("POST", f"/ai/runs/{legacy.id}/apply-walls",
                {"walls": [{"index": 0, "classification_id": "unused"}]}, login["token"])[0] == 404
    status, saved = call("GET", f"/ai/runs/{old_check.id}", token=login["token"])
    assert status == 200 and saved["parent_id"] == legacy.id and saved["status"] == "failed"

print("ALL STANDALONE WALL RUN TESTS PASSED")
