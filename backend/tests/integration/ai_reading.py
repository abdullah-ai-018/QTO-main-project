"""Phase 2 test with a mocked LLM. Runs inside the backend container."""
import json
import os
import urllib.request

from app.core.db import SessionLocal
from app.models import AiRun, Classification, Project, Sheet, User
from app.seed import main as seed
from app.services.ai import ai_tasks, llm

API = "http://localhost:8000"
captured = {}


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


def fake_extract(system, content, schema, max_tokens=16000, **kw):
    kind = "sheet" if "sheet_number" in schema["properties"] else "walls" if "wall_types" in schema["properties"] else "doors"
    captured[kind] = content
    usage = {"model": "mock", "input_tokens": 1000, "output_tokens": 200}
    if kind == "sheet":
        return {"sheet_number": "A-601", "sheet_title": "PARTITION TYPES & SCHEDULES", "discipline": "architectural",
                "sheet_type": "partition_types", "primary_scale": {"label": '1/4" = 1\'-0"', "paper_inches_per_foot": 0.25},
                "contains_partition_types": True, "contains_door_schedule": True, "confidence": "high", "notes": ""}, usage
    if kind == "walls":
        return {"wall_types": [
            {"tag": "A1", "description": '3-5/8" studs, 1 layer 5/8" X each side', "stud_size": '3-5/8"', "stud_gauge": "20GA",
             "stud_spacing_in": 16, "side1_layers": 1, "side2_layers": 1, "board_type": '5/8" Type X', "fire_rating": "",
             "insulation": False, "height_note": "to deck", "confidence": "high"},
            {"tag": "B1", "description": "furring, 1 layer one side", "stud_size": '1-5/8"', "stud_gauge": "", "stud_spacing_in": 24,
             "side1_layers": 1, "side2_layers": 0, "board_type": '5/8" GWB', "fire_rating": "", "insulation": False,
             "height_note": "", "confidence": "high"},
            {"tag": "C1", "description": "6in studs 2 layers / 1 layer", "stud_size": '6"', "stud_gauge": "18GA", "stud_spacing_in": 16,
             "side1_layers": 2, "side2_layers": 1, "board_type": '5/8" Type X', "fire_rating": "", "insulation": True,
             "height_note": "", "confidence": "medium"}], "notes": ""}, usage
    return {"doors": [
        {"mark": "101", "width_in": 36, "height_in": 84, "quantity": 1, "door_type": "A", "frame": "HM", "fire_rating": ""},
        {"mark": "102", "width_in": 36, "height_in": 84, "quantity": 1, "door_type": "A", "frame": "HM", "fire_rating": ""},
        {"mark": "104", "width_in": 72, "height_in": 84, "quantity": 1, "door_type": "B", "frame": "HM", "fire_rating": ""},
        {"mark": "105", "width_in": 36, "height_in": 84, "quantity": 1, "door_type": "A", "frame": "HM", "fire_rating": "20 MIN"},
        {"mark": "X", "width_in": None, "height_in": None, "quantity": 1, "door_type": "", "frame": "", "fire_rating": ""}],
        "notes": ""}, usage


# --- seed a fresh demo project (3 sheets) ---
seed()
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
sheets = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).all()
check(len(sheets) == 3, "seed has 3 sheets incl. legend page")
legend = sheets[2]
db.close()

s, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
s, st = call("GET", "/ai/status", token=tok)
if st["enabled"]:
    print("SKIP no-key checks: an API key is set (checked status:", st["model"], ")")
else:
    check(st["model"] == "claude-opus-5-5", "AI status: disabled without key, model opus 5.5")
    s, _ = call("POST", f"/projects/{proj.id}/ai/sheet-info", {}, tok)
    check(s == 503, "AI endpoints refuse cleanly when no key")

# --- real SDK path with a fake key: request is built and rejected by auth ---
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-invalid-test-key"
try:
    llm.extract_json("sys", [{"type": "text", "text": "hi"}], ai_tasks.SHEET_INFO_SCHEMA, max_tokens=100)
    check(False, "fake key should fail")
except llm.AIError as e:
    print("   real API with fake key ->", e)
    check("not valid" in str(e) or "rejected" in str(e), "SDK request built, error mapped to friendly message")

# --- mocked jobs ---
llm.extract_json = fake_extract
ai_tasks.llm.extract_json = fake_extract
db = SessionLocal()
r1 = AiRun(project_id=proj.id, sheet_id=legend.id, kind="sheet_info")
# legend region in image px: page coords 140..1300 x 170..560 at dpi
k = legend.dpi / 72
r2 = AiRun(project_id=proj.id, sheet_id=legend.id, kind="wall_types", rect=[140 * k, 170 * k, 1300 * k, 560 * k])
r3 = AiRun(project_id=proj.id, sheet_id=legend.id, kind="door_schedule", rect=[140 * k, 680 * k, 900 * k, 960 * k])
r4 = AiRun(project_id=proj.id, sheet_id=legend.id, kind="wall_types", rect=[0, 0, 5, 5])
db.add_all([r1, r2, r3, r4]); db.commit()
ids = [r1.id, r2.id, r3.id, r4.id]
db.close()
for i in ids:
    ai_tasks.run_ai_job(i)

s, run1 = call("GET", f"/ai/runs/{ids[0]}", token=tok)
check(run1["status"] == "done", "sheet info run done")
p = run1["result"]["proposal"]
check(abs(p["pixels_per_foot"] - legend.dpi * 0.25) < 0.01, "AI scale -> pixels per foot")
sheet_text = captured["sheet"][-1]["text"]
check("A-601" in sheet_text and "PARTITION" in sheet_text, "page text sent with the title block request")
check(sum(1 for b in captured["sheet"] if b["type"] == "image") == 2, "full sheet + title block close-up sent")

wall_text = captured["walls"][-1]["text"]
check("A1" in wall_text and "C1" in wall_text and "DOOR SCHEDULE" not in wall_text, "legend region text cropped correctly")
door_text = captured["doors"][-1]["text"]
check("101" in door_text and "MARK" in door_text and "A1" not in door_text, "schedule region text cropped correctly")

s, run2 = call("GET", f"/ai/runs/{ids[1]}", token=tok)
props = run2["result"]["proposals"]
by = {x["tag"]: x for x in props}
check(by["A1"]["sides"] == 2 and by["A1"]["layers"] == 1, "A1 -> 2 sides x 1 layer")
check(by["B1"]["sides"] == 1 and by["B1"]["layers"] == 1 and by["B1"]["stud_spacing_in"] == 24, "B1 -> 1 side, 24 in spacing")
check(by["C1"]["sides"] == 1 and by["C1"]["layers"] == 3, "C1 asymmetric 2+1 -> 3 layers total")

s, run3 = call("GET", f"/ai/runs/{ids[2]}", token=tok)
dp = run3["result"]["proposals"]
check(len(dp) == 2, "doors grouped by size (rows without size skipped)")
d30 = next(x for x in dp if x["opening_width_ft"] == 3)
check(d30["schedule_qty"] == 3 and d30["opening_height_ft"] == 7 and "101" in d30["notes"], "3'-0\" x 7'-0\" x3 with marks")

s, run4 = call("GET", f"/ai/runs/{ids[3]}", token=tok)
check(run4["status"] == "failed" and "too small" in run4["error"], "tiny region fails with a clear message")

# --- apply ---
s, sh = call("POST", f"/ai/runs/{ids[0]}/apply-sheet-info", {"fields": ["number", "title", "scale", "type"]}, tok)
check(s == 200 and sh["number"] == "A-601" and sh["scale_source"] == "ai" and sh["sheet_type"] == "partition_types", "apply sheet info")

clean = lambda x: {k: v for k, v in x.items() if k != "exists"}
s, created = call("POST", f"/ai/runs/{ids[1]}/apply-classifications", {"items": [clean(x) for x in props]}, tok)
check(s == 201 and len(created) == 3 and created[0]["source"] == "ai" and created[0]["tag"] == "A1", "create wall types from AI")
a1 = created[0]

door_items = [dict(clean(x), deduct_from_id=a1["id"]) for x in dp]
s, dcreated = call("POST", f"/ai/runs/{ids[2]}/apply-classifications", {"items": door_items}, tok)
check(s == 201 and dcreated[0]["deduct_from_id"] == a1["id"], "create door openings linked to A1")

# Draw 100 ft of A1 on the floor plan (scale 1/8")
plan = sheets[0]
ppf = plan.pixels_per_foot
call("POST", f"/sheets/{plan.id}/items", {"classification_id": a1["id"], "points": [[10, 10], [10 + 100 * ppf, 10]]}, tok)
s, summ = call("GET", f"/projects/{proj.id}/summary", token=tok)
row = next(r for r in summ["rows"] if r["classification_id"] == a1["id"])
# gross 100*10*2*1 = 2000; doors: 3*(3*7) + 1*(6*7) = 63+42 = 105 sf opening x 2 sides = 210
print("   A1:", {k: row[k] for k in ("board_sqft", "openings_deducted_sqft", "board_sheets")})
check(row["openings_deducted_sqft"] == 210 and row["board_sqft"] == 1790, "door schedule openings deducted from wall board")
drow = next(r for r in summ["rows"] if r["classification_id"] == dcreated[0]["id"])
check(drow["quantity"] == drow["opening_qty"], "opening row shows schedule qty when nothing counted")

s, bad = call("PATCH", f"/classifications/{dcreated[0]['id']}", {"deduct_from_id": dcreated[1]["id"]}, tok)
check(s == 400, "cannot deduct from a non-wall condition")
s, _ = call("DELETE", f"/classifications/{a1['id']}", token=tok)
s, cl = call("GET", f"/projects/{proj.id}/classifications", token=tok)
check(all(c["deduct_from_id"] is None for c in cl if c["kind"] == "count"), "deleting wall clears door links")

s = urllib.request.urlopen(urllib.request.Request(API + f"/projects/{proj.id}/export.xlsx", headers={"Authorization": f"Bearer {tok}"})).status
check(s == 200, "excel export still works")
print("ALL PHASE 2 TESTS PASSED")
