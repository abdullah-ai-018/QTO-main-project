"""Rooms, doors, cutouts, soft delete / restore. Runs in the backend container."""
import json
import urllib.request

import cv2
import fitz
import numpy as np

from app.core.db import SessionLocal
from app.models import Project, Sheet, User
from app.seed import main as seed, sample_plan_pdf
from app.services.detection.doors import detect_doors
from app.services.detection.raster_walls import detect_raster
from app.services.detection.rooms import detect_rooms

API = "http://localhost:8000"
DPI, PPF = 150, 150 * 0.125
OFFICE_SF = 19.5 * (30 - 7 / 12)  # 20' grid minus 6" partitions; 30' minus half of 8" ext + half of 6" corridor wall
CORRIDOR_SF = (120 - 8 / 12) * (10 - 0.5)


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


# ---------------- unit: doors
doc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
d = detect_doors(doc[0], DPI, PPF)
check(d["stats"]["doors"] == 12 and all(x["width_in"] == 36 and x["leaf_line"] for x in d["doors"]),
      f"demo: 12 single 3'-0\" doors with leaf lines ({d['stats']})")

pdoc = fitz.open()
p = pdoc.new_page(width=600, height=400)
ft = 9  # 1/8" scale: 9 pt per ft
k = 0.5523
h1, h2 = (200, 200), (200 + 6 * ft, 200)  # pair of 3'-0" leaves, hinges 6' apart, meeting in the middle
for h, s in ((h1, 1), (h2, -1)):
    r = 3 * ft
    tip = (h[0], h[1] + r)
    mid = (h[0] + s * r, h[1])
    p.draw_line(h, tip, width=0.5)
    p.draw_bezier(tip, (h[0] + s * k * r, h[1] + r), (h[0] + s * r, h[1] + k * r), mid, width=0.3)
p.draw_circle((450, 100), 3 * ft, width=0.3)  # a full circle (column, fixture): not a door
p.draw_bezier((400, 300), (420, 300), (440, 300), (460, 300), width=0.3)  # a straight "curve": not a door
dd = detect_doors(p, DPI, PPF)
check(dd["stats"]["doors"] == 1 and dd["doors"][0]["kind"] == "double" and dd["doors"][0]["width_in"] == 72,
      f"double door found as one 6'-0\" pair, circle and straight curve ignored ({dd['stats']}, {dd['doors']})")

# ---------------- unit: rooms from scanned walls
from app.services.detection.wall_detect import detect, page_words  # noqa: E402

vec = detect(doc[0], DPI, PPF)
pix = doc[0].get_pixmap(dpi=DPI)
rv = detect_rooms(vec["walls"], (pix.width, pix.height), PPF, None, page_words(doc[0], DPI / 72))
check(rv["stats"]["rooms"] == 13, f"vector: 13 rooms ({rv['stats']})")
offices = [r for r in rv["rooms"] if "OFFICE" in r["name"] or "CONF" in r["name"] or "STORAGE" in r["name"]]
check(len(offices) == 12 and all(abs(r["area_sqft"] - OFFICE_SF) < OFFICE_SF * 0.02 for r in offices),
      f"12 offices ~{OFFICE_SF:.0f} sf each (got {sorted(round(r['area_sqft']) for r in offices)})")
cor = next(r for r in rv["rooms"] if "CORRIDOR" in r["name"])
check(abs(cor["area_sqft"] - CORRIDOR_SF) < CORRIDOR_SF * 0.02, f"corridor {cor['area_sqft']} vs {CORRIDOR_SF:.0f} sf (doors closed off)")

g = np.frombuffer(doc[0].get_pixmap(dpi=DPI, colorspace=fitz.csGRAY).samples, np.uint8).reshape(pix.height, pix.width).copy()
g = cv2.GaussianBlur(g, (5, 5), 1.2)
box = [400, 400, 2900, 2000]
rw = detect_raster(g, PPF, box)
rr = detect_rooms(rw["walls"], (pix.width, pix.height), PPF, box)
check(rr["stats"]["rooms"] == 13, f"scanned: 13 rooms from image walls ({rr['stats']})")
check(abs(rr["stats"]["total_sqft"] - rv["stats"]["total_sqft"]) < rv["stats"]["total_sqft"] * 0.03,
      f"scanned total {rr['stats']['total_sqft']} vs vector {rv['stats']['total_sqft']} sf")

# ---------------- API
seed()
_, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
plan = db.query(Sheet).filter(Sheet.project_id == proj.id).order_by(Sheet.sort_order).first()
db.close()
_, classes = call("GET", f"/projects/{proj.id}/classifications", token=tok)
ceiling = next(c for c in classes if c["kind"] == "area")

s, run = call("POST", f"/sheets/{plan.id}/detect-rooms", {}, tok)
check(s == 201 and run["status"] == "done" and len(run["result"]["rooms"]) == 13, f"detect-rooms API: 13 rooms ({s})")
check(all("A1" not in r["name"] for r in run["result"]["rooms"]), "wall tags kept out of room names")
rooms = [{"index": i, "points": r["points"], "classification_id": ceiling["id"]} for i, r in enumerate(run["result"]["rooms"])]
s, items = call("POST", f"/ai/runs/{run['id']}/apply-rooms", {"rooms": rooms}, tok)
check(s == 201 and len(items) == 13 and all(i["kind"] == "area" for i in items), "13 ceiling areas added")
check(items[0]["evidence"]["room_name"] and items[0]["evidence"]["geometry"]["area_sqft"], "room proof has name and area")
s, _ = call("POST", f"/ai/runs/{run['id']}/apply-rooms", {"rooms": [{**rooms[0], "classification_id": next(c for c in classes if c['kind'] == 'linear')['id']}]}, tok)
check(s == 400, "rooms need an area condition")

s, drun = call("POST", f"/sheets/{plan.id}/detect-doors", {}, tok)
check(s == 201 and len(drun["result"]["doors"]) == 12, "detect-doors API: 12 doors")
s, door_c = call("POST", f"/projects/{proj.id}/classifications", {"name": "Door 3'-0\"", "kind": "count", "opening_width_ft": 3, "opening_height_ft": 7}, tok)
s, drun = call("POST", f"/sheets/{plan.id}/detect-doors", {}, tok)
check(all(x["classification_id"] == door_c["id"] for x in drun["result"]["doors"]), "matching door condition suggested by width")
s, ditems = call("POST", f"/ai/runs/{drun['id']}/apply-doors", {"doors": [{"index": i, "classification_id": door_c["id"]} for i in range(12)]}, tok)
check(s == 201 and len(ditems) == 12 and ditems[0]["quantity"] == 1, "12 door counts added")
s, summ = call("GET", f"/projects/{proj.id}/summary", token=tok)
row = next(r for r in summ["rows"] if r["classification_id"] == door_c["id"])
check(row["quantity"] == 12, "summary counts 12 doors")

# Detected walls stop at every door: linking the doors to that wall type must not deduct them again.
wall_c = next(c for c in classes if c["kind"] == "linear")
s, wrun = call("POST", f"/sheets/{plan.id}/detect-walls", {}, tok)
ws = [{"points": w["points"], "classification_id": wall_c["id"], "index": i} for i, w in enumerate(wrun["result"]["walls"])]
s, _ = call("POST", f"/ai/runs/{wrun['id']}/apply-walls", {"walls": ws}, tok)
s, _ = call("PATCH", f"/classifications/{door_c['id']}", {"deduct_from_id": wall_c["id"]}, tok)
s, summ = call("GET", f"/projects/{proj.id}/summary", token=tok)
wrow = next(r for r in summ["rows"] if r["classification_id"] == wall_c["id"])
check(wrow["openings_in_wall_gaps"] == 12 and wrow["openings_deducted_sqft"] == 0,
      f"doors in detected wall gaps not deducted twice ({wrow['openings_in_wall_gaps']} in gaps)")
check(abs(wrow["headers_added_sqft"] - 12 * 3 * (wall_c["height_ft"] - 7) * wall_c["sides"] * wall_c["layers"]) < 0.01,
      f"board above the 12 doors added ({wrow['headers_added_sqft']} sf)")

# ---------------- cutouts
room = items[0]
xs = [p[0] for p in room["points"]]
ys = [p[1] for p in room["points"]]
cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
hole = [[cx - 2 * PPF, cy - 2 * PPF], [cx + 2 * PPF, cy - 2 * PPF], [cx + 2 * PPF, cy + 2 * PPF], [cx - 2 * PPF, cy + 2 * PPF]]  # 4'x4'
s, cut = call("PATCH", f"/items/{room['id']}", {"holes": [hole]}, tok)
check(s == 200 and abs((room["quantity"] - cut["quantity"]) - 16) < 0.2, f"4'x4' cutout takes 16 sf off ({room['quantity']:.1f} -> {cut['quantity']:.1f})")
check(cut["evidence"]["history"][-1]["action"].startswith("cutouts: 0 -> 1"), "cutout recorded in history")
s, _ = call("PATCH", f"/items/{room['id']}", {"holes": [[[0, 0], [10, 0], [10, 10]]]}, tok)
check(s == 400, "cutout outside the area refused")
s, _ = call("PATCH", f"/items/{ditems[0]['id']}", {"holes": [hole]}, tok)
check(s == 400, "cutouts only on areas")
s, moved = call("PATCH", f"/items/{room['id']}", {"points": room["points"]}, tok)
check(abs(moved["quantity"] - cut["quantity"]) < 0.01, "reshaping keeps the cutouts")
s, back = call("PATCH", f"/items/{room['id']}", {"holes": []}, tok)
check(abs(back["quantity"] - room["quantity"]) < 0.01 and not back["holes"], "removing cutouts restores the area")

# ---------------- soft delete / restore (undo)
s, _ = call("DELETE", f"/items/{room['id']}", token=tok)
s, lst = call("GET", f"/sheets/{plan.id}/items", token=tok)
check(room["id"] not in {i["id"] for i in lst}, "deleted item hidden from the sheet")
s, summ2 = call("GET", f"/projects/{proj.id}/summary", token=tok)
ceil_row = lambda sm: next(r for r in sm["rows"] if r["classification_id"] == ceiling["id"])  # noqa: E731
check(abs(ceil_row(summ)["quantity"] - ceil_row(summ2)["quantity"] - room["quantity"]) < 0.1, "deleted item left out of the summary")
s, _ = call("PATCH", f"/items/{room['id']}", {"points": room["points"]}, tok)
check(s == 400, "editing a deleted item refused")
s, rest = call("POST", f"/items/{room['id']}/restore", token=tok)
check(s == 200 and rest["id"] == room["id"] and rest["evidence"]["history"][-1]["action"] == "restored", "restore brings back the same item with history")
s, lst = call("GET", f"/sheets/{plan.id}/items", token=tok)
check(room["id"] in {i["id"] for i in lst}, "restored item is back on the sheet")
s, other = call("POST", "/auth/register", {"email": f"rd{id(lst)}@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("POST", f"/items/{room['id']}/restore", token=other["token"])
check(s == 404, "other company cannot restore")
s, _ = call("POST", f"/sheets/{plan.id}/detect-rooms", {}, other["token"])
check(s == 404, "other company cannot detect rooms")
print("ALL ROOMS/DOORS/UNDO TESTS PASSED")
