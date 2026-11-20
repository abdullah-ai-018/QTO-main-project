"""Check that historical labels and manual walls can still be exported."""
import io
import json
import urllib.request
import zipfile

from PIL import Image

from app.core.db import SessionLocal
from app.models import AiRun, Project, Sheet, TakeoffItem, User, WallLabel, uid
from app.seed import main as seed

API = "http://localhost:8000"


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None, raw=False):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read()
            return r.status, (c if raw else (json.loads(c) if c else None))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


seed()
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
plan = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).first()
db.close()

_, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
_, classes = call("GET", f"/projects/{proj.id}/classifications", token=tok)
wall = next(c for c in classes if c["kind"] == "linear")

s, st0 = call("GET", f"/projects/{proj.id}/training/stats", token=tok)
check(s == 200 and st0["sheets_labeled"] == 0, f"fresh project has no labels {st0}")

# Simulate saved records from before the route was retired.
walls = [
    {"points": [[500, y], [2500, y]]} for y in (1000, 1500, 2000)
]
with SessionLocal() as db:
    run = AiRun(id=uid(), project_id=proj.id, sheet_id=plan.id, kind="wall_detect", status="applied")
    db.add(run)
    db.flush()
    for index, measurement in enumerate(walls):
        points = measurement["points"]
        item = TakeoffItem(id=uid(), sheet_id=plan.id, classification_id=wall["id"], kind="linear",
                           points=points, quantity=2000 / plan.pixels_per_foot)
        db.add(item)
        db.add(WallLabel(project_id=proj.id, sheet_id=plan.id, run_id=run.id, wall_index=index, label="wall",
                         points=points, thickness_in=5, length_ft=item.quantity,
                         classification_id=wall["id"], item_id=item.id))
    db.add(WallLabel(project_id=proj.id, sheet_id=plan.id, run_id=run.id, wall_index=8, label="not_wall",
                     points=[[0, 0], [20, 0]], thickness_in=1, length_ft=1))
    db.commit()


# A wall drawn by hand (missed by the detector).
s, manual = call("POST", f"/sheets/{plan.id}/items",
                 {"classification_id": wall["id"], "kind": "linear", "points": [[100, 100], [400, 100], [400, 300]]}, tok)
check(s == 201, "manual wall drawn")
s, sh = call("PATCH", f"/sheets/{plan.id}", {"walls_complete": True}, tok)
check(s == 200 and sh["walls_complete"] is True, "sheet marked complete")

s, st = call("GET", f"/projects/{proj.id}/training/stats", token=tok)
check(st == {"sheets_labeled": 1, "sheets_complete": 1, "walls": 3, "not_walls": 1, "manual_walls": 1}, f"stats {st}")

s, data = call("GET", f"/projects/{proj.id}/training/export.zip", token=tok, raw=True)
check(s == 200, "export works")
z = zipfile.ZipFile(io.BytesIO(data))
names = z.namelist()
folder = next(nm.split("/")[0] for nm in names if nm.endswith("labels.json"))
check({"README.txt", "manifest.json", f"{folder}/image.png", f"{folder}/mask.png", f"{folder}/labels.json"} <= set(names), f"zip files {names}")
meta = json.loads(z.read(f"{folder}/labels.json"))
check(len(meta["walls"]) == 4 and len(meta["not_walls"]) == 1, "labels.json counts")
check(sum(w["source"] == "manual" for w in meta["walls"]) == 1, "manual wall marked manual")
img = Image.open(io.BytesIO(z.read(f"{folder}/image.png")))
mask = Image.open(io.BytesIO(z.read(f"{folder}/mask.png")))
check(img.size == mask.size and mask.mode == "L", f"mask matches image size {mask.size}")
check(mask.getpixel((250, 100)) == 255 and mask.getpixel((5, 5)) == 0, "mask has the manual wall, background is 0")
kept = walls[0]["points"]
mx, my = (kept[0][0] + kept[1][0]) / 2, (kept[0][1] + kept[1][1]) / 2
check(mask.getpixel((round(mx), round(my))) == 255, "mask has a detected wall")
frac = sum(1 for v in mask.getdata() if v) / (mask.size[0] * mask.size[1])
check(0.001 < frac < 0.2, f"wall pixels {frac:.3%} of sheet")

s, other = call("POST", "/auth/register", {"email": f"t{id(z)}@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("GET", f"/projects/{proj.id}/training/export.zip", token=other["token"])
check(s == 404, "other company cannot export")
s, _ = call("GET", f"/projects/{proj.id}/training/stats", token=other["token"])
check(s == 404, "other company cannot read stats")

print("ALL TRAINING TESTS PASSED")
