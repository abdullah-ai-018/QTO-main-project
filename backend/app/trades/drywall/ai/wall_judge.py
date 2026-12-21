"""Gemini judges what each wall-style group is; the PDF's own geometry does all the measuring.

Vision models are good at saying what an object is and poor at measuring it, so this module never asks for
coordinates. It asks two cheap questions per floor plan:

1. Where is the floor plan on the sheet? (one low-resolution page image, a rough box is enough)
2. For each style group, are these close-up examples real walls or something else? (one montage per group)

Every call goes through a Budget that counts tokens and stops before an estimated spend limit is passed.
"""

import io
from dataclasses import dataclass, field

import fitz
from PIL import Image

from app.services.ai import llm
from app.services.ai import vision_providers as vp
from app.services.detection import floor_walls as fw

# USD per million tokens (input, output) used only to stop runaway spend. These are an upper-bound assumption
# for a Flash-class model from third-party price listings, not a verified price: pricing.py stays the record.
ASSUMED_RATE = (1.50, 9.00)
DEFAULT_CAP_USD = 0.30
ACCEPT_SHARE = 0.6      # share of a group's examples that must be real walls
MIN_EXAMPLES = 2
PAGE_EDGE = 1400
SYSTEM = "You read architectural floor plans. Answer only with the requested JSON."

BOX_SCHEMA = {"type": "object", "properties": {k: {"type": "number"} for k in ("x0", "y0", "x1", "y1")}
              | {"reason": {"type": "string"}}, "required": ["x0", "y0", "x1", "y1", "reason"]}
GROUP_SCHEMA = {"type": "object", "properties": {"crops": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "is_wall": {"type": "boolean"}, "what": {"type": "string"}},
    "required": ["n", "is_wall", "what"]}}}, "required": ["crops"]}


class BudgetExceeded(llm.AIError):
    pass


@dataclass
class Budget:
    cap_usd: float = DEFAULT_CAP_USD
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""

    @property
    def estimated_usd(self) -> float:
        return (self.input_tokens * ASSUMED_RATE[0] + self.output_tokens * ASSUMED_RATE[1]) / 1_000_000

    def check(self) -> None:
        if self.estimated_usd >= self.cap_usd:
            raise BudgetExceeded(f"Estimated spend ${self.estimated_usd:.3f} reached the ${self.cap_usd:.2f} cap.")

    def add(self, usage: dict) -> None:
        self.calls += usage.get("calls", 1)
        self.input_tokens += usage.get("input_tokens") or 0
        self.output_tokens += usage.get("output_tokens") or 0
        self.model = usage.get("model") or self.model


def _png(image: Image.Image, edge: int) -> bytes:
    shown = image.copy()
    shown.thumbnail((edge, edge))
    buffer = io.BytesIO()
    shown.save(buffer, "PNG")
    return buffer.getvalue()


def _ask(budget: Budget, prompt: str, schema: dict, image: Image.Image, edge: int, tokens: int) -> dict:
    budget.check()
    data, usage = vp.ask_gemini(SYSTEM, prompt, schema, [_png(image, edge)], need=None, max_output_tokens=tokens)
    budget.add(usage)
    return data


def locate_floor_plan(image: Image.Image, budget: Budget) -> list[float]:
    """Rough pixel box of the floor plan drawing itself, without title block, notes, details or key plan."""
    data = _ask(budget, "This is a full architectural drawing sheet. Give the bounding box of the FLOOR PLAN drawing itself "
                "(the building plan with its walls), excluding the title block, notes, legends, schedules, detail drawings, "
                "key plan and dimension text outside the building. Coordinates are 0-1000 of the image width and height, "
                "top-left origin. Include the whole building plan with a small margin.", BOX_SCHEMA, image, PAGE_EDGE, 900)
    values = [data.get(k) for k in ("x0", "y0", "x1", "y1")]
    if any(type(v) not in (int, float) or not 0 <= v <= 1000 for v in values) or values[0] >= values[2] or values[1] >= values[3]:
        raise llm.AIError("Gemini returned an invalid floor plan box.")
    width, height = image.size
    return [values[0] / 1000 * width, values[1] / 1000 * height, values[2] / 1000 * width, values[3] / 1000 * height]


def judge_group(image: Image.Image, group: fw.StyleGroup, budget: Budget) -> dict:
    """Ask whether the group's close-up examples are real walls. Returns the verdict and what the model saw."""
    sample = fw.examples(group)
    sheet = fw.montage(image, sample)
    data = _ask(budget, f"The image has {len(sample)} close-up crops of a floor plan, numbered 1 to {len(sample)}. In each crop "
                "the RED line marks one detected double-line object. For each crop say whether the red line is a real "
                "building WALL or PARTITION (a continuous wall that bounds a room, corridor, stair, shaft or the building: "
                "exterior, masonry, drywall, shaft walls) or something else (toilet, sink, counter or casework, furniture, "
                "stair tread or riser, railing, door or window symbol, column, text box, dimension, hatch). Be strict: only "
                "continuous walls count. Return one item per crop.", GROUP_SCHEMA, sheet, 2400, 900)
    items = [c for c in data.get("crops", []) if isinstance(c, dict) and isinstance(c.get("is_wall"), bool)]
    share = sum(c["is_wall"] for c in items) / max(len(items), 1)
    return {"accepted": len(items) >= min(MIN_EXAMPLES, len(sample)) and share >= ACCEPT_SHARE, "share": round(share, 2),
            "what": [str(c.get("what", ""))[:40] for c in items]}


@dataclass
class FloorWalls:
    region: list[float]
    groups: list[dict] = field(default_factory=list)
    walls: list = field(default_factory=list)
    budget: Budget = field(default_factory=Budget)
    stopped_early: str | None = None


def trace_floor_walls(page: fitz.Page, image: Image.Image, dpi: float, ppf: float, budget: Budget | None = None) -> FloorWalls:
    """Floor plan region, then every wall whose style group the judge accepts. Stops cleanly at the budget cap."""
    budget = budget or Budget()
    result = FloorWalls(region=[0, 0, *image.size], budget=budget)
    try:
        result.region = locate_floor_plan(image, budget)
        groups = fw.style_groups(fw.candidate_walls(page, dpi, ppf, result.region), ppf)
        for group in groups:
            verdict = judge_group(image, group, budget)
            result.groups.append({"label": group.label, "walls": len(group.walls), "length_ft": round(group.total_ft),
                                  **verdict})
            if verdict["accepted"]:
                result.walls += group.walls
    except BudgetExceeded as exc:
        result.stopped_early = str(exc)
    result.walls = fw.main_body(fw.drop_text_frames(result.walls, fw.text_boxes(page, dpi)), ppf)
    return result
