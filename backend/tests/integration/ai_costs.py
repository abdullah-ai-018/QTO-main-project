"""AI spending guard (Task 5): daily budget, no repeat of a job in progress, cost report.
Makes no AI calls: the worker hand-off is switched off. Runs in the backend container."""
import json
import urllib.request

from fastapi import HTTPException

import app.routers.ai as ai_router
from app.core.config import settings
from app.core.db import SessionLocal
from app.models import AiRun, Project, Sheet, User
from app.seed import main as seed

API = "http://localhost:8000"


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def refused(fn, status):
    try:
        fn()
    except HTTPException as e:
        return e.status_code == status, e.detail
    return False, "accepted"


seed()
ai_router.run_ai_job_task.delay = lambda *a, **k: None  # never reach a real model
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
sheet = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).first()
made = []

# Spent today: one finished run that cost $3 (priced) and one whose price is unknown.
done = AiRun(project_id=proj.id, sheet_id=sheet.id, kind="wall_check", status="done", model="claude-sonnet-5-5",
             input_tokens=1000, output_tokens=100, cost_usd=3.0)
unpriced = AiRun(project_id=proj.id, sheet_id=sheet.id, kind="sheet_info", status="done", model="mystery-model",
                 input_tokens=500, output_tokens=50, cost_usd=None)
db.add_all([done, unpriced])
db.commit()
made += [done.id, unpriced.id]
check(ai_router.spent_today(db, user.org_id) >= 3.0, "today's spend is added up per company")

settings.ai_daily_budget_usd = 2.0
ok, why = refused(lambda: ai_router.enqueue(db, [AiRun(project_id=proj.id, sheet_id=sheet.id, kind="wall_workflow")], user), 402)
check(ok and "budget" in why, f"over the daily budget: refused with 402 ({why})")
settings.ai_daily_budget_usd = 0.0

first = AiRun(project_id=proj.id, sheet_id=sheet.id, kind="wall_workflow", created_by=user.id)
ai_router.enqueue(db, [first], user)
made.append(first.id)
check(first.status == "queued", "no budget set: job queued")
ok, why = refused(lambda: ai_router.enqueue(db, [AiRun(project_id=proj.id, sheet_id=sheet.id, kind="wall_workflow")], user), 409)
check(ok, f"same task on the same sheet while queued: refused with 409 ({why})")
other = AiRun(project_id=proj.id, sheet_id=sheet.id, kind="wall_reverify", created_by=user.id)
ai_router.enqueue(db, [other], user)
made.append(other.id)
check(True, "a different task on the same sheet is allowed")

_, tok = None, json.loads(urllib.request.urlopen(urllib.request.Request(
    API + "/auth/login", data=json.dumps({"email": "demo@example.com", "password": "demo12345"}).encode(),
    headers={"Content-Type": "application/json"})).read())["token"]
cost = json.loads(urllib.request.urlopen(urllib.request.Request(
    f"{API}/projects/{proj.id}/ai/cost", headers={"Authorization": f"Bearer {tok}"})).read())
check(cost["total_usd"] >= 3.0 and cost["by_kind"].get("wall_check", 0) >= 3.0 and cost["unpriced_runs"] >= 1
      and cost["by_model"].get("claude-sonnet-5-5", 0) >= 3.0 and len(cost["by_day"]) >= 1, f"cost report {cost}")

# Leave nothing queued behind: a stuck "queued" run would block that task on this sheet.
for rid in made:
    r = db.get(AiRun, rid)
    if r.status in ("queued", "running"):
        r.status, r.error = "failed", "test run, never sent"
db.commit()
db.close()
print("ALL AI COST TESTS PASSED")
