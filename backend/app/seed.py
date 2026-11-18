"""Create a local demo account and a project with a sample floor plan.

Run:  docker compose exec backend python -m app.seed
Login: demo@example.com / demo12345   (local development only)
"""

import math
import os

import fitz

from app.core.auth import hash_password
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.migrate import migrate
from app.models import DEFAULT_PROJECT_SETTINGS, Classification, Organization, PlanFile, Project, User, uid
from app.routers.projects import DEFAULT_CLASSIFICATIONS
from app.services.documents.pdf_processing import process_file

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "demo12345"


EXT_IN, INT_IN = 8, 6  # wall thickness in inches
# Wall centerlines in feet: (x1, y1, x2, y2, thickness_in)
DEMO_WALLS = (
    [(0, 0, 120, 0, EXT_IN), (120, 0, 120, 70, EXT_IN), (0, 70, 120, 70, EXT_IN), (0, 0, 0, 70, EXT_IN),
     (0, 30, 120, 30, INT_IN), (0, 40, 120, 40, INT_IN)]
    + [(x, 0, x, 30, INT_IN) for x in (20, 40, 60, 80, 100)]
    + [(x, 40, x, 70, INT_IN) for x in (20, 40, 60, 80, 100)]
)
DEMO_DOORS = [(x, y) for x in (10, 30, 50, 70, 90, 110) for y in (30, 40)]  # 3'-0" doors, center points
DEMO_DIAGONAL = ((130, 0), (150, 20), INT_IN)  # a 45 degree wall outside the building
# Centerline length the detector should find: walls minus door openings, plus the diagonal.
DEMO_EXPECTED_LF = 2 * (120 + 70) + 2 * 120 + 10 * 30 - len(DEMO_DOORS) * 3 + 20 * math.sqrt(2)


def _outline_segments(walls, doors) -> list[tuple[float, float, float, float]]:
    """CAD-style wall outlines: union of wall rectangles (1 inch grid), door gaps cut out,
    boundary traced into straight segments. Coordinates in inches."""
    cells = set()
    for x1, y1, x2, y2, t in walls:
        h = t // 2
        X1, Y1, X2, Y2 = (int(v * 12) for v in (x1, y1, x2, y2))
        if Y1 == Y2:
            xs, ys = range(min(X1, X2) - h, max(X1, X2) + h), range(Y1 - h, Y1 + h)
        else:
            xs, ys = range(X1 - h, X1 + h), range(min(Y1, Y2) - h, max(Y1, Y2) + h)
        cells.update((x, y) for x in xs for y in ys)
    for dx, dy in doors:
        X, Y = int(dx * 12), int(dy * 12)
        cells.difference_update({(x, y) for x in range(X - 18, X + 18) for y in range(Y - 6, Y + 6)})
    h_edges, v_edges = {}, {}
    for x, y in cells:
        if (x, y - 1) not in cells:
            h_edges.setdefault(y, []).append(x)
        if (x, y + 1) not in cells:
            h_edges.setdefault(y + 1, []).append(x)
        if (x - 1, y) not in cells:
            v_edges.setdefault(x, []).append(y)
        if (x + 1, y) not in cells:
            v_edges.setdefault(x + 1, []).append(y)
    segs = []
    for edges, horiz in ((h_edges, True), (v_edges, False)):
        for k, vals in edges.items():
            vals = sorted(set(vals))
            start = prev = vals[0]
            for v in vals[1:] + [None]:
                if v is not None and v == prev + 1:
                    prev = v
                    continue
                segs.append((start, k, prev + 1, k) if horiz else (k, start, k, prev + 1))
                if v is not None:
                    start = prev = v
    return segs


def sample_plan_pdf() -> bytes:
    """A 36x24 sheet at 1/8" = 1'-0" with an office layout drawn like a CAD export."""
    doc = fitz.open()
    page = doc.new_page(width=36 * 72, height=24 * 72)
    ft = 72 / 8
    ox, oy = 250, 250
    P = lambda x, y: (ox + x * ft, oy + y * ft)  # noqa: E731 - feet -> page points

    for x1, y1, x2, y2 in _outline_segments(DEMO_WALLS, DEMO_DOORS):
        page.draw_line(P(x1 / 12, y1 / 12), P(x2 / 12, y2 / 12), width=1.2)
    k = 0.5523 * 3  # quarter circle as one bezier, radius 3'
    for dx, dy in DEMO_DOORS:  # door leaf + quarter-circle swing arc (single lines, must not become walls)
        s = 1 if dy == 30 else -1
        page.draw_line(P(dx - 1.5, dy), P(dx - 1.5, dy + 3 * s), width=0.5)
        page.draw_bezier(P(dx - 1.5, dy + 3 * s), P(dx - 1.5 + k, dy + 3 * s), P(dx + 1.5, dy + k * s),
                         P(dx + 1.5, dy), width=0.3)
    (ax, ay), (bx, by), t = DEMO_DIAGONAL
    n = t / 12 / 2 / math.sqrt(2)
    for s in (-1, 1):
        page.draw_line(P(ax - s * n, ay + s * n), P(bx - s * n, by + s * n), width=1.2)
    # Things that look like walls but are not
    for k in range(12):  # stair treads, 11" apart
        y = 45 + k * 11 / 12
        page.draw_line(P(104, y), P(108, y), width=0.5)
    page.draw_rect(fitz.Rect(*P(4, 4), *P(9, 6.5)), width=0.5)  # desk 5' x 2'-6"
    page.draw_line(P(0, -5), P(120, -5), width=0.3)  # dimension line
    for x in (0, 120):
        page.draw_line(P(x, -6), P(x, -1), width=0.3)
    page.insert_text(P(58, -5.5), "120'-0\"", fontsize=9)
    # Wall tags
    for tag, x, y in (("A1", 21.5, 12), ("A1", 61.5, 55), ("B1", 60, -2)):
        page.draw_rect(fitz.Rect(*P(x - 0.8, y - 1.2), *P(x + 2.2, y + 0.6)), width=0.4)
        page.insert_text(P(x - 0.4, y), tag, fontsize=9)

    names = ["OFFICE 101", "OFFICE 102", "OFFICE 103", "CONF 104", "OFFICE 105", "STORAGE 106"]
    for i, n in enumerate(names):
        page.insert_text((ox + (i * 20 + 4) * ft, oy + 15 * ft), n, fontsize=12)
        page.insert_text((ox + (i * 20 + 4) * ft, oy + 55 * ft), n.replace("10", "11"), fontsize=12)
    page.insert_text((ox + 50 * ft, oy + 36 * ft), "CORRIDOR", fontsize=12)
    page.insert_text((ox, oy - 30), "FLOOR PLAN  SCALE: 1/8\" = 1'-0\"", fontsize=16)
    w, h = page.rect.width, page.rect.height
    page.draw_rect(fitz.Rect(w - 450, h - 200, w - 40, h - 40), width=2)
    page.insert_text((w - 430, h - 150), "FIRST FLOOR PLAN", fontsize=18)
    page.insert_text((w - 430, h - 70), "A-101", fontsize=40)

    rcp = doc.new_page(width=36 * 72, height=24 * 72)
    rcp.draw_rect(fitz.Rect(ox, oy, ox + 120 * ft, oy + 70 * ft), width=3)
    rcp.insert_text((ox, oy - 30), "REFLECTED CEILING PLAN  SCALE: 1/8\" = 1'-0\"", fontsize=16)
    rcp.insert_text((w - 430, h - 150), "REFLECTED CEILING PLAN", fontsize=18)
    rcp.insert_text((w - 430, h - 70), "A-201", fontsize=40)

    # Partition types legend + door schedule (for the Phase 2 AI tools)
    leg = doc.new_page(width=36 * 72, height=24 * 72)
    leg.insert_text((150, 150), "PARTITION TYPES", fontsize=22)
    types = [
        ("A1", '3-5/8" 20GA MTL STUDS @ 16" O.C., (1) LAYER 5/8" TYPE X GWB EACH SIDE. FULL HEIGHT TO DECK.'),
        ("A2", '3-5/8" 20GA MTL STUDS @ 16" O.C., (2) LAYERS 5/8" TYPE X GWB EACH SIDE. 1 HR RATED.'),
        ("B1", '1-5/8" MTL STUD FURRING @ 24" O.C., (1) LAYER 5/8" GWB ONE SIDE.'),
        ("C1", '6" 18GA MTL STUDS @ 16" O.C., (2) LAYERS 5/8" TYPE X ONE SIDE, (1) LAYER OTHER SIDE, SOUND INSULATION.'),
    ]
    y = 220
    for tag, desc in types:
        leg.draw_rect(fitz.Rect(150, y - 40, 230, y + 10), width=1.5)
        leg.insert_text((170, y - 8), tag, fontsize=20)
        leg.insert_text((260, y - 8), desc, fontsize=11)
        y += 90
    leg.insert_text((150, 700), "DOOR SCHEDULE", fontsize=22)
    cols = [150, 260, 380, 500, 640, 780]
    head = ["MARK", "WIDTH", "HEIGHT", "TYPE", "FRAME", "RATING"]
    doors = [("101", "3'-0\"", "7'-0\"", "A", "HM", "-"), ("102", "3'-0\"", "7'-0\"", "A", "HM", "-"),
             ("103", "3'-0\"", "7'-0\"", "A", "HM", "-"), ("104", "6'-0\"", "7'-0\"", "B", "HM", "-"),
             ("105", "3'-0\"", "7'-0\"", "A", "HM", "20 MIN"), ("106", "3'-6\"", "7'-0\"", "C", "HM", "-")]
    for r, row in enumerate([head, *doors]):
        for x, val in zip(cols, row):
            leg.insert_text((x, 750 + r * 28), val, fontsize=12)
    leg.insert_text((w - 430, h - 150), "PARTITION TYPES & SCHEDULES", fontsize=16)
    leg.insert_text((w - 430, h - 70), "A-601", fontsize=40)
    return doc.tobytes()


def main():
    migrate()
    db = SessionLocal()
    user = db.query(User).filter(User.email == DEMO_EMAIL).first()
    if not user:
        org = Organization(name="Demo Drywall Co")
        db.add(org)
        db.flush()
        user = User(org_id=org.id, email=DEMO_EMAIL, name="Demo", password_hash=hash_password(DEMO_PASSWORD))
        db.add(user)
        db.commit()

    project = Project(org_id=user.org_id, name="Demo Office Building", client="Sample GC",
                      address="123 Main St", settings=dict(DEFAULT_PROJECT_SETTINGS))
    db.add(project)
    db.flush()
    for i, c in enumerate(DEFAULT_CLASSIFICATIONS):
        db.add(Classification(project_id=project.id, sort_order=i, **c))

    fid = uid()
    folder = os.path.join(settings.storage_dir, "projects", project.id, "files")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{fid}.pdf")
    data = sample_plan_pdf()
    with open(path, "wb") as f:
        f.write(data)
    db.add(PlanFile(id=fid, project_id=project.id, filename="demo_office_plans.pdf", path=path, size_bytes=len(data)))
    db.commit()
    db.close()
    process_file(fid)
    print(f"Seeded project '{project.name}'. Log in as {DEMO_EMAIL}")


if __name__ == "__main__":
    main()
