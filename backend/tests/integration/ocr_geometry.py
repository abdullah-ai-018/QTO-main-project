"""OCR on scanned sheets, deskew, Shapely areas, room rectify. Runs in the backend container."""
import json
import time
import urllib.request
import uuid

import cv2
import fitz
import numpy as np

from app.core.db import SessionLocal
from app.models import Project, User
from app.seed import DEMO_EXPECTED_LF, main as seed, sample_plan_pdf
from app.services.detection.raster_walls import detect_raster, estimate_skew, refine_skew
from app.services.detection.rooms import rectify

API = "http://localhost:8000"
PPF = 18.75
BUILDING_LF = DEMO_EXPECTED_LF - 20 * 2 ** 0.5


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None, form=None):
    headers, data = {}, None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form:
        b = uuid.uuid4().hex
        name, fname, content = form
        data = (f"--{b}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{fname}\"\r\n"
                f"Content-Type: application/pdf\r\n\r\n").encode() + content + f"\r\n--{b}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={b}"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read()
            return r.status, json.loads(c) if c else None
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def scan_of_demo(tilt_deg: float) -> np.ndarray:
    doc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
    pix = doc[0].get_pixmap(dpi=150, colorspace=fitz.csGRAY)
    g = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
    h, w = g.shape
    g = cv2.warpAffine(g, cv2.getRotationMatrix2D((w / 2, h / 2), -tilt_deg, 1.0), (w, h), borderValue=255)
    rng = np.random.default_rng(1)
    g = cv2.GaussianBlur(g, (5, 5), 1.2)
    g = np.clip(g.astype(np.int16) + rng.normal(0, 14, g.shape), 0, 255).astype(np.uint8)
    return g


# ---------------- deskew
for tilt in (1.5, -2.0):
    g = scan_of_demo(tilt)
    est = refine_skew(g, estimate_skew(g))
    check(abs(est - tilt) < 0.08, f"skew of a {tilt:+.1f} deg scan measured as {est:+.2f}")
g = scan_of_demo(1.5)
h, w = g.shape
# building box in the tilted frame: rotate the untilted box corners and take their bounds
M = cv2.getRotationMatrix2D((w / 2, h / 2), -1.5, 1.0)
c = np.array([[400, 400], [2900, 400], [2900, 2000], [400, 2000]], float) @ M[:, :2].T + M[:, 2]
box = [c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max()]
r = detect_raster(g, PPF, box)
check(abs(r["stats"]["total_lf"] - BUILDING_LF) < BUILDING_LF * 0.06,
      f"tilted scan walls: {r['stats']['total_lf']} LF vs {BUILDING_LF:.0f} (skew {r['stats']['skew_deg']})")
xs = [p for wd in r["walls"] for p in wd["points"]]
check(all(box[0] - 5 <= x <= box[2] + 5 and box[1] - 5 <= y <= box[3] + 5 for x, y in xs), "points mapped back into the original frame")

# ---------------- rectify
sq = rectify([[0, 0], [100, 1.5], [101, 60], [-1, 59]])
check(sq[0][1] == sq[1][1] and sq[1][0] == sq[2][0], f"near-rectangle squared up {sq}")
diag = rectify([[0, 0], [100, 100], [100, 200], [0, 200]])
check(abs(diag[1][0] - 100) < 1e-6 and abs(diag[1][1] - 100) < 1e-6, "diagonal edges keep their direction")

# ---------------- API: scanned upload with OCR
seed()
_, tok = call("POST", "/auth/login", {"email": "demo@example.com", "password": "demo12345"})
tok = tok["token"]
db = SessionLocal()
user = db.query(User).filter(User.email == "demo@example.com").first()
proj = db.query(Project).filter(Project.org_id == user.org_id).order_by(Project.created_at.desc()).first()
db.close()
call("POST", f"/projects/{proj.id}/classifications", {"name": "A1 partition", "kind": "linear", "tag": "A1"}, tok)
call("POST", f"/projects/{proj.id}/classifications", {"name": "B1 furring", "kind": "linear", "tag": "B1", "sides": 1}, tok)

sdoc = fitz.open()
src = fitz.open(stream=sample_plan_pdf(), filetype="pdf")[0]
page = sdoc.new_page(width=src.rect.width, height=src.rect.height)
ok, png = cv2.imencode(".png", g)
page.insert_image(page.rect, stream=png.tobytes())
s, f = call("POST", f"/projects/{proj.id}/files", token=tok, form=("file", "scan.pdf", sdoc.tobytes()))
check(s == 201, "scanned PDF uploaded")
t0 = time.time()
for _ in range(240):
    _, files = call("GET", f"/projects/{proj.id}/files", token=tok)
    st = next(x for x in files if x["id"] == f["id"])
    if st["status"] in ("ready", "failed"):
        break
    time.sleep(1)
check(st["status"] == "ready", f"processed with OCR in {time.time() - t0:.0f}s ({st.get('error')})")
_, sheets = call("GET", f"/projects/{proj.id}/sheets", token=tok)
scan = next(x for x in sheets if x["file_id"] == f["id"])
check(scan["number"] == "A-101", f"sheet number read by OCR: {scan['number']!r}")
check("FLOOR PLAN" in scan["title"].upper(), f"title read by OCR: {scan['title']!r}")
print("     scale from OCR:", scan["scale_text"], scan["pixels_per_foot"])
if not scan["pixels_per_foot"]:
    call("PATCH", f"/sheets/{scan['id']}", {"pixels_per_foot": scan["dpi"] * 0.125, "scale_text": '1/8"', "scale_source": "preset"}, tok)
k = scan["dpi"] / 150
s, run = call("POST", f"/sheets/{scan['id']}/detect-walls", {"rect": [v * k for v in box]}, tok)
check(s == 201 and run["result"]["stats"]["source"] == "raster", "scan detected from the image")
check(run["result"]["stats"].get("ocr_words", 0) > 10, f"OCR words available ({run['result']['stats'].get('ocr_words')})")
check(run["result"]["stats"].get("tagged", 0) >= 2, f"wall tags matched on the scan ({run['result']['stats'].get('tagged')})")
b1 = [w for w in run["result"]["walls"] if w.get("tag") == "B1"]
check(b1 and abs(b1[0]["points"][0][1] - b1[0]["points"][1][1]) < 80, "B1 goes to the long top wall, not a wall end")
check("Wall tags read by OCR" in run["result"].get("notes", ""), "note says tags came from OCR")

s, rr = call("POST", f"/sheets/{scan['id']}/detect-rooms", {"rect": [v * k for v in box]}, tok)
names = [x["name"] for x in rr["result"]["rooms"]]
check(len(names) == 13, f"13 rooms on the scan ({len(names)})")
check(sum("OFFICE" in n for n in names) >= 8 and any("CORRIDOR" in n for n in names), f"room names from OCR {names}")
check(not any("A1" in n.split() for n in names), "wall tags kept out of room names")

# ---------------- areas with Shapely
_, classes = call("GET", f"/projects/{proj.id}/classifications", token=tok)
area_c = next(c for c in classes if c["kind"] == "area")
s, bad = call("POST", f"/sheets/{scan['id']}/items", {"classification_id": area_c["id"], "points": [[0, 0], [400, 400], [400, 0], [0, 400]]}, tok)
check(s == 400 and "crosses itself" in bad, "self-crossing outline refused")
s, it = call("POST", f"/sheets/{scan['id']}/items", {"classification_id": area_c["id"], "points": [[0, 0], [750, 0], [750, 750], [0, 750]]}, tok)
full = it["quantity"]
h1 = [[75, 75], [375, 75], [375, 375], [75, 375]]
h2 = [[225, 225], [525, 225], [525, 525], [225, 525]]
s, cut = call("PATCH", f"/items/{it['id']}", {"holes": [h1, h2]}, tok)
expect = full - (300 * 300 * 2 - 150 * 150) / PPF ** 2
check(abs(cut["quantity"] - expect) < 0.05, f"overlapping cutouts counted once: {cut['quantity']:.2f} vs {expect:.2f} sf")
print("ALL OCR + GEOMETRY TESTS PASSED")
