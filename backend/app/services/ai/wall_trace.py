"""Trace tagged drywall walls: Claude acts as the Drafter (tracing extents from tag anchors),
and Gemini acts as the Auditor (cross-checking against visual plan and ground truth proofs).

Runs inside the agentic wall check:
1. Jev classifies drywall wall types from the legend (drywall_types.py).
2. Geometry & OCR ground verified drywall tags on the sheet and locate their anchor segments.
3. Claude (Drafter) traces the continuous wall run from each tag anchor (start to end extents,
   stopping at doors, openings, and type changes).
4. Gemini (Auditor) cross-checks Claude's trace against the drawing image, verifying door boundaries,
   continuity, and approving or correcting the segment list.
5. Settle combines both models' findings with dual-agent proof, and filters out non-drywall noise.

Lengths and geometry always come from the vector segments, never hallucinated by models.
"""

import base64
import math
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw

from app.core.config import settings
from app.models import Classification, Sheet
from app.services.ai import llm
from app.services.ai.ai_tasks import CONFIDENCE, _obj
from app.services.ai.wall_ai import PER_TILE, SEND_PX, _png, draw_tile, plan_tiles

AUDIT_BATCH = 8  # traces per Gemini audit call
TRACE_REACH_FT = 25  # how far around a tag to show segments; longer runs continue on the next seed

# Claude Drafter schema: traces continuous wall run and extent boundaries from tag anchor
CLAUDE_SCHEMA = _obj({"walls": {"type": "array", "items": _obj({
    "n": {"type": "integer"},
    "segments": {"type": "array", "items": {"type": "integer"}},
    "start_extent": {"type": "string"},
    "end_extent": {"type": "string"},
    "confidence": CONFIDENCE,
    "reason": {"type": "string"},
})}})

# Gemini Auditor schema: audits Claude's proposed trace against image and proofs
GEMINI_SCHEMA = _obj({"walls": {"type": "array", "items": _obj({
    "n": {"type": "integer"},
    "agree": {"type": "boolean"},
    "segments": {"type": "array", "items": {"type": "integer"}},
    "door_opening_respected": {"type": "boolean"},
    "confidence": CONFIDENCE,
    "audit_reason": {"type": "string"},
})}})

CLAUDE_SYSTEM = (
    "You are an expert architectural drafter specializing in drywall takeoffs. "
    "A geometry program has identified candidate wall segments with numbers on the floor plan. "
    "For each tagged segment (marked with a black circle), your job is to trace the continuous wall "
    "run: determine which segment numbers form that wall from start to end, stopping at corners, "
    "junctions with other wall types, and door/window openings. Use 'low' confidence when you cannot tell."
)

GEMINI_SYSTEM = (
    "You are a rigorous construction takeoff auditor verifying drywall wall extents. "
    "An architectural drafter (Claude) has proposed which numbered segments form each tagged wall. "
    "Your job is to cross-check this trace against the visual drawing and ground-truth geometry proofs: "
    "verify that the wall does NOT cross doors or openings, that no segments are missing or erroneously added, "
    "and confirm or correct the trace. Use 'low' confidence when you cannot tell."
)

CLAUDE_PROMPT = """The image shows part of sheet {sheet}. Coloured lines with a number are wall segments.
Black circles mark wall type tags printed on the drawing.

For each tagged segment below, trace the continuous wall carrying that tag:
1. Follow it in both directions from the tag.
2. Include all segment numbers that belong to this wall run.
3. STOP where the wall terminates, meets another wall type, or hits a door or opening (do not cross doors).
4. Include the tagged segment itself. Use only segment numbers visible in this image.

Tagged segments to trace:
{seeds}

For each tagged segment answer:
- n: the tagged segment number
- segments: list of all segment numbers in this continuous wall run
- start_extent: where one end stops (e.g. 'corner at exterior wall', 'T-junction at corridor')
- end_extent: where the other end stops (e.g. 'door opening to room 101')
- confidence: high, medium, or low
- reason: brief explanation of how the wall runs"""

GEMINI_PROMPT = """The image shows part of sheet {sheet}. Coloured lines with a number are wall segments.
Black circles mark wall type tags printed on the drawing.

Claude (the drafter) traced the continuous wall for each tag as follows:
{traces}

Audit each trace against the drawing:
1. Verify if the proposed segments form a single continuous wall of that type.
2. Check door/opening bounds: Did Claude cross a door swing, opening, or window? (door_opening_respected must be true only if openings are strictly respected).
3. If Claude's segment list is accurate, set agree=true.
4. If inaccurate (segments missing, extra segments, or crosses a door), set agree=false and provide the corrected list of segment numbers in segments.
5. Provide specific audit reasons.

For each tagged segment answer: n, agree, segments, door_opening_respected, confidence, audit_reason."""


def _clean(nums, allowed: set[int], seed: int) -> list[int]:
    out = {n for n in (nums or []) if isinstance(n, int) and n in allowed}
    out.add(seed)
    return sorted(out)


def plan_trace_tiles(walls: list[dict], seeds: list[int], size: tuple[int, int], ppf: float):
    """[(box, seeds in it, segments to draw)]. Each box covers its seeds plus TRACE_REACH_FT around them."""
    W, H = size
    reach = int(ppf * TRACE_REACH_FT)
    out = []
    for box, chunk in plan_tiles(walls, seeds, None, size):
        bx = (max(0, box[0] - reach), max(0, box[1] - reach), min(W, box[2] + reach), min(H, box[3] + reach))

        def inside(j: int) -> bool:
            return any(bx[0] <= x <= bx[2] and bx[1] <= y <= bx[3] for x, y in walls[j]["points"])

        near = [j for j in range(len(walls)) if inside(j)]
        if len(near) > PER_TILE:  # keep the seeds and the segments closest to them
            def dist(j: int) -> float:
                mx = sum(p[0] for p in walls[j]["points"]) / 2
                my = sum(p[1] for p in walls[j]["points"]) / 2
                return min(math.hypot(mx - sum(p[0] for p in walls[s]["points"]) / 2,
                                      my - sum(p[1] for p in walls[s]["points"]) / 2) for s in chunk)
            keep = set(chunk)
            near = sorted(set(chunk) | set(sorted((j for j in near if j not in keep), key=dist)[:PER_TILE - len(keep)]))
        out.append((bx, chunk, near))
    return out


def draw_trace_tile(img: Image.Image, walls: list[dict], box, seeds: list[int], near: list[int],
                    ppf: float) -> bytes:
    tile = draw_tile(img, walls, box, near, ppf)
    scale = min(1.0, SEND_PX / max(tile.size))
    d = ImageDraw.Draw(tile)
    r = max(14, int(22 / scale))
    for s in seeds:
        at = walls[s].get("tag_at")
        if at:
            x, y = at[0] - box[0], at[1] - box[1]
            d.ellipse([x - r, y - r, x + r, y + r], outline=(0, 0, 0), width=max(2, int(3 / scale)))
    return _png(tile)


def _seed_lines(walls: list[dict], seeds: list[int], types: dict[str, Classification]) -> str:
    lines = []
    for s in seeds:
        c = types.get(walls[s].get("classification_id"))
        desc = f" ({c.name}{', ' + c.notes[:120] if c and c.notes else ''})" if c else ""
        lines.append(f'- n={s}: tag "{walls[s].get("tag")}"{desc}, {walls[s]["length_ft"]:.1f} ft')
    return "\n".join(lines)


def _ask_gemini(png: bytes, prompt: str):
    from app.services.ai import vision_providers as vp
    return vp.ask_gemini(GEMINI_SYSTEM, prompt, GEMINI_SCHEMA, [png])


def _ask_claude(png: bytes, prompt: str, model: str | None):
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                            "data": base64.standard_b64encode(png).decode()}},
               {"type": "text", "text": prompt}]
    return llm.extract_json(CLAUDE_SYSTEM, content, CLAUDE_SCHEMA, max_tokens=8000, model=model)


def trace_ready() -> bool:
    return settings.ai_mock or (bool(settings.gemini_api_key) and llm.ai_enabled())


def trace(img: Image.Image, sheet: Sheet, walls: list[dict], seeds: list[int], types: dict[str, Classification],
          claude_model: str | None, account) -> tuple[list[dict], dict[str, str]]:
    """Trace every seed with Claude as Drafter and Gemini as Auditor. account(provider, usage) records cost."""
    ppf = sheet.pixels_per_foot or 18.75
    sheet_name = f"{sheet.number or ''} {sheet.title or ''}".strip()
    traces, errors = [], {}
    for box, chunk, near in plan_trace_tiles(walls, seeds, img.size, ppf):
        allowed = set(near)
        if settings.ai_mock:
            cla = {s: {"n": s, "segments": [s], "start_extent": "mock corner", "end_extent": "mock junction",
                       "confidence": "high", "reason": "mock draft"} for s in chunk}
            gem = {s: {"n": s, "agree": True, "segments": [s], "door_opening_respected": True,
                       "confidence": "high", "audit_reason": "mock audit confirmation"} for s in chunk}
            cla_model, gem_model = "mock-claude", "mock-gemini"
        else:
            png = draw_trace_tile(img, walls, box, chunk, near, ppf)
            # Step 3: Claude Drafter traces wall extents from tag anchors
            cla, cla_model = {}, "claude"
            try:
                data_cla, usage_cla = _ask_claude(
                    png,
                    CLAUDE_PROMPT.format(sheet=sheet_name, seeds=_seed_lines(walls, chunk, types)),
                    claude_model
                )
                account("claude", usage_cla)
                cla_model = usage_cla.get("model", "claude")
                cla = {a["n"]: a for a in data_cla.get("walls", []) if isinstance(a, dict) and a.get("n") in chunk}
            except llm.AIError as e:
                errors["claude"] = str(e)
                continue

            # Step 4: Gemini Auditor cross-checks Claude's proposed traces
            listing = "\n".join(
                f"- n={s} (tag \"{walls[s].get('tag')}\"): proposed segments {_clean(cla[s].get('segments'), allowed, s)}, "
                f"starts: {cla[s].get('start_extent') or '?'}, ends: {cla[s].get('end_extent') or '?'}, "
                f"reason: {cla[s].get('reason') or ''}"
                for s in chunk if s in cla
            )
            gem, gem_model = {}, "gemini"
            if listing and bool(settings.gemini_api_key):
                # A few traces per call: one call with all 39 tags of a sheet was too much to audit at once.
                drafted = [s for s in chunk if s in cla]
                lines = dict(zip(drafted, listing.split("\n")))
                parts = [drafted[k:k + AUDIT_BATCH] for k in range(0, len(drafted), AUDIT_BATCH)]
                with ThreadPoolExecutor(max_workers=4) as pool:  # each audit call takes about a minute
                    futures = [(part, pool.submit(_ask_gemini, png, GEMINI_PROMPT.format(
                        sheet=sheet_name, traces="\n".join(lines[s] for s in part)))) for part in parts]
                    for part, fut in futures:
                        try:
                            data_gem, usage_gem = fut.result()
                        except llm.AIError as e:
                            errors["gemini"] = str(e)
                            continue
                        account("gemini", usage_gem)
                        gem_model = usage_gem.get("model", "gemini")
                        gem.update({a["n"]: a for a in data_gem.get("walls", []) if isinstance(a, dict) and a.get("n") in part})

        for s in chunk:
            if s in cla:
                traces.append(settle(walls, s, cla[s], gem.get(s), allowed, cla_model, gem_model))
    return traces, errors


def settle(walls: list[dict], seed: int, cla: dict, gem: dict | None, allowed: set[int],
           cla_model: str, gem_model: str) -> dict:
    """One trace's outcome from Claude's drafting and Gemini's audit."""
    tag, cid = walls[seed].get("tag"), walls[seed].get("classification_id")
    c_segs = _clean(cla.get("segments"), allowed, seed)
    start_ex = cla.get("start_extent", "start")
    end_ex = cla.get("end_extent", "end")
    c_conf = cla.get("confidence", "medium")

    if gem is None:
        # Gemini audit not available; accept Claude if high confidence, else review
        verdict = "wall" if c_conf == "high" else "review"
        segs = c_segs
        why = f"Traced from tag {tag} by Claude ({start_ex} to {end_ex})" + (
            "; Gemini audit was unavailable" if c_conf == "high" else "; needs review (unaudited)")
    elif gem.get("agree") and gem.get("confidence") != "low":
        # Gemini Auditor agrees with Claude's trace
        verdict = "wall"
        segs = c_segs
        door_note = " (openings verified)" if gem.get("door_opening_respected") else ""
        why = f"Traced from tag {tag} by Claude ({start_ex} to {end_ex}); Gemini audit confirmed{door_note}"
    elif not gem.get("agree") and gem.get("confidence") in ("high", "medium"):
        # Gemini Auditor corrected Claude's trace
        g_segs = _clean(gem.get("segments"), allowed, seed)
        added = len(set(g_segs) - set(c_segs))
        removed = len(set(c_segs) - set(g_segs))
        verdict = "wall"
        segs = g_segs
        why = f"Traced from tag {tag}; Gemini audit corrected Claude (+{added} / -{removed} segments): {gem.get('audit_reason', '')[:80]}"
    else:
        # Discrepancy or low confidence
        g_segs = _clean(gem.get("segments"), allowed, seed) if gem else []
        segs = sorted(set(c_segs) | set(g_segs))
        verdict = "review"
        why = f"Audit discrepancy on tag {tag}: Claude and Gemini disagree"

    def vote(provider, model, role, a, extra):
        return {
            "provider": provider, "model": model, "role": role, "is_wall": True, "is_drywall": True,
            "type_tag": tag, "type_id": cid, "confidence": (a or {}).get("confidence") or "low",
            "reason": (f"{extra} {(a or {}).get('reason') or (a or {}).get('audit_reason') or ''}").strip()[:500]
        }

    votes = [vote("claude", cla_model, "drafter", cla, f"Claude Drafter extent: {start_ex} -> {end_ex}.")]
    if gem is not None:
        votes.append(vote("gemini", gem_model, "auditor", gem,
                          "Gemini Auditor: Agrees with trace." if gem.get("agree") else f"Gemini Auditor: Corrected to segments {segs}."))
    return {
        "seed": seed, "tag": tag, "classification_id": cid, "tag_at": walls[seed].get("tag_at"),
        "segments": segs, "length_ft": round(sum(walls[j]["length_ft"] for j in segs), 2),
        "verdict": verdict, "why": why, "votes": votes
    }


def apply_traces(decisions: list[dict], traces: list[dict], walls: list[dict],
                 not_drywall: dict[str, tuple[str, float | None]]) -> None:
    """Fold trace outcomes and the legend decision into the per-wall decisions (in place).
    not_drywall: classification id -> (tag, Jev probability) for types the legend says are not drywall."""
    by_index = {d["index"]: d for d in decisions}
    claims: dict[int, list[dict]] = {}
    for t in traces:
        for j in t["segments"]:
            claims.setdefault(j, []).append(t)
    for j, ts in claims.items():
        d = by_index.get(j)
        if d is None:
            continue
        cids = {t["classification_id"] for t in ts}
        d["votes"] = d["votes"] + [v for t in ts for v in t["votes"]]
        d["trace"] = [{"seed": t["seed"], "tag": t["tag"], "segments": t["segments"], "length_ft": t["length_ft"]}
                      for t in ts]
        if len(cids) > 1:
            d["verdict"], d["why"] = "review", "Traced into walls of different tags: " + ", ".join(
                sorted({str(t["tag"]) for t in ts}))
            continue
        t = ts[0]
        d["classification_id"] = t["classification_id"]
        if any(x["verdict"] == "review" for x in ts):
            d["verdict"], d["why"] = "review", t["why"]
        elif d["verdict"] in ("not_wall", "not_drywall") and j != t["seed"]:
            said = d["verdict"].replace("_", " ")
            d["verdict"] = "review"
            d["why"] = f"Traced as part of the tag {t['tag']} wall, but the first round said {said}"
        else:
            d["verdict"], d["why"] = "wall", t["why"]

    # Filter unclaimed noise and non-drywall tags
    for d in decisions:
        if d["index"] in claims:
            continue
        cid = walls[d["index"]].get("classification_id")
        w = walls[d["index"]]
        if cid in not_drywall and d["verdict"] != "not_wall":
            tag, p = not_drywall[cid]
            d["verdict"], d["classification_id"] = "not_drywall", cid
            d["why"] = f"Legend: type {tag} is not drywall" + (f" (Jev {p:.0%})" if p is not None else "")
        elif traces:
            # High-noise filters for unclaimed lines on sheets with verified drywall traces:
            # 1. Obvious non-drywall thickness (> 12 inches)
            if w.get("thickness_in", 0) > 12:
                d["verdict"] = "not_wall"
                d["why"] = f"Thickness {w['thickness_in']:.1f}\" > 12\" (foundation/slab/border, not drywall partition)"
            # 2. Extreme length (> 80 ft) with thin profile (< 4.5 in): title block / sheet border
            elif w.get("length_ft", 0) > 80 and w.get("thickness_in", 0) < 4.5:
                d["verdict"] = "not_wall"
                d["why"] = f"Length {w['length_ft']:.0f} ft > 80 ft (sheet border, table or grid line)"
            # 3. Hairline (< 0.2 pt pen): dimension or hatching line
            elif w.get("stroke_pt") is not None and w.get("stroke_pt") < 0.2:
                d["verdict"] = "not_wall"
                d["why"] = f"Hairline stroke ({w['stroke_pt']:.2f} pt): dimension or hatching line"
