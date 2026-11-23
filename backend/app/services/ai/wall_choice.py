"""Cheap one-image model call (Gemini, or a small Claude model as fallback) that picks which candidate wall a printed wall tag names."""

import base64
import io
from math import isfinite

from PIL import Image, ImageDraw, ImageFont

from app.services.ai import llm
from app.services.ai import vision_providers as vp
from app.services.ai.llm import AIError

PADDING = 350
CROP_MAX = 900
MAX_OUTPUT_TOKENS = 600
COLORS = ["#e11d48", "#2563eb", "#16a34a", "#ea580c", "#9333ea", "#0891b2", "#ca8a04", "#db2777"]
SCHEMA = {"type": "object", "properties": {"choice": {"type": "integer"}, "confidence": {"type": "number"},
                                           "reason": {"type": "string"}},
          "required": ["choice", "confidence", "reason"], "additionalProperties": False}
SYSTEM = "You read architectural floor plans. Answer only with the requested JSON."


def _window(image: Image.Image, tag_box: list[float], candidates: list[dict]) -> list[int]:
    xs, ys = [tag_box[0], tag_box[2]], [tag_box[1], tag_box[3]]
    for c in candidates:
        for x, y in c["centerline"]:
            xs.append(x)
            ys.append(y)
    x0, y0, x1, y1 = min(xs) - PADDING, min(ys) - PADDING, max(xs) + PADDING, max(ys) + PADDING
    cx, cy = (tag_box[0] + tag_box[2]) / 2, (tag_box[1] + tag_box[3]) / 2
    if x1 - x0 > CROP_MAX:  # Too wide: keep a window centred on the tag.
        x0, x1 = cx - CROP_MAX / 2, cx + CROP_MAX / 2
    if y1 - y0 > CROP_MAX:
        y0, y1 = cy - CROP_MAX / 2, cy + CROP_MAX / 2
    w, h = image.size
    return [max(0, int(x0)), max(0, int(y0)), min(w, int(x1) + 1), min(h, int(y1) + 1)]


def _marked_png(image: Image.Image, tag_box: list[float], candidates: list[dict]) -> bytes:
    crop = _window(image, tag_box, candidates)
    img = image.convert("RGB").crop(crop)
    scale = min(1.0, CROP_MAX / max(img.size))
    if scale < 1:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    draw = ImageDraw.Draw(img)

    def pt(p):
        return ((p[0] - crop[0]) * scale, (p[1] - crop[1]) * scale)

    try:
        font = ImageFont.load_default(size=34)
    except TypeError:
        font = ImageFont.load_default()
    for i, c in enumerate(candidates):
        color = COLORS[i % len(COLORS)]
        a, b = (pt(p) for p in c["centerline"][:2])
        draw.line([a, b], fill=color, width=5)
        draw.text(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), str(i + 1), fill=color, font=font,
                  stroke_width=3, stroke_fill="white", anchor="mm")
    x0, y0 = pt(tag_box[:2])
    x1, y1 = pt(tag_box[2:])
    draw.rectangle((x0, y0, x1, y1), outline="black", width=3)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _error(message: str, usage: dict) -> AIError:
    error = AIError(message)
    error.usage = dict(usage)
    return error


CLAUDE_CHOICE_MODEL = "claude-haiku-5-5"


def _prompt(tag: str, n: int) -> str:
    return (
        f"The image is a crop of a floor plan. The wall tag \"{tag}\" is the symbol outlined in black. A tag symbol "
        "has a thin leader line that ends on the wall it names. Numbered coloured lines (1 to "
        f"{n}) mark candidate walls. Which NUMBER is the wall the tag's leader line points to? "
        "Answer 0 if none or unclear. Return choice, confidence (0 to 1) and a short reason."
    )


def _checked(data: dict, n: int, who: str, usage: dict) -> int | None:
    choice, conf = data.get("choice"), data.get("confidence")
    if type(choice) is not int or not 0 <= choice <= n:
        raise _error(f"{who} returned an invalid wall choice.", usage)
    if conf is not None and not (type(conf) in (int, float) and isfinite(conf) and 0 <= conf <= 1):
        raise _error(f"{who} returned an invalid wall choice confidence.", usage)
    return choice - 1 if choice else None


def choose_wall(image: Image.Image, tag_box: list[float], tag: str, candidates: list[dict]
                ) -> tuple[int | None, dict]:
    """Return (0-based index of the candidate the tag's leader points to, or None if unclear; usage)."""
    n = len(candidates)
    png = _marked_png(image, tag_box, candidates)
    data, usage = vp.ask_gemini(SYSTEM, _prompt(tag, n), SCHEMA, [png], need=None, max_output_tokens=MAX_OUTPUT_TOKENS)
    return _checked(data, n, "Gemini", usage), usage


def choose_wall_claude(image: Image.Image, tag_box: list[float], tag: str, candidates: list[dict]
                       ) -> tuple[int | None, dict]:
    """The same question asked of a small Claude model, for when Gemini is unavailable."""
    n = len(candidates)
    png = _marked_png(image, tag_box, candidates)
    block = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.standard_b64encode(png).decode()}}
    data, usage = llm.extract_json(SYSTEM, [block, {"type": "text", "text": _prompt(tag, n)}], SCHEMA,
                                   max_tokens=2000, model=CLAUDE_CHOICE_MODEL)
    return _checked(data, n, "Claude", usage), usage
