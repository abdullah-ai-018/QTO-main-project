"""AI jobs: read title blocks, partition-type legends and door schedules.

Every job stores the raw model answer plus a "proposal" in AiRun.result.
Nothing is changed in the project until the user reviews and applies it.
"""

import fitz
from PIL import Image

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import AiRun, Classification, PlanFile, Sheet
from app.services.ai import llm
from app.services.ai.pricing import estimate_cost
from app.services.documents.pdf_processing import fix_text

Image.MAX_IMAGE_PIXELS = 200_000_000  # big plan sheets are fine

PALETTE = ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c", "#0891b2", "#ca8a04", "#db2777",
           "#4f46e5", "#059669", "#b91c1c", "#7c3aed"]

DISCIPLINES = ["architectural", "interiors", "structural", "mechanical", "electrical", "plumbing",
               "fire_protection", "civil", "landscape", "general", "other"]
SHEET_TYPES = ["cover", "floor_plan", "reflected_ceiling_plan", "partition_types", "door_schedule",
               "finish_schedule", "wall_sections", "details", "elevations", "site_plan", "notes", "other"]


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


CONFIDENCE = {"type": "string", "enum": ["high", "medium", "low"]}

SHEET_INFO_SCHEMA = _obj({
    "sheet_number": {"type": "string"},
    "sheet_title": {"type": "string"},
    "discipline": {"type": "string", "enum": DISCIPLINES},
    "sheet_type": {"type": "string", "enum": SHEET_TYPES},
    "primary_scale": _nullable(_obj({
        "label": {"type": "string"},
        "paper_inches_per_foot": {"type": "number"},
    })),
    "contains_partition_types": {"type": "boolean"},
    "contains_door_schedule": {"type": "boolean"},
    "confidence": CONFIDENCE,
    "notes": {"type": "string"},
})

WALL_TYPES_SCHEMA = _obj({
    "wall_types": {"type": "array", "items": _obj({
        "tag": {"type": "string"},
        "description": {"type": "string"},
        "stud_size": {"type": "string"},
        "stud_gauge": {"type": "string"},
        "stud_spacing_in": _nullable({"type": "number"}),
        "side1_layers": {"type": "integer"},
        "side2_layers": {"type": "integer"},
        "board_type": {"type": "string"},
        "fire_rating": {"type": "string"},
        "insulation": {"type": "boolean"},
        "height_note": {"type": "string"},
        "confidence": CONFIDENCE,
    })},
    "notes": {"type": "string"},
})

DOOR_SCHEDULE_SCHEMA = _obj({
    "doors": {"type": "array", "items": _obj({
        "mark": {"type": "string"},
        "width_in": _nullable({"type": "number"}),
        "height_in": _nullable({"type": "number"}),
        "quantity": {"type": "integer"},
        "door_type": {"type": "string"},
        "frame": {"type": "string"},
        "fire_rating": {"type": "string"},
    })},
    "notes": {"type": "string"},
})

SYSTEM = (
    "You read construction drawings for a drywall estimator. Report only what is printed on the "
    "drawing. If something is not shown, use an empty string, null, or 0 as the schema allows, and "
    "say so in notes. Never guess numbers that are not printed. Use 'low' confidence when text is "
    "hard to read."
)

SHEET_INFO_PROMPT = """These images are one sheet of a construction plan set: the whole sheet, then a close-up of the bottom-right area where the title block usually is.
Text found on the sheet by PDF extraction (may be empty or incomplete):
<sheet_text>
{text}
</sheet_text>

Return:
- sheet_number and sheet_title exactly as printed in the title block (e.g. "A-101", "FIRST FLOOR PLAN").
- discipline and sheet_type.
- primary_scale: the scale of the main drawing on the sheet (not detail scales). paper_inches_per_foot is how many inches on paper equal one real foot, e.g. 1/8" = 1'-0" is 0.125 and 1" = 20' is 0.05. Use null if the sheet says NTS or shows no scale.
- contains_partition_types / contains_door_schedule: true if the sheet has a wall/partition type legend or a door schedule."""

WALL_TYPES_PROMPT = """This image is a crop of a partition (wall) type legend from a construction drawing.
Text found in this region by PDF extraction (may be empty or incomplete):
<region_text>
{text}
</region_text>

List every wall type shown. For each:
- tag as printed (e.g. "A1", "3B", "P-4").
- description: one short line, e.g. '3-5/8" mtl studs @ 16" o.c., (1) layer 5/8" Type X GWB each side'.
- side1_layers / side2_layers: number of gypsum board layers on each face. 0 for a face with no board (e.g. furring or shaft wall liner side).
- board_type: e.g. '5/8" Type X GWB', '1/2" moisture resistant'.
- stud_spacing_in: e.g. 16 or 24, null if not shown.
- height_note: e.g. "to deck", "6 in above ceiling", or empty."""

DOOR_SCHEDULE_PROMPT = """This image is a crop of a door schedule from a construction drawing.
Text found in this region by PDF extraction (may be empty or incomplete):
<region_text>
{text}
</region_text>

List every door row. width_in and height_in are the door size in inches (3'-0" x 7'-0" is 36 x 84). quantity is 1 unless the row says otherwise. Skip header rows and legend rows."""


# ---------------------------------------------------------------- helpers

def _page(sheet: Sheet, db) -> tuple[fitz.Document, fitz.Page]:
    f = db.get(PlanFile, sheet.file_id)
    doc = fitz.open(f.path)
    return doc, doc[sheet.page_index]


def _region_text(page: fitz.Page, rect_pt: fitz.Rect | None, limit: int = 6000) -> str:
    """Words inside rect_pt (visible page coordinates), in reading order."""
    words = page.get_text("words")  # unrotated page coordinates
    out = []
    for w in words:
        r = fitz.Rect(w[:4])
        if page.rotation:
            r = r * page.rotation_matrix  # to visible coordinates
        if rect_pt is None or rect_pt.contains(fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)):
            out.append((round(r.y0 / 4), r.x0, fix_text(w[4])))
    out.sort()
    text, line = [], None
    for y, _, t in out:
        text.append(("\n" if line is not None and y != line else " ") + t)
        line = y
    return "".join(text).strip()[:limit]


def _clamp_rect(rect: list[float], w: int, h: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = rect
    x0, x1 = sorted((max(0, min(w, x0)), max(0, min(w, x1))))
    y0, y1 = sorted((max(0, min(h, y0)), max(0, min(h, y1))))
    return int(x0), int(y0), int(x1), int(y1)


def _feet(inches: float | None) -> float | None:
    return round(inches / 12, 4) if inches else None


def _fmt_ft_in(inches: float) -> str:
    return f"{int(inches // 12)}'-{round(inches % 12):d}\""


# ---------------------------------------------------------------- jobs

def _sheet_info(run: AiRun, sheet: Sheet, db) -> None:
    img = Image.open(sheet.image_path)
    w, h = img.size
    corner = img.crop((int(w * 0.55), int(h * 0.5), w, h))
    doc, page = _page(sheet, db)
    with doc:
        text = _region_text(page, None)
    content = [llm.png_block(img), llm.png_block(corner), {"type": "text", "text": SHEET_INFO_PROMPT.format(text=text or "(none)")}]
    data, usage = llm.extract_json(SYSTEM, content, SHEET_INFO_SCHEMA, model=settings.title_block_model)

    scale = data.get("primary_scale")
    ppf = None
    if scale and scale.get("paper_inches_per_foot") and 0 < scale["paper_inches_per_foot"] <= 12:
        ppf = round(sheet.dpi * scale["paper_inches_per_foot"], 4)
    data["proposal"] = {
        "number": (data.get("sheet_number") or "").strip()[:50],
        "title": (data.get("sheet_title") or "").strip()[:255],
        "scale_text": scale["label"][:80] if scale and ppf else None,
        "pixels_per_foot": ppf,
        "discipline": data.get("discipline"),
        "sheet_type": data.get("sheet_type"),
    }
    run.result, run.model = data, usage["model"]
    run.input_tokens, run.output_tokens = usage["input_tokens"], usage["output_tokens"]
    run.cost_usd = estimate_cost("anthropic", usage["model"], usage["input_tokens"], usage["output_tokens"])


def _region_job(run: AiRun, sheet: Sheet, db) -> tuple[list[dict], dict]:
    img = Image.open(sheet.image_path)
    x0, y0, x1, y1 = _clamp_rect(run.rect, *img.size)
    if x1 - x0 < 20 or y1 - y0 < 20:
        raise llm.AIError("The selected region is too small.")
    crop = img.crop((x0, y0, x1, y1))
    k = 72 / sheet.dpi  # image px -> PDF points
    doc, page = _page(sheet, db)
    with doc:
        text = _region_text(page, fitz.Rect(x0 * k, y0 * k, x1 * k, y1 * k))
    prompt = WALL_TYPES_PROMPT if run.kind == "wall_types" else DOOR_SCHEDULE_PROMPT
    schema = WALL_TYPES_SCHEMA if run.kind == "wall_types" else DOOR_SCHEDULE_SCHEMA
    # Allow a larger image for dense legends / schedules.
    content = [llm.png_block(crop, max_px=2000), {"type": "text", "text": prompt.format(text=text or "(none)")}]
    return llm.extract_json(SYSTEM, content, schema, model=settings.extract_model)


def wall_type_proposals(wall_types: list[dict], existing_tags: set[str], start_color: int = 0) -> list[dict]:
    out = []
    for i, wt in enumerate(wall_types):
        s1, s2 = max(0, int(wt.get("side1_layers") or 0)), max(0, int(wt.get("side2_layers") or 0))
        if s1 == s2 or 0 in (s1, s2):
            sides, layers = (2 if s1 and s2 else 1 if (s1 or s2) else 0), max(s1, s2)
        else:
            # Different layer counts per face: one "side" holding all layers gives the right board area.
            sides, layers = 1, s1 + s2
        tag = (wt.get("tag") or "").strip()[:30]
        notes = "; ".join(x for x in [
            f"Board: {wt['board_type']}" if wt.get("board_type") else "",
            f"Layers per face: {s1} / {s2}",
            f"Studs: {wt.get('stud_size', '')} {wt.get('stud_gauge', '')}".strip() if wt.get("stud_size") else "",
            f"Rating: {wt['fire_rating']}" if wt.get("fire_rating") else "",
            "Insulated" if wt.get("insulation") else "",
            f"Height: {wt['height_note']}" if wt.get("height_note") else "",
            f"AI confidence: {wt.get('confidence', 'medium')}",
        ] if x)
        name = f"{tag} - {wt.get('description', '').strip()}" if tag else wt.get("description", "Wall type")
        out.append({
            "name": name[:200] or "Wall type",
            "kind": "linear",
            "color": PALETTE[(start_color + i) % len(PALETTE)],
            "height_ft": 10.0,
            "sides": sides,
            "layers": max(layers, 0),
            "board_width_ft": 4.0,
            "board_length_ft": 12.0,
            "waste_pct": 10.0,
            "stud_spacing_in": float(wt.get("stud_spacing_in") or 16),
            "include_framing": bool(wt.get("stud_size")),
            "tag": tag,
            "notes": notes,
            "source": "ai",
            "exists": tag.lower() in existing_tags if tag else False,
        })
    return out


def door_proposals(doors: list[dict], start_color: int = 0) -> list[dict]:
    """Group schedule rows by size into one count condition per opening size."""
    groups: dict[tuple, dict] = {}
    for d in doors:
        w, h = d.get("width_in"), d.get("height_in")
        if not w or not h:
            continue
        g = groups.setdefault((w, h), {"marks": [], "qty": 0, "ratings": set()})
        g["marks"].append(d.get("mark", ""))
        g["qty"] += max(1, int(d.get("quantity") or 1))
        if d.get("fire_rating"):
            g["ratings"].add(d["fire_rating"])
    out = []
    for i, ((w, h), g) in enumerate(sorted(groups.items())):
        marks = [m for m in g["marks"] if m]
        out.append({
            "name": f"Door {_fmt_ft_in(w)} x {_fmt_ft_in(h)}",
            "kind": "count",
            "color": PALETTE[(start_color + i) % len(PALETTE)],
            "include_framing": False,
            "opening_width_ft": _feet(w),
            "opening_height_ft": _feet(h),
            "schedule_qty": g["qty"],
            "notes": "; ".join(x for x in [
                f"Marks: {', '.join(marks[:40])}{'...' if len(marks) > 40 else ''}" if marks else "",
                f"Ratings: {', '.join(sorted(g['ratings']))}" if g["ratings"] else "",
            ] if x),
            "source": "ai",
            "exists": False,
        })
    return out


def run_ai_job(run_id: str) -> None:
    db = SessionLocal()
    try:
        run = db.get(AiRun, run_id)
        # Only queued jobs: a message Celery delivers again (acks_late) for a job already failed, or marked
        # failed as stuck, must not run a paid AI call a second time. Retry sets the status back to queued.
        if not run or run.status != "queued":
            return
        run.status, run.error = "running", None
        db.commit()
        sheet = db.get(Sheet, run.sheet_id)
        try:
            if run.kind == "sheet_info":
                _sheet_info(run, sheet, db)
            elif run.kind == "wall_check":
                from app.services.ai.wall_ai import run_check

                run_check(run, db)
            else:
                data, usage = _region_job(run, sheet, db)
                existing = db.query(Classification).filter(Classification.project_id == run.project_id).all()
                tags = {c.tag.lower() for c in existing if c.tag}
                if run.kind == "wall_types":
                    data["proposals"] = wall_type_proposals(data.get("wall_types", []), tags, len(existing))
                else:
                    data["proposals"] = door_proposals(data.get("doors", []), len(existing))
                run.result, run.model = data, usage["model"]
                run.input_tokens, run.output_tokens = usage["input_tokens"], usage["output_tokens"]
                run.cost_usd = estimate_cost("anthropic", usage["model"], usage["input_tokens"],
                                             usage["output_tokens"])
            run.status = "done"
        except llm.AIError as e:
            run.status, run.error = "failed", str(e)
        except Exception as e:  # noqa: BLE001 - keep the run visible to the user
            run.status, run.error = "failed", f"Unexpected error: {e}"[:1000]
        db.commit()
    finally:
        db.close()
