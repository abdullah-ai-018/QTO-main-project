"""Compare revisions: upload a revised demo plan, compare it with the old sheet. Runs in the backend container."""
import json
import time
import urllib.request
import uuid

import fitz

from app.core.db import SessionLocal
from app.models import Project, User
from app.seed import main as seed, sample_plan_pdf

API = "http://localhost:8000"
FT = 72 / 8  # page points per foot on the demo sheet (1/8" = 1'-0")
O = 250  # demo building origin, page points
PX = 150 / 72  # sheet pixels per page point


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def call(method, path, body=None, token=None, form=None, raw=False):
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
            return r.status, c if raw else json.loads(c) if c else None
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
old = sheets[0]

# Revision: a new partition across the east end of the corridor, two faces 6" apart at x = 115 ft.
doc = fitz.open(stream=sample_plan_pdf(), filetype="pdf")
for dx in (0, 0.5):
    doc[0].draw_line((O + (115 + dx) * FT, O + 30 * FT), (O + (115 + dx) * FT, O + 40 * FT), width=1.2)
s, f = call("POST", f"/projects/{proj.id}/files", token=tok, form=("file", "revised.pdf", doc.tobytes()))
check(s == 201, "revised plan uploaded")
for _ in range(120):
    _, files = call("GET", f"/projects/{proj.id}/files", token=tok)
    st = next(x for x in files if x["id"] == f["id"])
    if st["status"] in ("ready", "failed"):
        break
    time.sleep(1)
check(st["status"] == "ready", "revision processed")
_, sheets = call("GET", f"/projects/{proj.id}/sheets", token=tok)
new = next(x for x in sheets if x["file_id"] == f["id"] and x["number"] == old["number"])

# Takeoff on the old sheet: one wall through the changed corridor end, one far away.
wall = next(c for c in call("GET", f"/projects/{proj.id}/classifications", token=tok)[1] if c["kind"] == "linear")
near = [[(O + 110 * FT) * PX, (O + 35 * FT) * PX], [(O + 120 * FT) * PX, (O + 35 * FT) * PX]]
far = [[(O + 5 * FT) * PX, (O + 60 * FT) * PX], [(O + 15 * FT) * PX, (O + 60 * FT) * PX]]
_, a = call("POST", f"/sheets/{old['id']}/items", {"classification_id": wall["id"], "points": near}, tok)
_, b = call("POST", f"/sheets/{old['id']}/items", {"classification_id": wall["id"], "points": far}, tok)

s, res = call("GET", f"/sheets/{old['id']}/compare/{new['id']}", token=tok)
check(s == 200 and res["regions"], f"changes found ({s}, {len(res['regions']) if s == 200 else res})")
x0, y0, x1, y1 = res["regions"][0]["box"]
cx = (O + 115.25 * FT) * PX
check(x0 <= cx <= x1 and res["regions"][0]["added_px"] > 0, f"biggest change is the added partition {res['regions'][0]}")
ids = {i["id"] for i in res["affected"]}
check(a["id"] in ids and b["id"] not in ids, "takeoff in the changed area flagged, far takeoff not")
s, png = call("GET", f"/sheets/{old['id']}/compare/{new['id']}/image", token=tok, raw=True)
check(s == 200 and png[:4] == b"\x89PNG", "overlay image served")

s, _ = call("GET", f"/sheets/{old['id']}/compare/{old['id']}", token=tok)
check(s == 400, "a sheet compared with itself refused")
check(res["changed_pct"] < 5, f"a real revision changes little of the linework ({res['changed_pct']}%)")
# Sheets of one set share a border and title block, so they line up; most linework then differs,
# which the compare page shows as a "different drawings" warning.
s, other = call("GET", f"/sheets/{old['id']}/compare/{sheets[2]['id']}", token=tok)
check(s == 200 and other["changed_pct"] > 50, f"floor plan vs legend sheet: mostly different ({other['changed_pct']}%)")
s, r2 = call("POST", "/auth/register", {"email": f"r{uuid.uuid4().hex[:8]}@example.com", "password": "testpass123", "company": "Other"})
s, _ = call("GET", f"/sheets/{old['id']}/compare/{new['id']}", token=r2["token"])
check(s == 404, "other company cannot compare")
print("ALL REVISION TESTS PASSED")
