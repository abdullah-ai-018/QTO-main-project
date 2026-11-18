"""Find walls, rooms and doors on many sheets through the Celery worker. Runs in the backend container
against the live API and worker."""
import json
import time
import urllib.request
import uuid

from app.core.db import SessionLocal
from app.models import AiRun, Project, User
from app.seed import DEMO_EXPECTED_LF, main as seed

API = "http://localhost:8000"


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read()
            return r.status, json.loads(c) if c else None
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


seed()
_, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
db.close()
_, sheets = call("GET", f"/projects/{proj.id}/sheets", token=tok)
plan, legend = sheets[0], next(s for s in sheets if not s["pixels_per_foot"])

t0 = time.time()
s, runs = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [plan["id"]], "kinds": ["walls", "rooms", "doors"]}, tok)
check(s == 201 and len(runs) == 3 and all(r["status"] == "queued" for r in runs), f"3 jobs queued, answered in {time.time() - t0:.2f}s")

done = {}
for _ in range(120):
    for r in runs:
        if r["id"] not in done:
            _, cur = call("GET", f"/ai/runs/{r['id']}", token=tok)
            if cur["status"] in ("done", "failed"):
                done[r["id"]] = cur
    if len(done) == 3:
        break
    time.sleep(1)
check(len(done) == 3 and all(r["status"] == "done" for r in done.values()), f"worker finished all 3 in {time.time() - t0:.0f}s")
by = {r["kind"]: r["result"] for r in done.values()}
check(abs(by["wall_detect"]["stats"]["total_lf"] - DEMO_EXPECTED_LF) < 9 and len(by["wall_detect"]["walls"]) == 29,
      f"walls from the worker: {len(by['wall_detect']['walls'])}, {by['wall_detect']['stats']['total_lf']} LF")
check(len(by["room_detect"]["rooms"]) == 13, "rooms from the worker: 13")
check(len(by["door_detect"]["doors"]) == 12, "doors from the worker: 12")
check(by["wall_detect"].get("rejected") is not None, "removed walls come along for review")

# A task already waiting on a sheet is not queued again; other tasks still are.
db = SessionLocal()
stuck = AiRun(project_id=proj.id, sheet_id=plan["id"], kind="wall_detect", status="queued")
db.add(stuck)
db.commit()
s, again = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [plan["id"]], "kinds": ["walls", "doors"]}, tok)
check(s == 201 and [r["kind"] for r in again] == ["door_detect"], "walls already waiting: only doors queued")
stuck.status = "failed"
db.commit()
db.close()

s, _ = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [legend["id"]], "kinds": ["walls"]}, tok)
check(s == 400, "a sheet without a scale is refused")
s, _ = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [str(uuid.uuid4())], "kinds": ["walls"]}, tok)
check(s == 404, "a sheet from elsewhere is refused")
s, _ = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [plan["id"]], "kinds": ["ceilings"]}, tok)
check(s == 422, "an unknown kind is refused")
_, r2 = call("POST", "/auth/register", {"email": f"b{uuid.uuid4().hex[:8]}@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("POST", f"/projects/{proj.id}/detect-batch", {"sheet_ids": [plan["id"]], "kinds": ["walls"]}, r2["token"])
check(s == 404, "another company cannot queue jobs here")
print("ALL BATCH DETECT TESTS PASSED")
