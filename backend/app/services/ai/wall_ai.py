"""AI wall check: geometry finds WHERE walls are, vision models decide WHAT each one is.

Flow for one detection run:
1. Draw every detected wall on the sheet image as a numbered coloured line ("set of marks").
   Big areas are split into tiles so the numbers stay readable after the API downscales the image.
2. Ask Claude, and Gemini when a key is set, the same question for each number: is it a real wall,
   is it in drywall scope, which wall type (tag), how sure, and why.
3. Combine the answers with fixed rules (no judge model):
     all models agree and are sure   -> "wall" / "not_wall" / "not_drywall" (pre-selected in review)
     models disagree, or unsure, or the AI type contradicts a tag printed on the drawing -> "review"
4. Tagged walls whose type the legend marks as drywall are traced end to end by Gemini and checked by
   Claude (wall_trace.py); tagged walls of non-drywall types become "not_drywall".
5. Store every answer with its reason. That is the proof shown when someone clicks a wall later.

The models never measure anything. Lengths and thicknesses come from geometry; quantities from rules.
"""

import io
import json
import math
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw, ImageFont

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import AiRun, Classification, Sheet, User
from app.services.ai import llm
from app.services.ai.pricing import estimate_cost
from app.services.ai.ai_tasks import CONFIDENCE, _nullable, _obj

Image.MAX_IMAGE_PIXELS = 200_000_000

TILE_PX = 2400  # max tile side in sheet px; ~1.5x downscale at the API's image size
PER_TILE = 60  # walls per image, so labels don't pile up
SEND_PX = 1568  # Jev rejects images above 1568px on a side (1600 fails)
COLORS = [(220, 38, 38), (37, 99, 235), (22, 163, 74), (147, 51, 234), (234, 88, 12), (8, 145, 178),
          (202, 138, 4), (219, 39, 119)]

SCHEMA = _obj({
    "walls": {"type": "array", "items": _obj({
        "n": {"type": "integer"},
        "is_wall": {"type": "boolean"},
        "is_drywall": {"type": "boolean"},
        "type_tag": _nullable({"type": "string"}),
        "confidence": CONFIDENCE,
        "reason": {"type": "string"},
    })},
})

SYSTEM = (
    "You check wall candidates on construction floor plans for a drywall estimator. A geometry "
    "program already found the candidates and measured them; you only judge what each one is. "
    "Base every answer on what is visible in the image and the text given. Keep reasons short and "
    "concrete (what you see: 'two parallel lines between rooms', 'stair treads', 'title block border', "
    "'tag A1 next to it', 'hatched like masonry'). Use 'low' confidence when you cannot tell."
)

PROMPT = """The image{plural} show{s} part of sheet {sheet}. Coloured lines with a number label are wall candidates.

For EVERY number listed below, answer:
- is_wall: true only for a real wall or partition. False for stairs, casework, fixtures, furniture, equipment, door or window symbols, dimension or grid lines, text, hatching, column outlines, and title block or border lines.
- is_drywall: true if the wall is likely in drywall scope (metal or wood studs with gypsum board, furring, shaft wall). False for masonry, concrete, curtain wall, glass storefront, or anything clearly not gypsum board. If is_wall is false, set is_drywall false.
- type_tag: the wall type tag from the list below that applies (a tag printed next to the wall, or a type the legend clearly matches). null if you cannot tell. Never invent a tag that is not in the list.
- confidence, reason.

Wall types in this project:
{types}

Candidates (n: measured length, thickness, how it is drawn, tag printed near it):
{walls}"""


# ------------------------------------------------------------------ overlay images

def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _mid(w: dict) -> tuple[float, float]:
    (x1, y1), (x2, y2) = w["points"]
    return (x1 + x2) / 2, (y1 + y2) / 2


def plan_tiles(walls: list[dict], idxs: list[int], rect: list[float] | None, size: tuple[int, int]):
    """Group wall indices into tiles: [(crop box, [indices])]."""
    W, H = size
    if rect:
        bx0, by0, bx1, by1 = rect
    else:
        xs = [p[0] for i in idxs for p in walls[i]["points"]]
        ys = [p[1] for i in idxs for p in walls[i]["points"]]
        bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
    nx = max(1, math.ceil((bx1 - bx0) / TILE_PX))
    ny = max(1, math.ceil((by1 - by0) / TILE_PX))
    cells: dict[tuple[int, int], list[int]] = {}
    for i in idxs:
        mx, my = _mid(walls[i])
        cx = min(nx - 1, max(0, int((mx - bx0) / max(1, (bx1 - bx0)) * nx)))
        cy = min(ny - 1, max(0, int((my - by0) / max(1, (by1 - by0)) * ny)))
        cells.setdefault((cx, cy), []).append(i)
    tiles = []
    margin = 80
    for ids in cells.values():
        for k in range(0, len(ids), PER_TILE):
            chunk = ids[k:k + PER_TILE]
            xs = [p[0] for i in chunk for p in walls[i]["points"]]
            ys = [p[1] for i in chunk for p in walls[i]["points"]]
            box = (max(0, int(min(xs)) - margin), max(0, int(min(ys)) - margin),
                   min(W, int(max(xs)) + margin), min(H, int(max(ys)) + margin))
            # Give tiny crops some context around them.
            min_side = 600
            if box[2] - box[0] < min_side:
                c = (box[0] + box[2]) // 2
                box = (max(0, c - min_side // 2), box[1], min(W, c + min_side // 2), box[3])
            if box[3] - box[1] < min_side:
                c = (box[1] + box[3]) // 2
                box = (box[0], max(0, c - min_side // 2), box[2], min(H, c + min_side // 2))
            tiles.append((box, chunk))
    return tiles


def draw_tile(img: Image.Image, walls: list[dict], box: tuple[int, int, int, int], ids: list[int],
              ppf: float) -> Image.Image:
    crop = img.crop(box).convert("RGB")
    scale = min(1.0, SEND_PX / max(crop.size))  # labels are sized for the image the model sees
    over = Image.new("RGBA", crop.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    font = _font(max(12, int(19 / scale)))
    for k, i in enumerate(ids):
        w = walls[i]
        col = COLORS[k % len(COLORS)]
        (x1, y1), (x2, y2) = w["points"]
        pts = [(x1 - box[0], y1 - box[1]), (x2 - box[0], y2 - box[1])]
        width = max(int(3 / scale), int(w.get("thickness_in", 6) / 12 * ppf * 0.6))
        d.line(pts, fill=col + (150,), width=width)
        mx, my = (pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2
        label = str(i)
        tb = d.textbbox((0, 0), label, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad = max(2, int(3 / scale))
        d.rectangle([mx - tw / 2 - pad, my - th / 2 - pad, mx + tw / 2 + pad, my + th / 2 + pad],
                    fill=(255, 255, 255, 235), outline=col + (255,), width=max(1, int(2 / scale)))
        d.text((mx - tw / 2 - tb[0], my - th / 2 - tb[1]), label, fill=col + (255,), font=font)
    return Image.alpha_composite(crop.convert("RGBA"), over).convert("RGB")


def _png(img: Image.Image) -> bytes:
    img = img.copy()
    img.thumbnail((SEND_PX, SEND_PX), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ------------------------------------------------------------------ providers

def _prompt(sheet: Sheet, walls: list[dict], ids: list[int], types: list[Classification], n_images: int) -> str:
    type_lines = "\n".join(
        f"- {c.tag or '(no tag)'}: {c.name}" + (f" ({c.notes[:160]})" if c.notes else "") for c in types
    ) or "(none defined yet)"
    wall_lines = "\n".join(
        f"{i}: {walls[i]['length_ft']:.1f} ft, {walls[i]['thickness_in']:.1f} in thick, "
        f"{walls[i].get('drawn_as') or 'lines'}, tag near it: {walls[i].get('tag') or 'none'}" for i in ids
    )
    return PROMPT.format(plural="s" if n_images > 1 else "", s="" if n_images > 1 else "s",
                         sheet=f"{sheet.number} {sheet.title}".strip(), types=type_lines, walls=wall_lines)


def ask_claude(images: list[bytes], prompt: str, model: str | None = None) -> tuple[dict, dict]:
    import base64

    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                            "data": base64.standard_b64encode(b).decode()}} for b in images]
    content.append({"type": "text", "text": prompt})
    return llm.extract_json(SYSTEM, content, SCHEMA, max_tokens=16000, model=model)


def gemini_enabled() -> bool:
    return bool(settings.gemini_api_key)


ENABLED = {
    "claude": lambda: bool(llm.api_key()),
    "deepseek": lambda: bool(settings.deepseek_api_key),
    "gemini": lambda: bool(settings.gemini_api_key),
    "jev": lambda: bool(settings.typesafe_api_key),
}


def provider_enabled(name: str) -> bool:
    """True only when this provider has what it needs to answer (its key), so nothing is advertised
    that fails at call time."""
    return name in ENABLED and ENABLED[name]()


def ask(provider: str, png: bytes, prompt: str, ids: list[int], types: list[Classification],
        claude_model: str | None = None) -> tuple[dict, dict]:
    from app.services.ai import vision_providers as vp

    if provider == "claude":
        return ask_claude([png], prompt, claude_model)
    if provider == "deepseek":
        return vp.ask_deepseek(SYSTEM, prompt, SCHEMA, [png])
    if provider == "gemini":
        return vp.ask_gemini(SYSTEM, prompt, SCHEMA, [png])
    if provider == "jev":
        return vp.ask_jev(prompt, ids, [(c.tag, f"{c.name} {c.notes or ''}".strip()) for c in types if c.tag], [png])
    raise llm.AIError(f"Unknown AI provider {provider!r}")


def ask_split(ask_ids, ids: list[int], min_ids: int = 4) -> tuple[dict, dict]:
    """ask_ids(ids) -> (answer, usage). When the answer is cut off (the model ran out of output room on a
    tile with many walls), ask again about each half of the walls, same image, and join the answers.
    Seen on a 117-wall sheet: one DeepSeek tile hit its 16k limit and its walls got no vote at all."""
    try:
        return ask_ids(ids)
    except llm.AnswerCutOff:
        if len(ids) < 2 * min_ids:
            raise
    half = len(ids) // 2
    (a, ua), (b, ub) = ask_split(ask_ids, ids[:half], min_ids), ask_split(ask_ids, ids[half:], min_ids)
    usage = {"model": ua.get("model") or ub.get("model"),
             "input_tokens": ua.get("input_tokens", 0) + ub.get("input_tokens", 0),
             "output_tokens": ua.get("output_tokens", 0) + ub.get("output_tokens", 0)}
    return {"walls": (a.get("walls") or []) + (b.get("walls") or [])}, usage


def mock_answer(provider: str, walls: list[dict], ids: list[int], types: list[Classification]) -> tuple[dict, dict]:
    """AI_MOCK: plausible, slightly different answers per provider, so the review flow can be tried."""
    tags = [c.tag for c in types if c.tag]
    out = []
    for i in ids:
        w = walls[i]
        is_wall = w["thickness_in"] >= 3.5 and w["length_ft"] >= 2
        tag = w.get("tag") or (tags[0] if tags else None)
        conf = "high"
        if provider == "gemini" and i % 9 == 4:
            is_wall = not is_wall  # a disagreement -> goes to review
        if provider == "claude" and i % 11 == 5 and len(tags) > 1:
            tag = tags[1]
        out.append({"n": i, "is_wall": is_wall, "is_drywall": is_wall, "type_tag": tag if is_wall else None,
                    "confidence": conf,
                    "reason": ("Two parallel lines between rooms" if is_wall else "Too thin or short for a wall")
                    + " (mock answer)"})
    return {"walls": out}, {"model": f"mock-{provider}", "input_tokens": 0, "output_tokens": 0}


def providers() -> list[str]:
    """First-round wall checkers from WALL_CHECK_TIER1 that have a key. Claude alone if none do."""
    if settings.ai_mock:
        return ["claude", "gemini"]
    wanted = [p.strip() for p in settings.wall_check_tier1.split(",") if p.strip()]
    out = [p for p in wanted if provider_enabled(p)]
    if not out and provider_enabled("claude"):
        out = ["claude"]
    return out


def escalation_model() -> str | None:
    """Claude model that settles walls the first round could not, or None."""
    m = settings.wall_check_tier2.strip()
    return m if m and not settings.ai_mock and llm.ai_enabled() else None


# ------------------------------------------------------------------ rules

def combine(walls: list[dict], answers: dict[str, dict[int, dict]], models: dict[str, str],
            tag_to_id: dict[str, str], ids: list[int]) -> list[dict]:
    """answers: provider -> {n: answer}. Returns one decision per checked wall index."""
    out = []
    for i in ids:
        w = walls[i]
        votes = []
        for p, by_n in answers.items():
            a = by_n.get(i)
            if a is None:
                continue
            tag = (a.get("type_tag") or "").strip()
            votes.append({
                "provider": p, "model": models.get(p, p), "is_wall": bool(a.get("is_wall")),
                "is_drywall": bool(a.get("is_drywall")), "type_tag": tag or None,
                "type_id": tag_to_id.get(tag.lower()) if tag else None,
                "confidence": a.get("confidence") or "low", "reason": (a.get("reason") or "")[:500],
            })
        verdict, why, type_id = _decide(w, votes)
        out.append({"index": i, "verdict": verdict, "why": why, "classification_id": type_id, "votes": votes})
    return out


def _decide(w: dict, votes: list[dict]) -> tuple[str, str, str | None]:
    geo_type = w.get("classification_id")
    if not votes:
        return "review", "No AI answer for this wall", geo_type
    walls_ = {v["is_wall"] for v in votes}
    if len(walls_) > 1:
        return "review", "Models disagree on whether this is a wall", geo_type
    sure = all(v["confidence"] != "low" for v in votes) and (len(votes) > 1 or votes[0]["confidence"] == "high")
    if not votes[0]["is_wall"]:
        return ("not_wall" if sure else "review"), ("All models: not a wall" if sure else "Unsure: maybe not a wall"), None
    if len({v["is_drywall"] for v in votes}) > 1:
        return "review", "Models disagree on drywall scope", geo_type
    if not votes[0]["is_drywall"]:
        return ("not_drywall" if sure else "review"), "All models: wall is not drywall", geo_type
    ai_types = {v["type_id"] for v in votes if v["type_id"]}
    if len(ai_types) > 1:
        return "review", "Models picked different wall types", geo_type
    ai_type = next(iter(ai_types), None)
    if geo_type and ai_type and ai_type != geo_type:
        return "review", "AI wall type differs from the tag printed on the drawing", geo_type
    if not sure:
        return "review", "Models are not sure", geo_type or ai_type
    return "wall", ("Tag on drawing, AI agrees" if geo_type else "All models agree"), geo_type or ai_type


def _checker_decides(w: dict, v: dict, verdict: str, why: str, cid: str | None) -> tuple[str, str, str | None]:
    """The second-look model alone decides when it is at least medium sure. Measured on a 117-wall sheet
    against an estimator's takeoff: round 1 (DeepSeek) said "drywall wall" on all 61 walls left unsure,
    while Claude's medium/high "not a wall" was right 9 times in 10. Letting the checker settle took 15
    walls out of review, 12 correctly, with the auto "wall" precision unchanged at 90%. A low-confidence
    checker, or a type that contradicts the printed tag, stays in review."""
    if v["confidence"] not in ("medium", "high"):
        return verdict, why, cid
    geo = w.get("classification_id")
    if not v["is_wall"]:
        return "not_wall", "checker is sure it is not a wall", None
    if not v["is_drywall"]:
        return "not_drywall", "checker is sure it is not drywall", geo
    if geo and v["type_id"] and v["type_id"] != geo:
        return verdict, why, cid
    return "wall", "checker is sure it is a drywall wall", geo or v["type_id"]


# ------------------------------------------------------------------ job

def run_check(run: AiRun, db) -> None:
    parent = db.get(AiRun, run.parent_id)
    sheet = db.get(Sheet, run.sheet_id)
    if not parent or not parent.result or not sheet:
        raise llm.AIError("The detection run for this check is gone.")
    walls = parent.result.get("walls", [])
    ids = list(range(len(walls)))
    if not ids:
        raise llm.AIError("There are no detected walls to check.")
    if len(ids) > settings.wall_check_max_walls:
        raise llm.AIError(f"{len(ids)} walls is too many for one check (max {settings.wall_check_max_walls}). "
                          "Box a smaller area and detect again.")
    who = providers()
    if not who:
        raise llm.AIError("AI is not set up. Add ANTHROPIC_API_KEY (and optionally GEMINI_API_KEY) to .env.")

    types = (db.query(Classification).filter(Classification.project_id == sheet.project_id,
                                             Classification.kind == "linear")
             .order_by(Classification.sort_order).all())
    tag_to_id = {c.tag.strip().lower(): c.id for c in types if c.tag and c.tag.strip()}
    img = Image.open(sheet.image_path)
    tiles = plan_tiles(walls, ids, parent.rect, img.size)
    jobs = []
    for box, chunk in tiles:
        png = _png(draw_tile(img, walls, box, chunk, sheet.pixels_per_foot or 18.75))
        jobs.append((png, chunk, _prompt(sheet, walls, chunk, types, 1)))

    answers: dict[str, dict[int, dict]] = {p: {} for p in who}
    models, errors = {}, {}
    usage_total = {"input_tokens": 0, "output_tokens": 0, "calls": 0, "cost_usd": 0.0, "unpriced_calls": 0}
    per_provider: dict[str, dict] = {}

    def call(provider: str, job, claude_model=None):
        png, chunk, prompt = job
        if settings.ai_mock:
            return mock_answer(provider, walls, chunk, types)
        return ask_split(lambda ids: ask(provider, png, _prompt(sheet, walls, ids, types, 1) if ids != chunk
                                          else prompt, ids, types, claude_model), chunk)

    def account(p: str, usage: dict):
        models[p] = usage.get("model", p)
        cost = estimate_cost(p, usage.get("model"), usage.get("input_tokens", 0), usage.get("output_tokens", 0))
        pu = per_provider.setdefault(p, {"input_tokens": 0, "output_tokens": 0, "calls": 0, "cost_usd": 0.0})
        pu["input_tokens"] += usage.get("input_tokens", 0)
        pu["output_tokens"] += usage.get("output_tokens", 0)
        pu["calls"] += 1
        if cost is None:
            usage_total["unpriced_calls"] += 1
        else:
            pu["cost_usd"] += cost
            usage_total["cost_usd"] += cost
        usage_total["input_tokens"] += usage.get("input_tokens", 0)
        usage_total["output_tokens"] += usage.get("output_tokens", 0)
        usage_total["calls"] += 1

    def run_round(plan: list[tuple[str, tuple, str | None]], into: dict[str, dict[int, dict]]):
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [(p, pool.submit(call, p, j, cm), j[1]) for p, j, cm in plan]
            for p, fut, chunk in futures:
                try:
                    data, usage = fut.result()
                except llm.AIError as e:
                    errors[p] = str(e)
                    continue
                account(p, usage)
                allowed = set(chunk)
                for a in data.get("walls", []):
                    if isinstance(a, dict) and isinstance(a.get("n"), int) and a["n"] in allowed:
                        into.setdefault(p, {})[a["n"]] = a

    # Round 1: the cheap models on every wall.
    run_round([(p, j, None) for p in who for j in jobs], answers)
    answered = {p: a for p, a in answers.items() if a}
    if not answered:
        raise llm.AIError("; ".join(f"{p}: {e}" for p, e in errors.items()) or "No AI answers.")
    decisions = combine(walls, answered, models, tag_to_id, ids)

    # Round 2: Claude looks only at the walls round 1 left for review.
    esc = escalation_model()
    # Second look for every unsure wall, and for any verdict that rests on a single cheap model, either way:
    # dropping a real wall loses quantity, and accepting a fake one adds it. Measured on a 117-wall sheet:
    # all 14 walls wrongly accepted had only DeepSeek's "high" vote, which it gives to almost any two lines.
    unsure = [d["index"] for d in decisions if d["verdict"] == "review" or len(d["votes"]) < 2]
    escalated = 0
    if esc and unsure and "claude" not in who:
        jobs2 = []
        for box, chunk in plan_tiles(walls, unsure, parent.rect, img.size):
            png = _png(draw_tile(img, walls, box, chunk, sheet.pixels_per_foot or 18.75))
            jobs2.append((png, chunk, _prompt(sheet, walls, chunk, types, 1)))
        second: dict[str, dict[int, dict]] = {}
        run_round([("claude", j, esc) for j in jobs2], second)
        by_index = {d["index"]: d for d in decisions}
        for i, a in (second.get("claude") or {}).items():
            d = by_index[i]
            new_vote = combine(walls, {"claude": {i: a}}, models, tag_to_id, [i])[0]["votes"]
            d["votes"] = d["votes"] + new_vote
            # Decide again on every vote: round-1 models plus Claude, same agreement rules.
            verdict, why, cid = _decide(walls[i], d["votes"])
            checker = models.get("claude", esc)
            if verdict == "review" and new_vote:
                # The second look is the tie-breaker: a confident checker settles it even against round 1.
                verdict, why, cid = _checker_decides(walls[i], new_vote[0], verdict, why, cid)
            if verdict != "review":
                escalated += 1
                d["verdict"], d["classification_id"] = verdict, cid
                d["why"] = f"Settled after a second look by {checker}: {why.lower()}"
            else:
                d["why"] = f"Still unsure after a second look by {checker}: {why.lower()}"

    # Round 3: Agentic pipeline: Jev memorizes drywall types, Claude drafts extents, Gemini audits.
    from app.services.ai import drywall_types, wall_trace

    # Step 1: Ensure Jev evaluates and memorizes all project linear wall types
    undecided = [c for c in types if c.is_drywall is None and not (c.drywall_proof or {}).get("manual")]
    if undecided:
        try:
            user_rec = db.get(User, run.created_by) if run.created_by else None
            by_name = user_rec.email if user_rec else "agentic_pipeline"
            drywall_types.decide(types, by=by_name)
            db.commit()
        except Exception as e:
            errors["jev"] = f"Jev drywall types evaluation error: {e}"

    by_id = {c.id: c for c in types}
    drywall_ids = {c.id for c in types if c.is_drywall}
    not_drywall = {c.id: (c.tag, c.drywall_prob) for c in types if c.is_drywall is False}
    seeds = [i for i in ids if walls[i].get("classification_id") in drywall_ids]

    # Step 2: Ground & locate tags on sheet if seeds not already linked
    tag_map = {c.tag.strip().lower(): c.id for c in types if c.tag and c.tag.strip() and c.id in drywall_ids}
    if not seeds and tag_map:
        from app.services.detection.wall_detect import tag_result_walls, filtered_tag_words
        from app.services.documents.ocr import as_points, sheet_ocr
        from app.models import PlanFile
        import fitz
        plan_file = db.get(PlanFile, sheet.file_id)
        words = []
        if plan_file and plan_file.path:
            try:
                with fitz.open(plan_file.path) as doc:
                    # Grid bubbles, callouts and other symbols are dropped (tag_symbols.py).
                    words, _ = filtered_tag_words(doc[sheet.page_index], sheet.dpi / 72, tag_map)
            except Exception:
                pass
        if not words and sheet.image_path:
            words = as_points(sheet_ocr(sheet.image_path, run=False))
        if words:
            tag_result_walls(walls, words, tag_map, sheet.pixels_per_foot or 18.75)
            seeds = [i for i in ids if walls[i].get("classification_id") in drywall_ids]

    traces, trace_note = [], None
    if not drywall_ids:
        trace_note = "No wall type was classified as drywall by Jev in the project legend."
    elif not seeds:
        trace_note = "No drywall wall tag was found next to a detected wall on this sheet."
    elif not wall_trace.trace_ready():
        trace_note = "Tagged walls were not traced: add GEMINI_API_KEY and ANTHROPIC_API_KEY to .env."
    else:
        # Step 3 & 4: Claude Drafter traces extents; Gemini Auditor cross-checks proofs
        traces, trace_errors = wall_trace.trace(img, sheet, walls, seeds, by_id, esc, account)
        errors.update({f"trace ({k})": v for k, v in trace_errors.items()})

    # Step 5: Settle decisions with dual-agent consensus and noise filtering
    wall_trace.apply_traces(decisions, traces, walls, not_drywall)

    counts: dict[str, int] = {}
    for d in decisions:
        counts[d["verdict"]] = counts.get(d["verdict"], 0) + 1
    used = list(answered) + (["claude"] if escalated or (esc and unsure and "claude" in models) else [])
    used += [p for p in ("gemini", "claude") if traces and p in models and p not in used]
    run.result = {"detect_run_id": parent.id, "walls": decisions, "counts": counts, "providers": used,
                  "models": models, "errors": errors, "images": len(jobs), "escalated": escalated,
                  "sent_to_escalation": len(unsure) if esc and "claude" not in who else 0,
                  "calls": usage_total["calls"], "usage": per_provider,
                  "unpriced_calls": usage_total["unpriced_calls"], "traces": traces, "trace_note": trace_note}
    run.model = " + ".join(dict.fromkeys(models.get(p, p) for p in used))[:60]
    run.input_tokens, run.output_tokens = usage_total["input_tokens"], usage_total["output_tokens"]
    # A call whose model has no listed price makes the run's total unknown rather than too low.
    run.cost_usd = None if usage_total["unpriced_calls"] else round(usage_total["cost_usd"], 6)
