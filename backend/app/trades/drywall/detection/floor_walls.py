"""Group the wall candidates of a vector floor plan by drawing style, so a model can judge each style once.

Every CAD export draws walls differently (pen weight, thickness, fill), so no fixed rule works on every PDF. The
geometry here only measures and groups. Deciding whether a group is real walls, or fixtures, stairs and railings,
is left to the caller (services/ai/wall_judge.py), which looks at a few close-up examples per group.

All coordinates are sheet-image pixels. `ppf` is pixels per foot.
"""

from dataclasses import dataclass, field

import fitz
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union
from shapely import STRtree

from app.services.detection import tag_walls
from app.services.detection import wall_detect as wd

MAIN_BODY_GAP_FT = 5.0  # walls further than this from the main building are separate drawings (notes, details)
TEXT_PAD_PX = 8         # a line this close to printed text is a frame around the text, not a wall
MIN_WALL_FT = 1.5       # shorter double lines are symbols, not walls
LONG_FT = 9.0           # splits one style into long runs (envelope, corridors) and short pieces (fixtures)
MIN_GROUP_WALLS = 2     # a style needs this many members, or MIN_GROUP_FT of wall, to be worth judging
MIN_GROUP_FT = 8.0
MAX_GROUPS = 18
EXAMPLES = 4            # close-up crops shown to the judge per group
TILE_PX = 440


@dataclass
class StyleGroup:
    key: tuple
    walls: list[wd.Wall] = field(default_factory=list)
    ppf: float = 1.0

    @property
    def total_ft(self) -> float:
        return sum(w.t1 - w.t0 for w in self.walls) / self.ppf

    @property
    def median_thickness_in(self) -> float:
        values = sorted(w.thickness / self.ppf * 12 for w in self.walls)
        return values[len(values) // 2]

    @property
    def label(self) -> str:
        pen, thickness, fill, length = self.key
        return f"pen {pen} / {thickness} / {fill} / {length}"


def style_key(wall: wd.Wall, ppf: float) -> tuple:
    inches = wall.thickness / ppf * 12
    return (round(wall.meta.get("stroke", 0) or 0, 1),
            "thin" if inches < 5 else "mid" if inches < 9.5 else "thick",
            "filled" if wall.meta.get("filled") else "lines",
            "long" if (wall.t1 - wall.t0) >= LONG_FT * ppf else "short")


def _centre(wall: wd.Wall):
    return LineString(wall.endpoints()).centroid


def candidate_walls(page: fitz.Page, dpi: float, ppf: float, region: list[float] | None = None) -> list[wd.Wall]:
    """Every wall-like pair of lines on the page, optionally only inside a pixel box (x0, y0, x1, y1)."""
    walls, _lines = tag_walls.detect_page_walls(page, dpi, ppf)
    area = box(*region) if region else None
    return [w for w in walls if (w.t1 - w.t0) >= MIN_WALL_FT * ppf and (area is None or area.contains(_centre(w)))]


def style_groups(walls: list[wd.Wall], ppf: float) -> list[StyleGroup]:
    """Candidates grouped by style, biggest first, small odd styles left out."""
    groups: dict[tuple, StyleGroup] = {}
    for wall in walls:
        key = style_key(wall, ppf)
        groups.setdefault(key, StyleGroup(key=key, ppf=ppf)).walls.append(wall)
    ranked = sorted(groups.values(), key=lambda g: -g.total_ft)
    kept = [g for g in ranked if len(g.walls) >= MIN_GROUP_WALLS or g.total_ft >= MIN_GROUP_FT]
    return kept[:MAX_GROUPS]


def examples(group: StyleGroup, count: int = EXAMPLES) -> list[wd.Wall]:
    """Members spread from the longest to the shortest, so the judge sees the group's range."""
    ordered = sorted(group.walls, key=lambda w: -(w.t1 - w.t0))
    picks = [ordered[round(q * (len(ordered) - 1))] for q in [i / max(count - 1, 1) for i in range(count)]]
    unique, seen = [], set()
    for wall in picks:
        if id(wall) not in seen:
            seen.add(id(wall))
            unique.append(wall)
    return unique


def montage(image: Image.Image, walls: list[wd.Wall]) -> Image.Image:
    """Close-up crops, side by side and numbered from 1, each with its wall drawn in red."""
    tiles = []
    for wall in walls:
        (ax, ay), (bx, by) = wall.endpoints()
        cx, cy = (ax + bx) / 2, (ay + by) / 2
        radius = max(260, min(520, (wall.t1 - wall.t0) * 0.75))
        tile = image.crop((int(cx - radius), int(cy - radius), int(cx + radius), int(cy + radius))).convert("RGB")
        ImageDraw.Draw(tile).line([ax - cx + radius, ay - cy + radius, bx - cx + radius, by - cy + radius],
                                  fill=(255, 0, 0), width=7)
        tiles.append(tile.resize((TILE_PX, TILE_PX)))
    sheet = Image.new("RGB", (TILE_PX * len(tiles) + 10 * (len(tiles) - 1), TILE_PX), "white")
    for index, tile in enumerate(tiles):
        sheet.paste(tile, (index * (TILE_PX + 10), 0))
        ImageDraw.Draw(sheet).text((index * (TILE_PX + 10) + 8, 6), str(index + 1), fill=(0, 0, 255))
    return sheet


def band(wall: wd.Wall) -> Polygon:
    return LineString(wall.endpoints()).buffer(max(wall.thickness, 6) / 2, cap_style=2, join_style=2)


def outline(walls: list[wd.Wall]):
    """The walls as one shape (gaps at joints closed), whose boundary is the wall outline."""
    if not walls:
        return None
    return unary_union([band(w) for w in walls]).buffer(2).buffer(-2)


def boundary(walls: list[wd.Wall], ppf: float):
    """The floor plan boundary: the hull of the accepted walls with a one-foot margin."""
    if not walls:
        return None
    return unary_union([LineString(w.endpoints()) for w in walls]).convex_hull.buffer(1.0 * ppf)


def wall_json(wall: wd.Wall, ppf: float) -> dict:
    (ax, ay), (bx, by) = wall.endpoints()
    return {"points": [[round(ax, 2), round(ay, 2)], [round(bx, 2), round(by, 2)]],
            "thickness_in": round(wall.thickness / ppf * 12, 1), "length_ft": round((wall.t1 - wall.t0) / ppf, 1),
            "style": list(style_key(wall, ppf))}



def main_body(walls: list[wd.Wall], ppf: float) -> list[wd.Wall]:
    """The walls of the main building: the largest chain of walls that lie within MAIN_BODY_GAP_FT of each other."""
    if not walls:
        return []
    lines = [LineString(w.endpoints()) for w in walls]
    chains = unary_union([line.buffer(MAIN_BODY_GAP_FT * ppf / 2) for line in lines])
    parts = list(getattr(chains, "geoms", [chains]))
    best = max(parts, key=lambda part: sum(line.length for line in lines if part.contains(line.centroid)))
    return [w for w, line in zip(walls, lines) if best.contains(line.centroid)]


def text_boxes(page: fitz.Page, dpi: float) -> list:
    matrix = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(dpi / 72, dpi / 72)
    boxes = []
    for word in page.get_text("words"):
        rect = fitz.Rect(word[:4]) * matrix
        boxes.append(box(rect.x0 - TEXT_PAD_PX, rect.y0 - TEXT_PAD_PX, rect.x1 + TEXT_PAD_PX, rect.y1 + TEXT_PAD_PX))
    return boxes


def drop_text_frames(walls: list[wd.Wall], boxes: list) -> list[wd.Wall]:
    """Remove lines that sit on printed text (boxes drawn around a label)."""
    if not boxes:
        return walls
    tree = STRtree(boxes)
    kept = []
    for wall in walls:
        centre = _centre(wall)
        if not any(boxes[i].contains(centre) for i in tree.query(centre)):
            kept.append(wall)
    return kept
