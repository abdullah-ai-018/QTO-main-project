"""End-to-end API test. Runs inside the backend container."""
import csv
import io
import json
import time
import urllib.request
import uuid

import fitz
from openpyxl import load_workbook

API = "http://localhost:8000"

# ---- make a fake 36x24 floor plan at 1/8" = 1'-0" ----
doc = fitz.open()
page = doc.new_page(width=36 * 72, height=24 * 72)
pt_per_ft = 72 / 8  # 1/8 inch per foot
x0, y0 = 300, 300
page.draw_rect(fitz.Rect(x0, y0, x0 + 40 * pt_per_ft, y0 + 30 * pt_per_ft), width=3)
page.insert_text((x0, y0 - 20), "FLOOR PLAN   SCALE: 1/8\" = 1'-0\"", fontsize=14)
page.insert_text((36 * 72 - 400, 24 * 72 - 120), "FLOOR PLAN LEVEL 1", fontsize=18)
page.insert_text((36 * 72 - 400, 24 * 72 - 60), "A-101", fontsize=36)
page2 = doc.new_page(width=36 * 72, height=24 * 72)
page2.insert_text((100, 100), "GENERAL NOTES (no scale here)", fontsize=14)
pdf = doc.tobytes()


def call(method, path, body=None, token=None, raw=False, files=None):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if files:
        boundary = uuid.uuid4().hex
        name, content = files
        data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/pdf\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            content = r.read()
            return r.status, (content if raw else (json.loads(content) if content else None))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


email = f"test{uuid.uuid4().hex[:6]}@example.com"
s, r = call("POST", "/auth/register", {"email": email, "password": "testpass123", "name": "T", "company": "Test Co"})
check(s == 201, f"register {s}")
tok = r["token"]
s, _ = call("GET", "/projects", token=None)
check(s == 401, "unauthenticated request blocked")

s, p = call("POST", "/projects", {"name": "Test Office"}, tok)
check(s == 201, "create project")
pid = p["id"]
s, classes = call("GET", f"/projects/{pid}/classifications", token=tok)
check(len(classes) == 6, "default conditions seeded")
wall = next(c for c in classes if c["name"].startswith("Wall A"))
ceil_ = next(c for c in classes if c["name"] == "GWB Ceiling")
door = next(c for c in classes if c["kind"] == "count")

s, bad = call("POST", f"/projects/{pid}/files", token=tok, files=("x.pdf", b"not a pdf"))
check(s == 400, "non-PDF rejected")
s, f = call("POST", f"/projects/{pid}/files", token=tok, files=("plans.pdf", pdf))
check(s == 201, "upload PDF")

for _ in range(60):
    s, files = call("GET", f"/projects/{pid}/files", token=tok)
    if files[0]["status"] in ("ready", "failed"):
        break
    time.sleep(1)
check(files[0]["status"] == "ready", f"processing finished: {files[0]['status']} {files[0]['error']}")

s, sheets = call("GET", f"/projects/{pid}/sheets", token=tok)
check(len(sheets) == 2, "2 sheets created")
sh = sheets[0]
print("   sheet:", sh["number"], "|", sh["title"], "|", sh["scale_text"], "| ppf", sh["pixels_per_foot"], "| dpi", sh["dpi"])
check(sh["number"] == "A-101", "sheet number detected")
check(sh["title"] == "FLOOR PLAN LEVEL 1", "sheet title detected")
check(abs(sh["pixels_per_foot"] - sh["dpi"] / 8) < 0.01, "scale 1/8\" detected")
check(sheets[1]["pixels_per_foot"] is None, "sheet without scale left unscaled")

# The image opens once the PDF's processing (page classification, walls) is finished: wait for that gate, not a guess.
for _ in range(120):
    s, img = call("GET", f"/sheets/{sh['id']}/image", token=tok, raw=True)
    if s != 409:
        break
    time.sleep(2)
check(s == 200 and img[:4] == b"\x89PNG", "sheet image served")

ppf = sh["pixels_per_foot"]
s, it = call("POST", f"/sheets/{sh['id']}/items", {"classification_id": wall["id"], "points": [[100, 100], [100 + 40 * ppf, 100]]}, tok)
check(s == 201 and abs(it["quantity"] - 40) < 0.01, f"40 ft wall measured ({it['quantity']:.2f})")
s, ar = call("POST", f"/sheets/{sh['id']}/items", {"classification_id": ceil_["id"], "points": [[0, 0], [40 * ppf, 0], [40 * ppf, 30 * ppf], [0, 30 * ppf]]}, tok)
check(abs(ar["quantity"] - 1200) < 0.1, f"1200 SF ceiling measured ({ar['quantity']:.1f})")
for x in (10, 20, 30):
    call("POST", f"/sheets/{sh['id']}/items", {"classification_id": door["id"], "points": [[x, x]]}, tok)
s, e = call("POST", f"/sheets/{sh['id']}/items", {"classification_id": ceil_["id"], "points": [[0, 0], [1, 1]]}, tok)
check(s == 400, "area with 2 points rejected")

s, summ = call("GET", f"/projects/{pid}/summary", token=tok)
rows = {r["classification_id"]: r for r in summ["rows"]}
w = rows[wall["id"]]
print("   wall:", {k: w[k] for k in ("quantity", "board_sqft", "board_sheets", "studs", "track_lf", "screws")})
check(w["board_sqft"] == 800 and w["board_sheets"] == 19 and w["studs"] == 31 and w["track_lf"] == 80, "wall materials")
c = rows[ceil_["id"]]
check(c["board_sqft"] == 1200 and c["board_sheets"] == 28, "ceiling materials")
check(rows[door["id"]]["quantity"] == 3, "door count")

# Re-scale to 1/4": wall should halve
s, _ = call("PATCH", f"/sheets/{sh['id']}", {"pixels_per_foot": ppf * 2, "scale_source": "preset", "scale_text": '1/4" = 1\'-0"'}, tok)
s, its = call("GET", f"/sheets/{sh['id']}/items", token=tok)
wq = next(i for i in its if i["classification_id"] == wall["id"])["quantity"]
check(abs(wq - 20) < 0.01, "changing scale recalculates quantities")

s, x = call("GET", f"/projects/{pid}/export.xlsx", token=tok, raw=True)
wb = load_workbook(io.BytesIO(x))
check(s == 200 and {"Cover", "Summary", "Items", "Project", "QA check"} <= set(wb.sheetnames), "excel export (QA template)")
print("   excel summary rows:", wb["Summary"].max_row - 1)

s, x = call("GET", f"/projects/{pid}/export.csv", token=tok, raw=True)
lines = list(csv.reader(io.StringIO(x.decode("utf-8-sig"))))
head, body = lines[0], [r for r in lines[1:] if r[0] == wall["name"]]
check(s == 200 and head[:4] == ["Condition", "Kind", "Quantity", "Unit"] and len(lines) == 4, f"csv export {len(lines)} lines")
check(body and float(body[0][head.index("Board SF")]) == 400, "csv carries the wall's board SF (after re-scale)")
s, x = call("GET", f"/projects/{pid}/export.pdf", token=tok, raw=True)
pdf = fitz.open(stream=x, filetype="pdf")
check(s == 200 and len(pdf) == 2 and wall["name"][:40] in pdf[0].get_text(), "marked-up PDF: the measured sheet with its legend, then the wall schedule")

# An oversized upload is refused from its Content-Length, before the body is read (Task 4).
import http.client  # noqa: E402
conn = http.client.HTTPConnection("localhost", 8000, timeout=10)
conn.putrequest("POST", f"/projects/{pid}/files")
conn.putheader("Authorization", f"Bearer {tok}")
conn.putheader("Content-Type", "multipart/form-data; boundary=b")
conn.putheader("Content-Length", str(400 * 1024 * 1024))
conn.endheaders()
conn.send(b"x" * 1024)
resp = conn.getresponse()
check(resp.status == 413 and b"larger than" in resp.read(), "400 MB upload refused before reading it")

# Another company cannot see this project
s, r2 = call("POST", "/auth/register", {"email": "o" + email, "password": "testpass123", "company": "Other"})
s, _ = call("GET", f"/projects/{pid}", token=r2["token"])
check(s == 404, "other company blocked from project")
s, _ = call("GET", f"/sheets/{sh['id']}/image", token=r2["token"])
check(s == 404, "other company blocked from sheet image")
s, _ = call("GET", f"/projects/{pid}/export.pdf", token=r2["token"])
check(s == 404, "other company blocked from marked-up PDF")

s, _ = call("DELETE", f"/projects/{pid}", token=tok)
check(s == 204, "delete project")
print("ALL TESTS PASSED")
