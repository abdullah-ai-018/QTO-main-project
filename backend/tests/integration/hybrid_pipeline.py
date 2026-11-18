"""Hybrid pipeline tests: scanned-sheet walls, AI wall check (mock), agreement rules, proof. Runs in the backend container."""
import io
import json
import time
import urllib.request
import uuid

import cv2
import fitz
import numpy as np

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import AiRun, Project, Sheet, User
from app.seed import DEMO_EXPECTED_LF, main as seed, sample_plan_pdf
from app.services.ai import wall_ai
from app.services.ai.ai_tasks import run_ai_job
from app.services.detection.raster_walls import detect_raster

API = "http://localhost:8000"
DPI, PPF = 150, 150 * 0.125
BUILDING_LF = DEMO_EXPECTED_LF - 20 * 2 ** 0.5  # scans: no diagonal walls


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None, form=None):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form:
        boundary = uuid.uuid4().hex
        name, fname, content = form
        data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{fname}\"\r\n"
                f"Content-Type: application/pdf\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read()
            return r.status, json.loads(c) if c else None
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def scanify(g, seed=0):
    rng = np.random.default_rng(seed)
    g = cv2.GaussianBlur(g, (5, 5), 1.2)
    g = np.clip(g.astype(np.int16) + rng.normal(0, 18, g.shape), 0, 255).astype(np.uint8)
    g = (g * 0.85 + 30).astype(np.uint8)
    ok, buf = cv2.imencode(".jpg", g, [cv2.IMWRITE_JPEG_QUALITY, 60])
    return cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)


# ---------------- raster unit tests
doc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
pix = doc[0].get_pixmap(dpi=DPI, colorspace=fitz.csGRAY)
gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()
k = DPI / 72
# building box: plan origin is offset on the sheet; use the detected vector walls' extent
from app.services.detection.wall_detect import detect  # noqa: E402

vec = detect(doc[0], DPI, PPF)
xs = [p[0] for w in vec["walls"] for p in w["points"] if abs(w["points"][0][0] - w["points"][1][0]) < 1 or abs(w["points"][0][1] - w["points"][1][1]) < 1]
ys = [p[1] for w in vec["walls"] for p in w["points"] if abs(w["points"][0][0] - w["points"][1][0]) < 1 or abs(w["points"][0][1] - w["points"][1][1]) < 1]
box = [min(xs) - 40, min(ys) - 40, max(xs) + 40, max(ys) + 40]

for name, g in [("clean render", gray), ("noisy scan", scanify(gray)), ("noisy scan 2", scanify(gray, 7))]:
    r = detect_raster(g, PPF, box)
    lf = r["stats"]["total_lf"]
    check(abs(lf - BUILDING_LF) < BUILDING_LF * 0.06, f"raster {name}: {lf} LF vs {BUILDING_LF:.1f} expected (within 6%)")
    check(all(w["source"] == "raster" for w in r["walls"]), f"raster {name}: walls marked source=raster")
    json.dumps(r)  # must be plain JSON (no numpy types)
check(detect_raster(np.full((800, 800), 255, np.uint8), PPF)["walls"] == [], "blank image: no walls")

# ---------------- agreement rules
W = {"classification_id": None}
WT = {"classification_id": "A"}
v = lambda p, w=True, d=True, t=None, c="high": {"provider": p, "model": p, "is_wall": w, "is_drywall": d,  # noqa: E731
                                                 "type_tag": t, "type_id": t, "confidence": c, "reason": ""}
check(wall_ai._decide(W, [v("c", t="A"), v("g", t="A")])[0] == "wall", "both agree, sure -> wall")
check(wall_ai._decide(W, [v("c"), v("g", w=False)])[0] == "review", "disagree on wall -> review")
check(wall_ai._decide(W, [v("c", w=False, d=False), v("g", w=False, d=False)])[0] == "not_wall", "both say not a wall -> not_wall")
check(wall_ai._decide(W, [v("c", d=False), v("g", d=False)])[0] == "not_drywall", "both say not drywall -> not_drywall")
check(wall_ai._decide(W, [v("c", t="A"), v("g", t="B")])[0] == "review", "different types -> review")
check(wall_ai._decide(WT, [v("c", t="B"), v("g", t="B")])[0] == "review", "AI type vs printed tag -> review")
check(wall_ai._decide(WT, [v("c", t="A"), v("g")])[2] == "A", "printed tag kept as the type")
check(wall_ai._decide(W, [v("c", c="medium")])[0] == "review", "single model, not high -> review")
check(wall_ai._decide(W, [v("c")])[0] == "wall", "single model, high -> wall")
check(wall_ai._decide(W, [])[0] == "review", "no answer -> review")

# overlay tiles
walls_big = [{"points": [[x, y], [x + 200, y]], "thickness_in": 6, "length_ft": 10} for x in range(0, 8000, 400) for y in range(0, 5000, 500)]
tiles = wall_ai.plan_tiles(walls_big, list(range(len(walls_big))), None, (8400, 5400))
check(sorted(i for _, ids in tiles for i in ids) == list(range(len(walls_big))), f"every wall in exactly one tile ({len(tiles)} tiles)")
check(all(len(ids) <= wall_ai.PER_TILE for _, ids in tiles), "tiles hold at most PER_TILE walls")

# ---------------- API: scanned PDF end to end
seed()
_, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
plan = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).first()
db.close()

sdoc = fitz.open()
page = sdoc.new_page(width=doc[0].rect.width, height=doc[0].rect.height)
ok, png = cv2.imencode(".png", scanify(gray))
page.insert_image(page.rect, stream=png.tobytes())
s, f = call("POST", f"/projects/{proj.id}/files", token=tok, form=("file", "scan.pdf", sdoc.tobytes()))
check(s in (200, 201), f"scanned PDF uploaded ({s})")
for _ in range(60):
    _, files = call("GET", f"/projects/{proj.id}/files", token=tok)
    if next(x for x in files if x["id"] == f["id"])["status"] in ("ready", "failed"):
        break
    time.sleep(1)
_, sheets = call("GET", f"/projects/{proj.id}/sheets", token=tok)
scan = next(x for x in sheets if x["file_id"] == f["id"])
call("PATCH", f"/sheets/{scan['id']}", {"pixels_per_foot": scan["dpi"] * 0.125, "scale_text": '1/8"', "scale_source": "preset"}, tok)
kk = scan["dpi"] / DPI
s, run = call("POST", f"/sheets/{scan['id']}/detect-walls", {"rect": [v * kk for v in box]}, tok)
check(s == 201 and run["status"] == "done", f"detect on scanned sheet works ({s})")
check(run["result"]["stats"]["source"] == "raster" and run["model"] == "raster", "auto mode switched to raster")
lf = run["result"]["stats"]["total_lf"]
check(abs(lf - BUILDING_LF) < BUILDING_LF * 0.06, f"scanned sheet via API: {lf} LF")
check("Scanned sheet" in run["result"].get("notes", ""), "user told it was read from the image")
call("POST", f"/projects/{proj.id}/classifications", {"name": "A1 partition", "kind": "linear", "tag": "A1"}, tok)
s, vrun = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
check(vrun["result"]["stats"]["source"] == "vector", "vector sheet still uses vectors")
check(any(w.get("tag_at") for w in vrun["result"]["walls"]), "tag position saved for proof")

# ---------------- AI check
s, st = call("GET", "/ai/status", token=tok)
check("wall_check" in st, f"status lists wall check providers {st['wall_check']}")
if not st["wall_check"]:
    s, _ = call("POST", f"/ai/runs/{vrun['id']}/wall-check", token=tok)
    check(s == 503, "no AI key -> wall check refused with 503")
# Run a mock check in this process (no API keys needed).
settings.ai_mock = True
db = SessionLocal()
cr = AiRun(project_id=proj.id, sheet_id=plan.id, kind="wall_check", parent_id=vrun["id"], rect=None, created_by=user.id)
db.add(cr)
db.commit()
cid = cr.id
db.close()
run_ai_job(cid)
s, chk = call("GET", f"/ai/runs/{cid}", token=tok)
check(chk["status"] == "done", f"mock wall check done ({chk.get('error')})")
res = chk["result"]
n = len(vrun["result"]["walls"])
check(len(res["walls"]) == n and res["providers"] == ["claude", "gemini"], f"{n} decisions from both providers")
check(res["counts"].get("review", 0) > 0 and res["counts"].get("wall", 0) > 0, f"verdict counts {res['counts']}")
dec = {d["index"]: d for d in res["walls"]}
check(all(len(d["votes"]) == 2 and all(v["reason"] for v in d["votes"]) for d in res["walls"]), "every wall has 2 votes with reasons")

# overlay image renders
db = SessionLocal()
from PIL import Image  # noqa: E402

img = Image.open(db.get(Sheet, plan.id).image_path)
db.close()
t = wall_ai.plan_tiles(vrun["result"]["walls"], list(range(n)), None, img.size)
tile = wall_ai.draw_tile(img, vrun["result"]["walls"], t[0][0], t[0][1], PPF)
check(tile.size[0] > 100 and len(wall_ai._png(tile)) > 1000, f"numbered overlay image renders ({len(t)} tile)")

# apply with proof
s, classes = call("GET", f"/projects/{proj.id}/classifications", token=tok)
lin = next(c for c in classes if c["kind"] == "linear")
keep = [i for i in range(n) if dec[i]["verdict"] != "not_wall"]
body = {"walls": [{"points": vrun["result"]["walls"][i]["points"], "classification_id": dec[i]["classification_id"] or lin["id"], "index": i} for i in keep],
        "skipped": [i for i in range(n) if i not in keep], "check_run_id": cid}
s, items = call("POST", f"/ai/runs/{vrun['id']}/apply-walls", body, tok)
check(s == 201 and len(items) == len(keep), f"{len(items)} walls added with AI check")
ev = items[0]["evidence"]
check(ev["source"] == "vector" and ev["approved_by"] == "demo@example.com", "proof: source and approver")
check(ev["ai"]["check_run_id"] == cid and len(ev["ai"]["votes"]) == 2, "proof: AI votes saved")
check(ev["geometry"]["thickness_in"] > 0 and ev["wall_type"]["name"], "proof: geometry and wall type")
tagged = [it for it in items if it["evidence"].get("tag")]
check(tagged and tagged[0]["evidence"]["tag"]["at"], "proof: tag text and position")
s, _ = call("POST", f"/ai/runs/{vrun['id']}/apply-walls", {**body, "check_run_id": str(uuid.uuid4())}, tok)
check(s == 400, "foreign check run refused")

# edit history
it = items[0]
s, ed = call("PATCH", f"/items/{it['id']}", {"points": [it["points"][0], [it["points"][1][0] + 50, it["points"][1][1]]]}, tok)
check(s == 200 and ed["evidence"]["history"][-1]["action"].startswith("reshaped"), "edit recorded in proof history")
s, man = call("POST", f"/sheets/{plan.id}/items", {"classification_id": lin["id"], "points": [[10, 10], [300, 10]]}, tok)
check(man["evidence"]["source"] == "manual", "hand-drawn wall has manual proof")
print("ALL HYBRID TESTS PASSED")
