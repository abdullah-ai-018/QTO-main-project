"""Live AI wall check on the demo plan with real keys: accuracy, tokens, cost. Runs in the backend container."""
import json
import sys
import time
import urllib.request

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import AiRun, Project, Sheet, User
from app.seed import main as seed
from app.services.ai.ai_tasks import run_ai_job

API = "http://localhost:8000"
# $ per million tokens (input, output). Claude from Anthropic docs; DeepSeek/Gemini/Jev from third-party listings.
PRICE = {"claude-sonnet-5-5": (2, 10), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4, 20),
         "deepseek": (0.22, 0.88), "gemini": (2, 12), "jev": (0.042, 0)}


def call(method, path, body=None, token=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"null")


tier1 = sys.argv[1] if len(sys.argv) > 1 else settings.wall_check_tier1
settings.wall_check_tier1 = tier1
seed()
tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
plan = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).first()
db.close()
a1 = call("POST", f"/projects/{proj.id}/classifications", {"name": "A1 partition", "kind": "linear", "tag": "A1"}, tok)
b1 = call("POST", f"/projects/{proj.id}/classifications", {"name": "B1 furring", "kind": "linear", "tag": "B1", "sides": 1}, tok)
run = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
walls = run["result"]["walls"]

db = SessionLocal()
cr = AiRun(project_id=proj.id, sheet_id=plan.id, kind="wall_check", parent_id=run["id"], created_by=user.id)
db.add(cr)
db.commit()
cid = cr.id
db.close()
t = time.time()
run_ai_job(cid)
db = SessionLocal()
r = db.get(AiRun, cid)
print(f"tier1={tier1} tier2={settings.wall_check_tier2!r} status={r.status} time={time.time() - t:.0f}s error={r.error}")
res = r.result or {}
print("models:", res.get("models"), "errors:", res.get("errors"))
print("counts:", res.get("counts"), "escalated:", res.get("escalated"), "sent:", res.get("sent_to_escalation"))
dec = res.get("walls", [])
ok_wall = sum(d["verdict"] == "wall" for d in dec)
print(f"accuracy: {ok_wall}/{len(walls)} real walls accepted automatically, "
      f"{sum(d['verdict'] == 'review' for d in dec)} left for review, "
      f"{sum(d['verdict'] in ('not_wall', 'not_drywall') for d in dec)} wrongly rejected")
tagged = {i: w["classification_id"] for i, w in enumerate(walls) if w["classification_id"]}
right = sum(1 for d in dec if d["index"] in tagged and d["classification_id"] == tagged[d["index"]])
print(f"types on tagged walls: {right}/{len(tagged)} correct")
total = 0.0
for p, u in (res.get("usage") or {}).items():
    m = res["models"].get(p, p)
    key = m if m in PRICE else p
    pin, pout = PRICE.get(key, (0, 0))
    cost = u["input_tokens"] / 1e6 * pin + u["output_tokens"] / 1e6 * pout
    total += cost
    print(f"  {p:9s} {m:22s} calls={u['calls']} in={u['input_tokens']} out={u['output_tokens']} ~${cost:.4f}")
print(f"estimated cost for this sheet: ~${total:.4f}")
for d in dec:
    if d["verdict"] in ("not_wall", "not_drywall"):
        w = walls[d["index"]]
        print("  REJECTED:", d["index"], w["length_ft"], "ft", w["thickness_in"], "in", d["why"], [(v["provider"], v["reason"][:90]) for v in d["votes"]])
for d in dec[:3]:
    print("  sample:", d["index"], d["verdict"], "|", d["why"], "|", [(v["provider"], v["is_wall"], v["type_tag"], v["confidence"], v["reason"][:70]) for v in d["votes"]])
db.close()
