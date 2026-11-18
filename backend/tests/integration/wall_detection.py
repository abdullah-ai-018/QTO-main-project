"""Phase 3 tests. Runs inside the backend container."""
import json
import urllib.request

import fitz

from app.core.db import SessionLocal
from app.models import Project, Sheet, User
from app.seed import DEMO_EXPECTED_LF, main as seed, sample_plan_pdf
from app.services.detection.wall_detect import detect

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


DPI, PPF = 150, 150 * 0.125

# ---- unit: demo plan ----
doc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
res = detect(doc[0], DPI, PPF, tag_map={"a1": "A1", "b1": "B1"})
st = res["stats"]
check(abs(st["total_lf"] - DEMO_EXPECTED_LF) < DEMO_EXPECTED_LF * 0.01, f"demo plan LF {st['total_lf']} vs {DEMO_EXPECTED_LF:.1f}")
check(st["walls"] == 29, f"29 wall runs (got {st['walls']})")
check(st["ladder_removed"] > 0, "stair treads removed")
tags = sorted(w["tag"] for w in res["walls"] if w["tag"])
check(tags == ["A1", "A1", "B1"], f"tags attached {tags}")
check(all(abs(w["thickness_in"] - 6) < 0.6 or abs(w["thickness_in"] - 8) < 0.6 for w in res["walls"]), "thicknesses 6 or 8 in")

# ---- rotated page ----
rdoc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
rdoc[0].set_rotation(90)
rres = detect(rdoc[0], DPI, PPF)
check(abs(rres["stats"]["total_lf"] - DEMO_EXPECTED_LF) < DEMO_EXPECTED_LF * 0.01, f"rotated page LF {rres['stats']['total_lf']}")
pw, ph = rdoc[0].rect.width * DPI / 72, rdoc[0].rect.height * DPI / 72
inside = all(0 <= x <= pw + 1 and 0 <= y <= ph + 1 for w in rres["walls"] for x, y in w["points"])
check(inside, "rotated coordinates land on the visible (rendered) sheet")

# ---- filled walls ----
fdoc = fitz.open()
p = fdoc.new_page(width=1000, height=800)
k = 9  # pt per ft at 1/8"
p.draw_rect(fitz.Rect(100, 100, 100 + 40 * k, 100 + 0.5 * k), color=None, fill=(0, 0, 0))  # 40' x 6"
p.draw_rect(fitz.Rect(100, 100, 100 + 0.5 * k, 100 + 25 * k), color=None, fill=(0, 0, 0))  # 25' x 6"
p.draw_rect(fitz.Rect(500, 500, 500 + 5 * k, 500 + 3 * k), color=None, fill=(0.5, 0.5, 0.5))  # a 5'x3' block, not a wall
fres = detect(p, DPI, PPF)
lens = sorted(round(w["length_ft"]) for w in fres["walls"])
check(lens == [25, 40], f"filled-rectangle walls found, block ignored {lens}")

# ---- region clip ----
k2 = DPI / 72 * 9
rect = [(250 - 10) * DPI / 72, (250 - 10) * DPI / 72, (250 + 45 * 9) * DPI / 72, (250 + 32 * 9) * DPI / 72]
cres = detect(doc[0], DPI, PPF, rect_px=rect)
check(0 < cres["stats"]["total_lf"] < 200, f"region limits detection ({cres['stats']['total_lf']} LF)")

# ---- scanned page (image only) ----
sdoc = fitz.open()
sp = sdoc.new_page(width=600, height=400)
pix = doc[0].get_pixmap(dpi=20)
sp.insert_image(sp.rect, pixmap=pix)
sres = detect(sp, DPI, PPF)
check(sres["stats"]["lines"] == 0 and not sres["walls"], "scanned page: no vectors, no walls")

# ---- API ----
seed()
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
sheets = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).all()
db.close()
plan, rcp = sheets[0], sheets[1]

s, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
s, classes = call("GET", f"/projects/{proj.id}/classifications", token=tok)
wall_a = next(c for c in classes if c["name"].startswith("Wall A"))
s, a1 = call("POST", f"/projects/{proj.id}/classifications", {"name": "A1 partition", "kind": "linear", "tag": "A1"}, tok)
s, b1 = call("POST", f"/projects/{proj.id}/classifications", {"name": "B1 furring", "kind": "linear", "tag": "B1", "sides": 1}, tok)

s, run = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
check(s == 201 and run["status"] == "done" and run["kind"] == "wall_detect", "detect endpoint works")
walls = run["result"]["walls"]
check(abs(run["result"]["stats"]["total_lf"] - DEMO_EXPECTED_LF) < 9, "API detection LF matches")
tagged = {w["classification_id"] for w in walls if w["classification_id"]}
check(tagged == {a1["id"], b1["id"]}, "tags map to the project's A1/B1 wall types")

_, legend = call("GET", f"/sheets/{sheets[2].id}", token=tok)
check(legend["pixels_per_foot"] is None, "legend sheet has no scale")
s, noscale = call("POST", f"/sheets/{sheets[2].id}/detect-walls", {}, tok)
check(s == 400 and "scale" in noscale, "no-scale sheet refused with a clear message")

apply = [{"points": w["points"], "classification_id": w["classification_id"] or wall_a["id"]} for w in walls]
s, items = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": apply}, tok)
check(s == 201 and len(items) == len(walls), f"{len(items)} takeoff items created")
s, summ = call("GET", f"/projects/{proj.id}/summary", token=tok)
lf = sum(r["quantity"] for r in summ["rows"] if r["kind"] == "linear")
check(abs(lf - DEMO_EXPECTED_LF) < 9, f"summary linear total {lf:.1f} LF")

s, bad = call("POST", f"/ai/runs/{run['id']}/apply-walls",
              {"walls": [{"points": walls[0]["points"], "classification_id": next(c for c in classes if c['kind'] == 'area')['id']}]}, tok)
check(s == 400, "applying with a ceiling condition is refused")

s, r2 = call("POST", "/auth/register", {"email": "x" + str(id(s)) + "@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("POST", f"/sheets/{plan.id}/detect-walls", {}, r2["token"])
check(s == 404, "other company cannot run detection")
s, _ = call("POST", f"/ai/runs/{run['id']}/apply-walls", {"walls": apply[:1]}, r2["token"])
check(s == 404, "other company cannot apply detection")
# Results saved for later review (e.g. a run over many sheets): listed per sheet, can be discarded once.
s, later = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
s, listed = call("GET", f"/projects/{proj.id}/ai/runs?sheet_id={plan.id}&kind=wall_detect", token=tok)
check(s == 200 and listed[0]["id"] == later["id"] and all(r["sheet_id"] == plan.id for r in listed),
      "runs listed for one sheet, newest first")
s, _ = call("GET", f"/projects/{proj.id}/ai/runs?sheet_id={sheets[2].id}&kind=wall_detect", token=tok)
check(s == 200 and _ == [], "another sheet's runs are not listed")
s, d = call("POST", f"/ai/runs/{later['id']}/dismiss", token=tok)
check(s == 200 and d["status"] == "dismissed", "unreviewed results discarded")
s, _ = call("POST", f"/ai/runs/{later['id']}/dismiss", token=tok)
check(s == 400, "discarding twice refused")
s, _ = call("POST", f"/ai/runs/{later['id']}/apply-walls", {"walls": apply[:1]}, tok)
check(s == 400, "discarded results cannot be applied")
s, _ = call("POST", f"/ai/runs/{later['id']}/dismiss", token=r2["token"])
check(s == 404, "other company cannot discard")
s, hits = call("GET", f"/projects/{proj.id}/search?q=office%2010", token=tok)
check(s == 200 and {h["text"] for h in hits} >= {"OFFICE 101", "OFFICE 102"} and all(h["sheet_id"] == plan.id for h in hits),
      f"text search finds room names on the plan ({len(hits)})")
s, _ = call("GET", f"/projects/{proj.id}/search?q=a", token=tok)
check(s == 400, "one-letter search refused")
s, _ = call("GET", f"/projects/{proj.id}/search?q=office", token=r2["token"])
check(s == 404, "other company cannot search")
print("ALL PHASE 3 TESTS PASSED")
