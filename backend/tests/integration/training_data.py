"""Phase 4 step 1 tests: review labels saved, export zip. Runs inside the backend container."""
import io
import json
import urllib.request
import zipfile

from PIL import Image

from app.core.db import SessionLocal
from app.models import Project, Sheet, User, WallLabel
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

s, run = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
walls = run["result"]["walls"]
n = len(walls)
keep = [{"points": w["points"], "classification_id": wall["id"], "index": i} for i, w in enumerate(walls) if i >= 3]
skip = [0, 1, 2]
s, items = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": keep, "skipped": skip}, tok)
check(s == 201 and len(items) == n - 3, f"{len(items)} items created, 3 skipped")

db = SessionLocal()
labels = db.query(WallLabel).filter(WallLabel.run_id == run["id"]).all()
check(len(labels) == n, f"{len(labels)} labels saved for {n} walls")
check(sum(lb.label == "not_wall" for lb in labels) == 3, "3 not_wall labels")
check(all(lb.item_id for lb in labels if lb.label == "wall"), "kept walls link to their takeoff item")
check(all(lb.thickness_in > 0 for lb in labels), "thickness stored")
db.close()

s, _ = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": [], "skipped": [0, 0]}, tok)
check(s == 400, "duplicate index refused")
s, _ = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": [], "skipped": [n + 5]}, tok)
check(s == 400, "out of range index refused")
s, _ = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": [], "skipped": []}, tok)
check(s == 400, "empty apply refused")

# All skipped is allowed (a sheet full of false positives is still useful data).
s, run2 = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
s, items2 = call("POST", f"/ai/runs/{run2['id']}/apply-walls", {"skipped": list(range(len(run2['result']['walls'])))}, tok)
check(s == 201 and items2 == [], "apply with everything skipped saves labels, adds no items")
s, _ = call("POST", f"/ai/runs/{run2['id']}/apply-walls", {"skipped": [0]}, tok)
db = SessionLocal()
check(db.query(WallLabel).filter(WallLabel.run_id == run2["id"]).count() == 1, "re-apply replaces earlier labels")
db.close()

# A wall drawn by hand (missed by the detector).
s, manual = call("POST", f"/sheets/{plan.id}/items",
                 {"classification_id": wall["id"], "kind": "linear", "points": [[100, 100], [400, 100], [400, 300]]}, tok)
check(s == 201, "manual wall drawn")
s, sh = call("PATCH", f"/sheets/{plan.id}", {"walls_complete": True}, tok)
check(s == 200 and sh["walls_complete"] is True, "sheet marked complete")

s, st = call("GET", f"/projects/{proj.id}/training/stats", token=tok)
check(st == {"sheets_labeled": 1, "sheets_complete": 1, "walls": n - 3, "not_walls": 3 + 1, "manual_walls": 1}, f"stats {st}")

s, data = call("GET", f"/projects/{proj.id}/training/export.zip", token=tok, raw=True)
check(s == 200, "export works")
z = zipfile.ZipFile(io.BytesIO(data))
names = z.namelist()
folder = next(nm.split("/")[0] for nm in names if nm.endswith("labels.json"))
check({"README.txt", "manifest.json", f"{folder}/image.png", f"{folder}/mask.png", f"{folder}/labels.json"} <= set(names), f"zip files {names}")
meta = json.loads(z.read(f"{folder}/labels.json"))
check(len(meta["walls"]) == n - 3 + 1 and len(meta["not_walls"]) == 4, "labels.json counts")
check(sum(w["source"] == "manual" for w in meta["walls"]) == 1, "manual wall marked manual")
img = Image.open(io.BytesIO(z.read(f"{folder}/image.png")))
mask = Image.open(io.BytesIO(z.read(f"{folder}/mask.png")))
check(img.size == mask.size and mask.mode == "L", f"mask matches image size {mask.size}")
check(mask.getpixel((250, 100)) == 255 and mask.getpixel((5, 5)) == 0, "mask has the manual wall, background is 0")
kept = walls[3]["points"]
mx, my = (kept[0][0] + kept[1][0]) / 2, (kept[0][1] + kept[1][1]) / 2
check(mask.getpixel((round(mx), round(my))) == 255, "mask has a detected wall")
frac = sum(1 for v in mask.getdata() if v) / (mask.size[0] * mask.size[1])
check(0.001 < frac < 0.2, f"wall pixels {frac:.3%} of sheet")

s, other = call("POST", "/auth/register", {"email": f"t{id(z)}@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("GET", f"/projects/{proj.id}/training/export.zip", token=other["token"])
check(s == 404, "other company cannot export")
s, _ = call("GET", f"/projects/{proj.id}/training/stats", token=other["token"])
check(s == 404, "other company cannot read stats")
# "Add back": a wall the cleanup removed (the demo stair) becomes a normal item and a "wall" label.
s, run3 = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
n3 = len(run3["result"]["walls"])
rej = run3["result"]["rejected"]
check(any(r["reason"] == "ladder" for r in rej), f"demo stair treads come back as rejected ({len(rej)})")
ri = next(i for i, r in enumerate(rej) if r["reason"] == "ladder")
s, back = call("POST", f"/ai/runs/{run3['id']}/apply-walls",
               {"walls": [{"points": rej[ri]["points"], "classification_id": wall["id"], "rejected_index": ri}]}, tok)
check(s == 201 and len(back) == 1 and back[0]["evidence"]["restored"]["removed_by"] == "ladder",
      "removed wall added back, proof says what removed it")
db = SessionLocal()
lb = db.query(WallLabel).filter(WallLabel.run_id == run3["id"]).one()
check(lb.label == "wall" and lb.wall_index == n3 + ri and lb.item_id == back[0]["id"], "added-back wall labelled 'wall'")
db.close()
s, _ = call("POST", f"/ai/runs/{run3['id']}/apply-walls",
            {"walls": [{"points": rej[0]["points"], "classification_id": wall["id"], "rejected_index": len(rej)}]}, tok)
check(s == 400, "out of range removed-wall index refused")
s, _ = call("POST", f"/ai/runs/{run3['id']}/apply-walls",
            {"walls": [{"points": rej[0]["points"], "classification_id": wall["id"], "index": 0, "rejected_index": 0}]}, tok)
check(s == 400, "wall index and removed-wall index together refused")

print("ALL TRAINING TESTS PASSED")
