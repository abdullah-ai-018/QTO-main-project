"""Jobs left "running" or "queued" by a worker that died are cleared, so they stop blocking a fresh run.
Runs in the backend container against the live API and worker."""
import json
import time
import urllib.request

from sqlalchemy import text

from app.core.db import SessionLocal
from app.models import AiRun, Project, User
from app.seed import main as seed
from app.services.ai.ai_tasks import run_ai_job

API = "http://localhost:8000"


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read()
            return r.status, json.loads(c) if c else None
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


seed()
tok = json.loads(urllib.request.urlopen(urllib.request.Request(
    API + "/auth/login", data=json.dumps({"email": "demo@example.com", "password": "demo12345"}).encode(),
    headers={"Content-Type": "application/json"})).read())["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
_, sheets = call("GET", f"/projects/{proj.id}/sheets", token=tok)
plan = sheets[0]["id"]

dead = AiRun(project_id=proj.id, sheet_id=plan, kind="wall_detect", status="running")
lost = AiRun(project_id=proj.id, sheet_id=plan, kind="room_detect", status="queued")
busy = AiRun(project_id=proj.id, sheet_id=plan, kind="door_detect", status="running")
db.add_all([dead, lost, busy])
db.commit()
# Backdate them as a crashed worker would leave them (raw SQL: the ORM would stamp updated_at = now).
db.execute(text("UPDATE ai_runs SET updated_at = now() - interval '31 minutes' WHERE id = :i"), {"i": dead.id})
db.execute(text("UPDATE ai_runs SET created_at = now() - interval '7 hours', updated_at = now() - interval '7 hours' WHERE id = :i"), {"i": lost.id})
db.execute(text("UPDATE ai_runs SET updated_at = now() - interval '5 minutes' WHERE id = :i"), {"i": busy.id})
db.commit()

s, status = call("GET", f"/projects/{proj.id}/detect-status", token=tok)
by = {r["kind"]: r for r in status if r["sheet_id"] == plan}
check(by["wall_detect"]["status"] == "failed" and "worker" in (by["wall_detect"]["error"] or ""),
      "running 31 min with no update: marked failed, with a reason")
check(by["room_detect"]["status"] == "failed", "queued 7 hours and never started: marked failed")
check(by["door_detect"]["status"] == "running", "running 5 min: left alone, it may still be working")

s, runs = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [plan], "kinds": ["walls", "doors"]}, tok)
check(s == 201 and [r["kind"] for r in runs] == ["wall_detect"], "walls can run again; doors still busy, skipped")
for _ in range(60):
    _, r = call("GET", f"/ai/runs/{runs[0]['id']}", token=tok)
    if r["status"] in ("done", "failed"):
        break
    time.sleep(1)
check(r["status"] == "done" and len(r["result"]["walls"]) == 29, "the fresh walls run finished on the worker")

# A job marked failed (stuck, or failed before) is not run again when Celery delivers its message twice.
paid = AiRun(project_id=proj.id, sheet_id=plan, kind="sheet_info", status="failed", error="stuck")
db.add(paid)
db.commit()
run_ai_job(paid.id)
db.refresh(paid)
check(paid.status == "failed" and paid.input_tokens == 0, "a failed AI job is not re-run by a repeated message")

db.execute(text("UPDATE ai_runs SET status = 'failed', error = 'test' WHERE id IN (:a, :b)"), {"a": busy.id, "b": paid.id})
db.commit()
db.close()
print("ALL STUCK JOB TESTS PASSED")
