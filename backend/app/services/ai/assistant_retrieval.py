"""Evidence retrieval for the QTO Assistant: everything it may say must come from what this returns.

Every call reads the live project state (saved PDF context, the wall catalog Jev extracted, the wall marks the
app detected, and the walls the estimator traced), so new uploads and reruns are reflected at once. Text taken from the PDF is untrusted data. It is
stripped of control characters and handed over as evidence, never as instructions.
"""

import logging
import re
from collections import Counter, defaultdict
from typing import TypedDict
from unicodedata import normalize

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer

from app.core.config import settings
from app.models import PlanFile, ProjectFact, Sheet, TakeoffItem, WallInstance
from app.services.ai import wall_workflow
from app.services.ai.assistant_traced import traced_evidence
from app.services.ai.wall_pipeline_providers import tag_key
from app.services.context import store
from app.services.context.extract import CEILING_WORDS
from app.services.context.models import ContextDocument, ContextEntity, ContextPage, ContextReference, ContextText


class Evidence(TypedDict):
    id: str
    kind: str  # page_text | page_entities | wall_definition | wall_marks | traced_walls | outline
    text: str
    sheet_id: str | None
    file_id: str | None
    page_number: int | None
    sheet_number: str
    title: str
    box: list | None
    tag: str  # wall_definition: the wall tag
    uncertain: str  # wall_definition: why the definition may be wrong ("" when it is clear)
    options: list  # height candidates behind a page_entities block (kind, value, from, to, sheet, page)
    legend: str  # wall_definition: the wall type's text exactly as the app saved it


PAGE_CAP = 3000  # characters of one page's snippet
FIXED_CAP = 2400  # characters of one wall definition or marks entry
MAX_TERMS = 12
MAX_PAGES = 12
log = logging.getLogger(__name__)
HITS_PER_TERM = 200
MEANING_PAGES = 4  # pages added by meaning search alone
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
SOURCES = {"text": "the PDF text layer", "ocr": "OCR text", "jev": "Jev image reading"}
GENERIC_QUESTIONS = (
    "Give me a summary of this PDF",
    "Which wall types are defined in this project?",
    "What is on this sheet?",
    "Which sheets are floor plans?",
    "What notes does this PDF print about walls?",
)


# ---------------------------------------------------------------- text helpers


def _fold(value: str) -> str:
    return " ".join(normalize("NFKC", value or "").casefold().split())


def _clean(value: str) -> str:
    """Remove control characters and runs of blanks that PDF text exports carry."""
    text = CONTROL.sub(" ", value or "").replace("\t", " ")
    return "\n".join(re.sub(r" {2,}", " ", line).strip() for line in text.split("\n")).strip()


def _one_line(value: str, limit: int) -> str:
    return _clip(" / ".join(part for part in _clean(value).split("\n") if part), limit)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:max(0, limit - 2)]
    if " " in cut[limit // 2:]:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + " …"


def _hit_matches(text: str, term: str) -> bool:
    """A term with digits (a tag or sheet number) must stand alone: 2a must not be found inside 12a."""
    haystack, needle = _fold(text), _fold(term)
    if not needle:
        return False
    if " " not in needle and any(char.isdigit() for char in needle):
        pattern = re.escape(needle).replace(r"\-", r"(?:[-‐‑–—]|\s)*")
        return re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", haystack) is not None
    return needle in haystack


# ---------------------------------------------------------------- project state


def _plans(db: Session, project_id: str) -> list[PlanFile]:
    return db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None)).order_by(PlanFile.created_at, PlanFile.id).all()


def drawing_sources(db: Session, project_id: str) -> list[dict]:
    """Actual, active project drawings for clarification choices and explicit page selections."""
    plans = {plan.id: plan for plan in _plans(db, project_id)}
    if not plans:
        return []
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None),
                                    Sheet.file_id.in_(plans)).order_by(Sheet.file_id, Sheet.page_index, Sheet.id).all()
    return [{"sheet_id": sheet.id, "file_id": sheet.file_id, "number": sheet.number or "",
             "title": sheet.title or "", "page": sheet.page_index + 1, "filename": plans[sheet.file_id].filename,
             "label": f"{sheet.number or 'Drawing'} · page {sheet.page_index + 1} · {plans[sheet.file_id].filename}"}
            for sheet in sheets]


class _Sheets:
    """The project's sheets in reading order, with the lookups the retrieval needs."""

    def __init__(self, db: Session, project_id: str, plans: list[PlanFile]):
        order = {plan.id: index for index, plan in enumerate(plans)}
        rows = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None),
                                      Sheet.file_id.in_(order)).all()
        self.rows = sorted(rows, key=lambda sheet: (order.get(sheet.file_id, len(order)), sheet.page_index, sheet.id))
        self.rank = {sheet.id: index for index, sheet in enumerate(self.rows)}
        self.by_id = {sheet.id: sheet for sheet in self.rows}
        self.by_page = {(sheet.file_id, sheet.page_index + 1): sheet for sheet in self.rows}
        self.filenames = {plan.id: plan.filename for plan in plans}
        # A printed drawing title ("SECOND FLOOR CONSTRUCTION PLAN") names a floor better than a title-block label.
        self.plan_title: dict[str, str] = {}
        if self.by_id:
            from app.models import WallPage

            for page in db.query(WallPage).filter(WallPage.sheet_id.in_(list(self.by_id))).all():
                titles = ((page.classification or {}).get("evidence") or {}).get("plan_title") or []
                if titles and isinstance(titles[0], str) and titles[0].strip():
                    self.plan_title[page.sheet_id] = titles[0].strip()

    def title_of(self, sheet: Sheet) -> str:
        printed, drawn = sheet.title or "", self.plan_title.get(sheet.id)
        # A sheet that prints several plans (zoning diagrams) must keep its own title-block name, not the first plan.
        if drawn and not re.search(r"(?<![A-Za-z])plans?(?![A-Za-z])", printed, re.I):
            return drawn
        return printed or drawn or ""


def _sheet_label(number: str, title: str, page_number: int | None) -> str:
    number, title = (number or "").strip(), (title or "").strip()
    page = f"page {page_number}" if page_number else ""
    detail = ", ".join(part for part in (title, page) if part)
    if number:
        return f"{number} ({detail})" if detail else number
    return f"{page} ({title})" if title and page else (page or title or "an unnamed sheet")


def _catalog(db: Session, project_id: str, anchor: Sheet | None, sheets: _Sheets | None = None) -> list[dict]:
    """The project's wall tag definitions. The open sheet's PDF is preferred when a tag is defined twice."""
    anchor = anchor or (sheets.rows[0] if sheets and sheets.rows else None)
    if anchor is None:
        anchor = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.page_index, Sheet.id).first()
    return wall_workflow.catalog(db, anchor) if anchor is not None else []


def known_tags(db: Session, project_id: str) -> list[str]:
    """Wall tags in the project catalog, used to repair a misspelled tag in a question."""
    seen, result = set(), []
    for entry in _catalog(db, project_id, None):
        key = tag_key(entry["tag"])
        if key and key not in seen:
            seen.add(key)
            result.append(entry["tag"])
    return result


def _effective_tag(wall: WallInstance) -> str:
    chosen = wall.review_type or wall.wall_type or {}
    return str(chosen.get("tag") or (wall.detection or {}).get("tag") or "").strip()


def _marks(db: Session, project_id: str) -> list[tuple[WallInstance, Sheet]]:
    """Detected marks that carry a tag and have not been removed by the estimator."""
    rows = (db.query(WallInstance, Sheet).join(Sheet, Sheet.id == WallInstance.sheet_id)
            .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), WallInstance.review_status != "removed").all())
    return [(wall, sheet) for wall, sheet in rows if _effective_tag(wall)]


def _ready_pages(context: Session, plans: list[PlanFile]) -> int:
    return sum(row["ready_pages"] for row in store.document_summaries(context, [plan.id for plan in plans]))


def project_context_status(db: Session, project_id: str, *, context: Session | None = None) -> dict:
    """Whether saved context can answer questions yet, and how much of the project's PDFs it covers."""
    plans = _plans(db, project_id)
    status = {"available": False, "documents": len(plans), "pages_ready": 0,
              "pages_total": sum(plan.page_count or 0 for plan in plans)}
    if not plans:
        return status
    try:
        if context is not None:
            ready = _ready_pages(context, plans)
        else:
            from app.core.context_db import ContextSessionLocal, init_context_database

            if not settings.context_database_url or not init_context_database():
                return status
            with ContextSessionLocal() as session:
                ready = _ready_pages(session, plans)
    except SQLAlchemyError:
        return status
    status["pages_ready"], status["available"] = ready, ready > 0
    return status


# ---------------------------------------------------------------- wall evidence


def _wanted_tags(tags: list[str], catalog: list[dict]) -> list[tuple[str, str]]:
    by_key = {tag_key(entry["tag"]): entry["tag"] for entry in catalog}
    seen, result = set(), []
    for tag in tags or []:
        key = tag_key(_clean(str(tag)))
        if key and key not in seen:
            seen.add(key)
            result.append((by_key.get(key, str(tag).strip()), key))
    return result


SPEC_WORDS = re.compile(r"\b(?:RATED|GWB|GYPSUM|GYP|CMU|CONCRETE|STUDS?|LAYERS?|BOARD|INSULATION|FIRE)\b", re.I)
MAX_DEFINITION_SOURCES = 3


def _ranked_sources(entry: dict) -> list[dict]:
    """The best few places a tag is defined, so a printed legend is not hidden behind a detail callout."""
    sources = [{**entry, **source} for source in (entry.get("sources") or [entry])]
    # A legend row is the definition. Other text that merely mentions the tag ("refer to wall type #2a") belongs to
    # another wall type, and must not be read as this tag's own definition.
    if any(source.get("legend_row") for source in sources):
        sources = [source for source in sources if source.get("legend_row") is not False]

    def score(source: dict) -> tuple:
        text = " ".join(str(source.get(field) or "") for field in ("description", "material", "thickness", "assembly"))
        specified = bool(source.get("material") or source.get("thickness") or source.get("assembly"))
        return (not source.get("requires_review"), len(SPEC_WORDS.findall(text)) + 3 * specified,
                len(text), source.get("confidence") or 0)

    ranked, seen = [], set()
    for source in sorted(sources, key=score, reverse=True):
        key = (source.get("sheet_id"), _one_line(source.get("description") or "", 200))
        if key not in seen:
            seen.add(key)
            ranked.append(source)
    return ranked[:MAX_DEFINITION_SOURCES]


CALLOUT_CAP = 700  # characters of the callouts read from a wall type's own drawing
SCALE_WORD = re.compile(r"(?<![A-Za-z])SCALE(?![A-Za-z])", re.I)


def _drawing_callouts(context: Session | None, entry: dict) -> str:
    """The material callouts of a wall type that is defined by a drawing title ("3B = 2 HR RATED WALL" with its scale
    under it) rather than by a legend row: the notes printed in that drawing, above its title and between the titles
    beside it. Empty when the type is not defined that way or nothing there names a material."""
    lines = (entry.get("evidence") or {}).get("lines") or []
    title = lines[0].get("box") if lines and isinstance(lines[0], dict) else None
    if context is None or not title or not entry.get("sheet_id"):
        return ""
    try:
        rows = [(_clean(text), box) for text, box in context.execute(select(ContextText.text, ContextText.box).where(
            ContextText.page_id == entry["sheet_id"], ContextText.kind.notin_(("word", "table_row")))) if box]
    except SQLAlchemyError:
        return ""
    tall = max(title[3] - title[1], 1)
    scales = [box for text, box in rows if SCALE_WORD.search(text)]

    def has_scale_under(box) -> bool:
        return any(box[1] < s[1] <= box[3] + tall and s[0] < box[2] and s[2] > box[0] for s in scales)

    if not has_scale_under(title):
        return ""
    # The other drawing titles on the same row bound this drawing's column.
    mates = sorted(box[0] for text, box in rows if abs(box[1] - title[1]) <= tall / 2 and abs(box[0] - title[0]) > tall
                   and not SCALE_WORD.search(text) and has_scale_under(box))
    left = title[0] - tall
    after = [x for x in mates if x > title[0]]
    before = [x for x in mates if x < title[0]]
    width = (title[0] - before[-1]) if before else 2 * (title[2] - title[0])
    right = (after[0] if after else title[0] + width) - tall
    # The drawing above in the same column ends where this one starts: at its scale line or its title (text as large
    # as this title).
    above = [box for text, box in rows if box[3] < title[1] - tall and box[0] < right and box[2] > left
             and (SCALE_WORD.search(text) or (box[3] - box[1] >= 0.65 * tall and box[2] - box[0] > box[3] - box[1]))]
    top = max((box[3] for box in above), default=title[1] - 25 * tall)
    inside = sorted(((box[1], box[0], text) for text, box in rows
                     if top < box[1] < title[1] - tall / 2 and left <= (box[0] + box[2]) / 2 <= right
                     and re.search(r"[A-Za-z]{3}", text) and not SCALE_WORD.search(text)))
    found = " / ".join(" ".join(text.split()) for _, _, text in inside)
    return _clip(found, CALLOUT_CAP) if SPEC_WORDS.search(found) else ""


def _definition_evidence(entry: dict, sheets: _Sheets, context: Session | None = None) -> dict:
    source = sheets.by_id.get(entry.get("sheet_id") or "")
    number = source.number if source else ""
    title = sheets.title_of(source) if source else ""
    page = entry.get("page_number") or (source.page_index + 1 if source else None)
    description = " ".join(_clean(str(entry.get("description") or "")).split())
    parts = [f"Wall type {entry['tag']} is defined on sheet {_sheet_label(number, title, page)}.",
             f"Printed description: \"{description}\"."]
    details = [f"{label}: {_one_line(str(entry[field]), 200)}" for label, field in
               (("Material", "material"), ("Thickness", "thickness"), ("Assembly", "assembly")) if entry.get(field)]
    callouts = "" if details else _drawing_callouts(context, entry)
    if details:
        parts.append(". ".join(details) + ".")
    elif callouts:
        parts.append("The wall type list itself gives no material. The drawing of this wall type on the same sheet prints "
                     f"these callouts (read from the page around its title): \"{callouts}\".")
    else:
        parts.append("The saved wall type text gives no material, thickness or assembly. They may still be drawn on the "
                     "sheet: check it before saying they are not printed.")
    if entry.get("category") and "not printed" not in str(entry["category"]):
        parts.append(f"Kind of wall: {entry['category']} (judged only from the materials printed with the tag).")
    # Takeoff face defaults are interpretations, not printed PDF evidence. In particular, a computed Side B
    # must not become a citation claiming the PDF maps the wet face to Side B or repeats its base layer.
    parts.append("It is treated as a wall type because the drawing prints it as a wall or partition type in a legend, "
                 "schedule or type list.")
    uncertain = []
    if callouts:
        uncertain.append("its materials were read from the callouts drawn around its title, not from a legend row")
    if entry.get("requires_review"):
        uncertain.append("its specification was not clearly printed next to the tag")
        parts.append("This definition is flagged for review because its specification was not clearly printed next to the tag.")
    if entry.get("conflicting_sources"):
        uncertain.append("the printed sources disagree about material, thickness or assembly")
        parts.append("The sources for this tag disagree about material, thickness or assembly.")
    lines = (entry.get("evidence") or {}).get("lines") or []
    box = lines[0].get("box") if lines and isinstance(lines[0], dict) else None
    return {"kind": "wall_definition", "text": _clip(" ".join(parts), FIXED_CAP), "sheet_id": entry.get("sheet_id"),
            "file_id": entry.get("file_id"), "page_number": page, "sheet_number": number or "",
            "title": title or "", "box": box, "tag": entry["tag"], "uncertain": "; ".join(uncertain),
            "legend": _one_line(entry.get("description") or "", 400)}


def _marks_evidence(display: str, key: str, marks: list[tuple[WallInstance, Sheet]], current: Sheet | None,
                    sheets: _Sheets) -> dict | None:
    mine = [(wall, sheet) for wall, sheet in marks if tag_key(_effective_tag(wall)) == key]
    if not mine:
        return None
    per_sheet: dict[str, list[WallInstance]] = defaultdict(list)
    for wall, sheet in mine:
        per_sheet[sheet.id].append(wall)
    ordered = sorted(per_sheet, key=lambda sheet_id: sheets.rank.get(sheet_id, 0))

    def label(sheet_id: str) -> str:
        sheet = sheets.by_id[sheet_id]
        return _sheet_label(sheet.number, sheets.title_of(sheet), sheet.page_index + 1)

    def times(count: int) -> str:
        return "once" if count == 1 else f"{count} times"

    listed = [f"{times(len(per_sheet[sheet_id]))} on sheet {label(sheet_id)}" for sheet_id in ordered[:5]]
    if len(ordered) > 5:
        listed.append(f"on {len(ordered) - 5} other sheets")
    total = len(mine)
    parts = [f"Tag {display} is marked " + (" and ".join(listed) if len(listed) < 3 else
                                           ", ".join(listed[:-1]) + " and " + listed[-1])
             + f"; {times(total)} in total across the project. These are the marks detected by this app, and each "
             "one sits on a printed callout of the tag on a plan."]
    if current is not None and current.id in per_sheet:
        parts.append(f"On the sheet that is open now it is marked {times(len(per_sheet[current.id]))}.")
    parts.append("Per sheet: " + "; ".join(
        f"{label(sheet_id)}: {len(per_sheet[sheet_id])} marks" for sheet_id in ordered[:40]) + ".")
    sources, flagged, kept = Counter(), 0, 0
    for wall, _ in mine:
        latest = (wall.detection or {}).get("rescan_evidence") or wall.detection or {}
        evidence = latest.get("evidence") or {}
        sources[SOURCES.get(evidence.get("source"), "an unknown source")] += 1
        flagged += bool(latest.get("requires_review"))
        kept += wall.review_status == "kept"
    parts.append("The tag was found by " + ", ".join(f"{count} from {name}" for name, count in sources.most_common())
                 + f". {flagged} of the marks are flagged for review and {kept} are kept by the estimator.")
    primary = current.id if current is not None and current.id in per_sheet else max(
        ordered, key=lambda sheet_id: len(per_sheet[sheet_id]))
    sheet = sheets.by_id[primary]
    box = (per_sheet[primary][0].detection or {}).get("detection_box")
    return {"kind": "wall_marks", "tag": display, "text": _clip(" ".join(parts), FIXED_CAP), "sheet_id": sheet.id,
            "file_id": sheet.file_id, "page_number": sheet.page_index + 1, "sheet_number": sheet.number or "",
            "title": sheets.title_of(sheet), "box": list(box) if isinstance(box, (list, tuple)) else None}


# ---------------------------------------------------------------- page text evidence


def _context_page(context: Session, sheet: Sheet) -> ContextPage | None:
    return context.scalar(select(ContextPage).options(defer(ContextPage.full_text)).where(
        ContextPage.document_id == sheet.file_id, ContextPage.page_number == sheet.page_index + 1))


def _search(context: Session, plan_ids: list[str], terms: list[str]) -> dict[str, dict]:
    """Group search hits by page: {page_id: {"page": ..., "terms": set, "hits": [...]}}."""
    pages: dict[str, dict] = {}
    for term in terms:
        for hit in store.search_document(context, plan_ids, term, limit=HITS_PER_TERM):
            if not _hit_matches(hit["text"], term):
                continue
            page = pages.setdefault(hit["page_id"], {"page": hit, "terms": set(), "hits": {}})
            page["terms"].add(_fold(term))
            page["hits"].setdefault(hit["id"], hit)
    return pages


# Words that sit on almost every sheet or only frame the question: finding one of them does not mean the documents
# have what was asked.
GENERIC_WORDS = frozenset(
    "the and for with what which where when how many much this that these those are was were has have does did can you "
    "your tell about give show please from into than then their its all any there here use used using need needed "
    "shown say says mention mentioned print printed find found list wall walls project drawing drawings sheet sheets "
    "page pages plan plans pdf document documents type types note notes kya hai hain batao btao mujhe".split())


def _specific_words(terms: list[str]) -> list[str]:
    """The single words that carry the question, from its terms and phrases, with a plural "s" taken off so that the
    substring search finds both forms."""
    words: list[str] = []
    for term in terms:
        for word in re.findall(r"[a-z0-9][a-z0-9\-./]*", _fold(term)):
            word = word.strip(".-/")
            if len(word) < 3 or word in GENERIC_WORDS:
                continue
            if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                word = word[:-1]
            if word not in words:
                words.append(word)
    return words[:MAX_TERMS]


def _widen_search(context: Session, plan_ids: list[str], found: dict[str, dict], words: list[str]) -> bool:
    """When no term matched anything that carries the question (a phrase printed in other words, a plural), search the
    text and table rows of every saved page word by word, adding the pages to `found`. False: none of the words is
    printed anywhere."""
    if any(word in term for page in found.values() for term in page["terms"] for word in words):
        return True
    wider = _search(context, plan_ids, words)
    for page_id, page in wider.items():
        entry = found.setdefault(page_id, {"page": page["page"], "terms": set(), "hits": {}})
        entry["terms"] |= page["terms"]
        entry["hits"].update(page["hits"])
    return bool(wider)


NEAR_INCHES = 1.0   # printed text within this distance of a match usually labels the same thing
NEAR_PER_HIT = 6


def _nearby_positions(context: Session, page_id: str, hits: list[dict], has_lines: bool) -> set[int]:
    """Reading-order neighbors miss labels that CAD exports write elsewhere in the file; use where the text sits."""
    boxed = [hit for hit in hits if hit.get("box")]
    if not boxed:
        return set()
    dpi = context.scalar(select(ContextPage.dpi).where(ContextPage.id == page_id)) or 72
    radius = NEAR_INCHES * dpi
    query = select(ContextText.position, ContextText.box).where(ContextText.page_id == page_id,
                                                                ContextText.box.is_not(None))
    if has_lines:
        query = query.where(ContextText.kind.notin_(("word", "table_row")))
    candidates = [(position, box) for position, box in context.execute(query) if isinstance(box, list) and len(box) == 4]
    near: set[int] = set()
    for hit in boxed:
        hx, hy = (hit["box"][0] + hit["box"][2]) / 2, (hit["box"][1] + hit["box"][3]) / 2
        ranked = sorted(((abs((box[0] + box[2]) / 2 - hx) ** 2 + abs((box[1] + box[3]) / 2 - hy) ** 2, position)
                         for position, box in candidates), key=lambda item: item[0])
        near.update(position for distance, position in ranked[:NEAR_PER_HIT + 1] if distance <= radius ** 2)
    return near


def _snippet(context: Session, page_id: str, hits: list[dict], cap: int) -> tuple[str, list | None]:
    """The matching lines plus their neighbors in reading order, with gaps marked, and the best match's box."""
    has_lines = context.scalar(select(ContextText.id).where(ContextText.page_id == page_id,
                                                             ContextText.kind != "word").limit(1)) is not None
    usable = [hit for hit in hits if not (has_lines and hit.get("kind") == "word")]
    usable.sort(key=lambda hit: hit["position"])
    wanted = set()
    for index, hit in enumerate(usable[:40]):
        reach = 2 if index < 6 else 1
        wanted.update(range(hit["position"] - reach, hit["position"] + reach + 1))
    wanted.update(_nearby_positions(context, page_id, usable[:6], has_lines))
    query = select(ContextText).where(ContextText.page_id == page_id, ContextText.position.in_(sorted(wanted)))
    if has_lines:
        query = query.where(ContextText.kind != "word")
    rows = context.scalars(query.order_by(ContextText.position)).all()
    lines, previous, size = [], None, 0
    for row in rows:
        text = _clean(row.text)
        if not text:
            continue
        piece = ("… " if previous is not None and row.position > previous + 1 else "") + text.replace("\n", " ")
        if size + len(piece) > cap:
            lines.append("…")
            break
        lines.append(piece)
        size += len(piece) + 1
        previous = row.position
    box = next((hit.get("box") for hit in usable if hit.get("box")), None)
    return "\n".join(lines), (list(box) if isinstance(box, (list, tuple)) else None)


def _page_scores(found: dict[str, dict], terms: list[str], current_page: str | None) -> list[tuple[float, str]]:
    folded = [_fold(term) for term in terms]
    scores = []
    for page_id, page in found.items():
        hit = page["page"]
        label = _fold(f"{hit.get('sheet_number') or ''} {hit.get('title') or ''}")
        title_match = any(term and term in label for term in folded)
        score = len(page["terms"]) * 10 + min(len(page["hits"]), 20) * 0.1 + (3 if title_match else 0)
        score += 5 if page_id == current_page else 0
        scores.append((score, page_id))
    return sorted(scores, key=lambda item: (-item[0], found[item[1]]["page"]["document_id"],
                                            found[item[1]]["page"]["page_number"]))


def _page_header(sheet_number: str, title: str, page_number: int, filename: str) -> str:
    return " · ".join(part for part in (f"Sheet {sheet_number}" if sheet_number else "Sheet", title or None,
                                        f"page {page_number}", filename or None) if part)


# ---------------------------------------------------------------- structured page evidence

ORDINALS = {"first": 1, "1st": 1, "ground": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
            "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8,
            "ninth": 9, "9th": 9, "tenth": 10, "10th": 10}
ENTITY_TOPICS = (
    (re.compile(r"\b(?:heights?|high|tall|elevations?|elev|ceilings?|clg|aff|a\.f\.f|levels?)\b", re.I), ("height", "elevation")),
    (re.compile(r"\b(?:thick\w*|width|dimensions?|sizes?|length|spacing|depth)\b", re.I), ("dimension",)),
    (re.compile(r"\b(?:fire|rated|rating|ratings|hours?|hrs?)\b", re.I), ("fire_rating",)),
    (re.compile(r"\bscales?\b", re.I), ("scale",)),
    (re.compile(r"\b(?:materials?|gypsum|gwb|board|cmu|concrete|studs?|insulation|layers?)\b", re.I), ("material",)),
)
TABLE_WORDS = re.compile(r"\b(?:schedules?|tables?|legends?|index|rows?|columns?)\b", re.I)
MAX_STRUCTURED_PAGES = 5
MAX_ENTITY_LINES = 30
STRUCTURED_SHARE = 0.4  # of the page-evidence budget


FLOOR_RANGE = re.compile(rf"(?<![a-z0-9])({'|'.join(ORDINALS)})\s*(?:thru|through|-|–)\s*({'|'.join(ORDINALS)})(?![a-z0-9])")


def _floor_key(value: str) -> set[int]:
    """Floor numbers a title or question names: first / 1st / level 1 / floor 01 all mean 1."""
    text, found = _fold(value), set()
    for first, last in FLOOR_RANGE.findall(text):  # "second thru fourth floor" is floors 2, 3 and 4
        found.update(range(ORDINALS[first], ORDINALS[last] + 1))
    for word, number in ORDINALS.items():
        if re.search(rf"(?<![a-z0-9]){word}(?![a-z0-9])", text):
            found.add(number)
    found.update(int(n) for n in re.findall(r"(?:level|floor|lvl|l)\s*0*(\d{1,2})(?!\d)", text))
    return found


def _title_pages(context: Session, plans: list[PlanFile], sheets: "_Sheets", terms: list[str]) -> list[ContextPage]:
    """Pages whose printed title or sheet number the question names ("first floor plan", "A-102")."""
    wanted = [_fold(term) for term in terms if len(_fold(term)) >= 3]
    if not wanted:
        return []
    pages = context.scalars(select(ContextPage).options(defer(ContextPage.full_text)).where(
        ContextPage.document_id.in_([plan.id for plan in plans])).order_by(ContextPage.document_id,
                                                                           ContextPage.page_number)).all()
    matched = []
    for page in pages:
        title = _fold(f"{page.sheet_number or ''} {page.title or ''} {sheets.plan_title.get(page.id, '')}")
        for term in wanted:
            floors, page_floors = _floor_key(term), _floor_key(title)
            by_floor = bool(floors) and floors <= page_floors and ("plan" not in term or "plan" in title)
            by_text = term in title and (" " in term or any(char.isdigit() for char in term))
            if by_floor or by_text:
                matched.append(page)
                break
    return matched


def _entity_lines(context: Session, page_id: str, kinds: tuple[str, ...]) -> list[str]:
    rows = context.execute(
        select(ContextEntity.kind, ContextEntity.value, ContextEntity.details, ContextText.text)
        .outerjoin(ContextText, ContextText.id == ContextEntity.text_id)
        .where(ContextEntity.page_id == page_id, ContextEntity.kind.in_(kinds))
        .order_by(ContextEntity.kind, ContextText.position))
    lines, seen = [], set()
    for kind, value, details, text in rows:
        source = _one_line((details or {}).get("line") or text or "", 160)
        key = (kind, _fold(value), _fold(source))
        if key not in seen:
            seen.add(key)
            lines.append(f"{kind.replace('_', ' ')} {_one_line(value, 60)}" + (f" — printed as: \"{source}\"" if source else ""))
    return lines[:MAX_ENTITY_LINES]


HEIGHT_KINDS = {"floor_height": "floor_to_floor", "floor_dimension": "other_vertical", "ceiling_height": "ceiling_note",
                "clear_height": "clear_height", "labeled_height": "labeled", "computed_height": "computed"}


# Words that make a dimension about the building or the site, not about one floor or wall.
NOT_A_STOREY = re.compile(r"(?<![a-z])(?:bulkhead|parapet|overall|total\s+height|building\s+height|height\s+of\s+(?:the\s+)?"
                          r"building|zoning|property\s+line|lot\s+line|max(?:imum|\.)?\s+(?:building\s+)?height)(?![a-z])")
NOT_A_ROOM = re.compile(r"(?<![a-z])(?:building|property|adjacent|neighbou?r\w*|street|sidewalk|yard|grade)(?![a-z])")
MIN_STOREY_FT, MAX_STOREY_FT = 7.0, 40.0
HEIGHT_SLACK_FT = 0.25  # a height inside a storey may exceed the printed floor-to-floor by this much (rounding)


def _level_rank(label: str) -> int | None:
    """Where a level mark stands in the building (cellar 0, first floor 1, roof 100); None when it cannot be told."""
    text = _fold(label)
    if re.search(r"(?<![a-z])(?:sub[\s-]?cellar|sub[\s-]?basement)(?![a-z])", text):
        return -1
    if re.search(r"(?<![a-z])(?:cellar|basement)(?![a-z])", text):
        return 0
    if "roof" in text:
        return 100
    numbers = _floor_key(text)
    return min(numbers) if len(numbers) == 1 else None


def _implausible(option: dict) -> bool:
    """A dimension that cannot be the height of a floor or a wall: it runs to a bulkhead or parapet line, spans more
    than one floor or runs downwards, is the height of the whole building, or is a mounting height and no ceiling."""
    kind = option["kind"]
    if NOT_A_STOREY.search(_fold(f"{option.get('line', '')} {option.get('label', '')}")):
        return True
    if kind == "ceiling_note":
        return not CEILING_WORDS.search(option.get("line") or "")  # "9'-0\" A.F.F." alone is where a thing is mounted
    if kind not in ("floor_to_floor", "other_vertical", "clear_height"):
        return False
    start, end = option.get("from") or "", option.get("to") or ""
    if NOT_A_STOREY.search(_fold(f"{start} {end}")) or NOT_A_ROOM.search(_fold(option.get("room") or "")):
        return True
    low, high = _level_rank(start), _level_rank(end)
    if low is not None and high is not None and not (high > low and (high - low == 1 or high == 100)):
        return True
    if kind == "floor_to_floor":
        value = _feet(option["value"])
        return value is not None and not MIN_STOREY_FT <= value <= MAX_STOREY_FT
    return False


def storey_heights(options: list[dict]) -> tuple[list[dict], dict[tuple, float]]:
    """The options that fit the storeys the drawings agree on, and those storeys {(from, to): feet}.

    A floor-to-floor value printed once that is far from what several sheets print for the same two floors is dropped,
    and so is a clear or other height taller than the storey it is drawn in."""
    sheets: dict[tuple, set] = defaultdict(set)
    for option in options:
        value = _feet(option["value"])
        if option["kind"] == "floor_to_floor" and value is not None:
            sheets[(_fold(option["from"]), _fold(option["to"]), round(value, 3))].add(option["sheet"] or option["page"])
    storeys: dict[tuple, float] = {}
    support: dict[tuple, int] = {}
    for (start, end, value), where in sorted(sheets.items(), key=lambda item: (-len(item[1]), item[0][2])):
        storeys.setdefault((start, end), value)
        support.setdefault((start, end), len(where))
    tallest = max(storeys.values(), default=None)
    by_start = {start: value for (start, _), value in storeys.items()}
    kept = []
    for option in options:
        value = _feet(option["value"])
        if value is not None and option["kind"] == "floor_to_floor":
            pair = (_fold(option["from"]), _fold(option["to"]))
            best = storeys.get(pair)
            fewer = len(sheets[(*pair, round(value, 3))]) < support.get(pair, 0)
            if best and fewer and support[pair] >= 2 and not best / 1.5 < value < best * 1.5:
                continue
        elif value is not None and option["kind"] in ("clear_height", "other_vertical"):
            limit = by_start.get(_fold(option["from"]), tallest)
            if limit is not None and value > limit + HEIGHT_SLACK_FT:
                continue
        kept.append(option)
    return kept, storeys


def document_options(context: Session, plan_ids: list[str]) -> tuple[list[dict], int]:
    """Every height candidate of the project's saved pages, and how many were left out as impossible."""
    page_ids = context.scalars(select(ContextEntity.page_id).join(ContextPage, ContextPage.id == ContextEntity.page_id)
                               .where(ContextPage.document_id.in_(plan_ids), ContextEntity.kind.in_(tuple(HEIGHT_KINDS)))
                               .distinct()).all()
    pages = context.scalars(select(ContextPage).options(defer(ContextPage.full_text))
                            .where(ContextPage.id.in_(page_ids))).all()
    entities = defaultdict(list)
    for row in context.execute(select(ContextEntity.page_id, ContextEntity.kind, ContextEntity.value,
                                      ContextEntity.details, ContextEntity.box)
                               .where(ContextEntity.page_id.in_(page_ids),
                                      ContextEntity.kind.in_(tuple(HEIGHT_KINDS)))):
        entities[row.page_id].append(row)
    options, dropped = [], 0
    for page in sorted(pages, key=lambda page: (page.document_id, page.page_number)):
        found = _height_rows(entities[page.id], page.sheet_number or "", page.page_number)
        good = [option for option in found if not _implausible(option)]
        dropped += len(found) - len(good)
        options += good
    kept, _ = storey_heights(options)
    return kept, dropped + len(options) - len(kept)


def _height_options(context: Session, page_id: str, sheet_number: str, page_number: int, *,
                    keep_all: bool = False) -> list[dict]:
    """Every height candidate this page prints, bottom of the building first. A floor has two kinds of height
    (floor to floor, and floor to ceiling) and a drawing rarely says which dimension is which, so all are kept."""
    rows = context.execute(select(ContextEntity.kind, ContextEntity.value, ContextEntity.details, ContextEntity.box)
                           .where(ContextEntity.page_id == page_id, ContextEntity.kind.in_(tuple(HEIGHT_KINDS)))).all()
    options = _height_rows(rows, sheet_number, page_number)
    return options if keep_all else [option for option in options if not _implausible(option)]


def _height_rows(rows, sheet_number: str, page_number: int) -> list[dict]:
    ordered = sorted(rows, key=lambda row: (-((row.box or [0, 0, 0, 0])[1]), row.kind))
    return [{"kind": HEIGHT_KINDS[row.kind], "value": row.value, "from": (row.details or {}).get("from_level", ""),
             "to": (row.details or {}).get("to_level", ""), "line": (row.details or {}).get("line", ""),
             "room": (row.details or {}).get("room", ""), "label": (row.details or {}).get("label", ""),
             "sheet": sheet_number, "page": page_number} for row in ordered]


def _option_line(option: dict) -> str:
    if option["kind"] == "labeled":
        return f"{option['label'] or 'height'} (as printed: {_one_line(option['line'], 120)}): {_one_line(option['value'], 40)}"
    if option["kind"] == "computed":
        return (f"{option['label'] or 'height'} {_one_line(option['value'], 40)}, worked out by the system by subtracting the "
                f"two printed levels ({_one_line(option['line'], 160)}); the drawing does not print this height itself, "
                f"so check it on the drawing")
    if option["kind"] == "floor_to_floor":
        return f"floor-to-floor height from {option['from']} to {option['to']}: {_one_line(option['value'], 40)}"
    if option["kind"] == "other_vertical":
        return (f"other vertical dimension between {option['from']} and {option['to']} "
                f"(may be the ceiling height, not confirmed): {_one_line(option['value'], 40)}")
    if option["kind"] == "clear_height":
        where = f" at {option['room']}" if option.get("room") else ""
        return (f"clear height inside the section between {option['from']} and {option['to']}{where}: "
                f"{_one_line(option['value'], 40)} ({option.get('role') or 'deck'} height)")
    return f"ceiling height note: {_one_line(option['value'], 40)} — printed as: \"{_one_line(option['line'], 160)}\""


def _section_links(context: Session, page_ids: list[str]) -> dict[str, list[tuple[str, str]]]:
    """Sections and details a plan points at: {target page id: [(source page id, "1/A-301"), ...]}."""
    if not page_ids:
        return {}
    rows = context.execute(select(ContextReference.target_page_id, ContextReference.source_page_id,
                                  ContextReference.label)
                           .where(ContextReference.source_page_id.in_(page_ids),
                                  ContextReference.kind == "section_reference",
                                  ContextReference.target_page_id.is_not(None))
                           .order_by(ContextReference.label))
    links: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for target, source, label in rows:
        if (source, label or "") not in links[target]:
            links[target].append((source, label or ""))
    return links


def _table_lines(context: Session, page_id: str, limit: int = 60) -> list[str]:
    rows = context.scalars(select(ContextText).where(ContextText.page_id == page_id, ContextText.kind == "table_row")
                           .order_by(ContextText.block_index, ContextText.line_index).limit(limit)).all()
    return [f"table {row.block_index} row {row.line_index + 1}: {_one_line(row.text, 220)}" for row in rows]


def _topics(terms: list[str]) -> tuple[tuple[str, ...], bool]:
    joined = " ".join(terms)
    kinds: list[str] = []
    for pattern, wanted in ENTITY_TOPICS:
        if pattern.search(joined):
            kinds.extend(kind for kind in wanted if kind not in kinds)
    return tuple(kinds), bool(TABLE_WORDS.search(joined))


def _structured_evidence(context: Session, plans: list[PlanFile], sheets: "_Sheets", terms: list[str],
                         page_ids: list[str], budget: int) -> list[dict]:
    """What the page itself says about the asked quantity, with the sheet and page it was read from.

    Heights, elevations, dimensions, fire ratings and table rows are saved as entities tied to the printed line they
    came from, so an answer can name the sheet, the page and the exact words.
    """
    kinds, wants_tables = _topics(terms)
    title_matches = _title_pages(context, plans, sheets, terms)
    wants_height = bool({"height", "elevation"} & set(kinds))
    # A floor plan prints no heights: its section cuts name the sheets that do. Follow them from the plan.
    links = _section_links(context, [page.id for page in title_matches]) if wants_height else {}
    if wants_height and not links:
        # No plan was named: use the sheets that carry floor-to-floor heights.
        counts = context.execute(
            select(ContextEntity.page_id, func.count(ContextEntity.id)).join(ContextPage, ContextPage.id == ContextEntity.page_id)
            .where(ContextEntity.kind == "floor_height", ContextPage.document_id.in_([plan.id for plan in plans]))
            .group_by(ContextEntity.page_id).order_by(func.count(ContextEntity.id).desc()).limit(2)).all()
        links = {page_id: [] for page_id, _ in counts}
    pointing = {source for pairs in links.values() for source, _ in pairs}
    ids = list(dict.fromkeys([*links,*[page.id for page in title_matches], *page_ids]))[:MAX_STRUCTURED_PAGES + len(links)]
    if not ids or not (kinds or wants_tables or title_matches):
        return []
    pages = {page.id: page for page in context.scalars(select(ContextPage).options(defer(ContextPage.full_text))
                                                      .where(ContextPage.id.in_(ids))).all()}
    items, left = [], budget
    for page_id in ids:
        page = pages.get(page_id)
        if page is None or left < 200:
            continue
        options = _height_options(context, page_id, page.sheet_number or "", page.page_number) if wants_height else []
        _name_clear_heights(options)
        measured = {option["from"] for option in options if option["kind"] == "clear_height"}
        options = [option for option in options if not (option["kind"] == "other_vertical" and option["from"] in measured)]
        floors = [_option_line(option) for option in options]
        lines = list(floors)
        if kinds and not floors and page_id not in pointing:  # a plan that points at sections prints no heights itself
            lines += _entity_lines(context, page_id, kinds)
        if wants_tables or (kinds and not lines):
            lines += _table_lines(context, page_id)
        if not lines and page_id not in {p.id for p in title_matches}:
            continue
        scale = ((page.scale or {}).get("label") or "").strip()
        head = _page_header(page.sheet_number or "", _one_line(page.title or "", 120), page.page_number,
                            sheets.filenames.get(page.document_id, ""))
        if floors and links.get(page_id):
            names = {pages[source].sheet_number for source, _ in links[page_id] if source in pages}
            marks = ", ".join(sorted({label for _, label in links[page_id] if label}))
            head += f"\n(Referenced from sheet {', '.join(sorted(n for n in names if n))} by section marks {marks}.)"
        body = (f"Scale: {scale}.\n" if scale else "") + ("\n".join(lines) if lines else
                "No printed " + (", ".join(kind.replace("_", " ") for kind in kinds) or "detail") +
                " was found on this page.")
        text = _clip(f"{head}\n{body}", min(PAGE_CAP, left))
        sheet = sheets.by_page.get((page.document_id, page.page_number))
        items.append({"kind": "page_entities", "text": text, "sheet_id": sheet.id if sheet else None,
                      "file_id": page.document_id, "page_number": page.page_number,
                      "sheet_number": page.sheet_number or "", "title": page.title or "", "box": None,
                      "options": options})
        left -= len(text)
    return items


KIND_TEXT = {"floor_to_floor": "Floor height (floor to the floor or roof above)",
             "deck": "Deck height (clear height up to the underside of the deck or slab)",
             "ceiling": "Ceiling height (ceiling notes and clear heights that stop at a ceiling)",
             "other_vertical": "Other vertical dimensions between the same floors (one may be the ceiling height)",
             "computed": "Worked out by the system from the printed levels (the drawing does not print the height itself; check it)"}


ASKS_ABOUT_STOREY = re.compile(r"(?<![A-Za-z])(?:ceilings?|clg|floor height|floor to floor|storey|story)(?![A-Za-z])", re.I)


def _feet(value: str) -> float | None:
    found = re.match(r"\s*(\d+)\s*['′]\s*-?\s*(?:(\d+)(?:\s+(\d+)\s*/\s*(\d+))?)?", value or "")
    if not found:
        return None
    inches = float(found.group(2) or 0) + (float(found.group(3)) / float(found.group(4)) if found.group(3) and found.group(4) != "0" else 0)
    return int(found.group(1)) + inches / 12


DECK_MARGIN_FT = 1.25  # a clear height this close to the floor-to-floor height reaches the underside of the deck or slab


def _name_clear_heights(options: list[dict]) -> None:
    """Says which clear heights read up to the deck (close to the floor-to-floor height) and which stop lower, at a ceiling."""
    storey = {option["from"]: _feet(option["value"]) for option in options if option["kind"] == "floor_to_floor"}
    for option in options:
        if option["kind"] == "clear_height":
            full, value = storey.get(option["from"]), _feet(option["value"])
            option["role"] = ("deck" if full and value is not None and full - DECK_MARGIN_FT <= value <= full + HEIGHT_SLACK_FT
                              else "ceiling")


def height_options(question: str, evidence: list[dict]) -> list[dict]:
    """The height candidates behind the evidence, limited to the floor the question names."""
    options = [dict(option) for item in evidence for option in item.get("options") or []]
    # A height is a length in feet. "5/8\" CLG" is the thickness of a ceiling board, not a ceiling height.
    options = [option for option in options if option["kind"] != "ceiling_note" or "'" in option["value"]]
    options, _ = storey_heights(options)
    floors = _floor_key(question)
    if floors:  # a note is not tied to one floor, so it stays
        options = [option for option in options if option["kind"] in ("ceiling_note", "computed") or _floor_key(option["from"]) & floors
                   or (option["kind"] == "labeled" and (not _floor_key(option["line"]) or _floor_key(option["line"]) & floors))]
    main = {(_fold(option["value"]), option["from"]) for option in options if option["kind"] == "floor_to_floor"}
    _name_clear_heights(options)
    measured = {option["from"] for option in options if option["kind"] == "clear_height"}
    # Clear heights read inside the section replace the loose "other vertical dimension" guesses of that floor.
    options = [option for option in options if not (option["kind"] == "other_vertical" and option["from"] in measured)]
    seen, unique = set(), []
    for option in options:
        if option["kind"] == "other_vertical" and (_fold(option["value"]), option["from"]) in main:
            continue  # the same value is already listed as the floor-to-floor height
        key = (option["kind"], _fold(option["value"]), option["from"], option["sheet"], option.get("room", ""))
        if key not in seen:
            seen.add(key)
            unique.append(option)
    if re.search(r"\bfloor[\s-]+to[\s-]+floor\b", question, re.I):
        printed = [option for option in unique if option["kind"] == "floor_to_floor"]
        return printed or [option for option in unique if option["kind"] == "computed"]
    return unique


HEIGHT_GROUPS = (("floor_to_floor", "Floor to floor"), ("deck", "Floor to deck (clear height)"),
                 ("ceiling", "Floor to ceiling (clear height)"), ("labeled", "Named on the drawing"),
                 ("computed", "Worked out by the system from the printed levels (check it yourself)"),
                 ("ceiling_note", "Ceiling notes"), ("other_vertical", "Other vertical dimensions"))


def _floors(text: str) -> set[int]:
    """The floors a title or level mark names; the cellar or basement is floor 0."""
    found = _floor_key(text)
    if re.search(r"(?<![a-z])(?:cellar|basement|lower level)(?![a-z])", _fold(text)):
        found.add(0)
    return found


TITLE_NOT_A_PLAN = re.compile(r"(?<![a-z])(?:see|refer|per|key\s+plan|notes?|shall|revis\w*)(?![a-z])")


def _drawing_title_floors(context: Session, page_id: str) -> set[int]:
    """Floors named by the plan titles drawn on a sheet. A drawing title has its scale printed right under it, which
    keeps notes that only mention a floor out."""
    rows = [(_clean(text), box) for text, box in context.execute(select(ContextText.text, ContextText.box).where(
        ContextText.page_id == page_id, ContextText.kind.notin_(("word", "table_row")))) if box]
    scales = [box for text, box in rows if re.search(r"(?<![a-z])scale(?![a-z])", _fold(text))]
    found: set[int] = set()
    for text, box in rows:
        folded = _fold(text)
        if len(folded) > 90 or not re.search(r"(?<![a-z])(?:plans?|enlarged)(?![a-z])", folded) or TITLE_NOT_A_PLAN.search(folded):
            continue
        tall = max(box[3] - box[1], 1)
        if any(box[1] < s[1] <= box[3] + 2 * tall and s[0] < box[2] and s[2] > box[0] for s in scales):
            found |= _floors(folded)
    return found


def sheet_floors(db: Session, context: Session, sheet: Sheet) -> tuple[set[int], str]:
    """The floors a sheet shows and where that was read: "drawing_titles", "sheet_title" or "" (not known). Plan titles
    drawn on the sheet come first, because a title-block name is often just "PLANS" or the street address."""
    drawn = _drawing_title_floors(context, sheet.id)
    if drawn:
        return drawn, "drawing_titles"
    from app.models import WallPage

    page = db.get(WallPage, sheet.id)
    titles = (((page.classification if page else None) or {}).get("evidence") or {}).get("plan_title") or []
    for title in [*[t for t in titles if isinstance(t, str)], f"{sheet.title or ''} {sheet.number or ''}"]:
        found = _floors(title)
        if found:
            return found, "sheet_title"
    return set(), ""


def floor_height_list(db: Session, context: Session, project_id: str, sheet: Sheet) -> dict:
    """Every height the sections and notes print for the floor this plan shows, with no model call: floor to floor,
    floor to deck, floor to ceiling, and any height the drawing names itself (deck to deck, ceiling to ceiling, floor
    to high roof...). The same value printed on several sheets is listed once, with all its sheets. Dimensions that
    cannot be a floor or wall height are left out, and the note says what is uncertain."""
    plans = [plan.id for plan in _plans(db, project_id)]
    if not plans:
        return {"floor": [], "heights": [], "floor_from": "", "note": ""}
    floor, floor_from = sheet_floors(db, context, sheet)
    options, dropped = document_options(context, plans)
    _name_clear_heights(options)
    storeys = {(o["from"], o["to"], _fold(o["value"])) for o in options if o["kind"] == "floor_to_floor"}
    merged: dict[tuple, dict] = {}
    for option in options:
        value = _feet(option["value"])
        if value is None or not 6 <= value <= 60:
            continue  # a board thickness, a door height or a misread number, not a storey height
        if option["kind"] == "other_vertical" and (not floor or (option["from"], option["to"], _fold(option["value"])) in storeys):
            continue  # an unexplained dimension: only worth showing beside the heights of a known floor
        named = _floors(f"{option['from']} {option['line'] if option['kind'] in ('labeled', 'ceiling_note') else ''}")
        if floor and named and not (named & floor):
            continue  # printed for another floor
        if floor and not named and option["kind"] not in ("labeled", "ceiling_note", "computed"):
            continue  # a level mark names no floor: its worked-out height is kept for every floor, flagged to be checked
        group = option.get("role") if option["kind"] == "clear_height" else option["kind"]
        room = (option.get("room") or "").title()
        key = (group, _fold(option["value"]), option["from"], option["to"], room, option.get("label", ""))
        entry = merged.setdefault(key, {
            "group": group, "group_label": dict(HEIGHT_GROUPS)[group], "label": (option.get("label") or "").capitalize(),
            "value": option["value"], "feet": round(value, 4), "from": option["from"], "to": option["to"], "room": room,
            "line": _one_line(option.get("line") or "", 160), "sources": [],
            "for_this_floor": bool(named & floor) if floor else False})
        source = {"sheet": option["sheet"], "page": option["page"]}
        if source not in entry["sources"]:
            entry["sources"].append(source)
    order = {name: n for n, (name, _) in enumerate(HEIGHT_GROUPS)}
    # The value most sheets agree on comes first: it is the one offered as the usual answer.
    heights = sorted(merged.values(), key=lambda h: (order[h["group"]], not h["for_this_floor"], -len(h["sources"]), -h["feet"]))
    notes = []
    if not floor:
        notes.append("Which floor this sheet shows could not be read, so heights of every floor are listed. Check which applies.")
    elif floor_from == "drawing_titles":
        notes.append("The floor was read from the plan titles on this sheet. Check it.")
    if dropped:
        notes.append("Some dimensions were left out because they cannot be one floor's height (overall building, "
                     "bulkhead or parapet lines, mounting heights, or taller than the storey).")
    if not any(h["group"] in ("floor_to_floor", "deck", "ceiling", "labeled", "computed") for h in heights):
        notes.append("No floor, deck or ceiling height that can be relied on was found; read it on the drawing and type it.")
    return {"floor": sorted(floor), "heights": heights[:60], "floor_from": floor_from, "note": " ".join(notes)}


def floor_height_options(db: Session, context: Session, project_id: str, question: str) -> list[dict]:
    """Every height the saved context prints for the floor the question names (all project pages, no model call):
    floor to floor, floor to deck, floor to ceiling, named heights, worked-out heights and ceiling notes. Each value is
    listed once with every sheet and page that prints it. Dimensions that cannot be a storey or wall height are left
    out by document_options, the same as the floor list of a sheet."""
    plans = [plan.id for plan in _plans(db, project_id)]
    floors = _floor_key(question)
    if not plans or not floors:
        return []
    options, _ = document_options(context, plans)
    _name_clear_heights(options)
    merged: dict[tuple, dict] = {}
    for option in options:
        value = _feet(option["value"])
        if value is None or not 6 <= value <= 60:
            continue
        named = _floor_key(option["from"]) | (_floor_key(option["line"]) if option["kind"] == "labeled" else set())
        if option["kind"] == "ceiling_note":
            named = _floor_key(option["line"])  # a note is not tied to one floor unless it names one
            if named and not named & floors:
                continue
        elif not named & floors:
            continue  # printed for another floor, or a level mark that names no floor
        group = option.get("role") if option["kind"] == "clear_height" else option["kind"]
        room = (option.get("room") or "").title()
        key = (group, _fold(option["value"]), option["from"], option["to"], room, option.get("label", ""))
        entry = merged.setdefault(key, {
            "group": group, "group_label": dict(HEIGHT_GROUPS)[group], "value": option["value"],
            "feet": round(value, 4), "from": option["from"], "to": option["to"], "room": room,
            "line": _one_line(option.get("line") or "", 160), "sources": []})
        source = {"sheet": option["sheet"], "page": option["page"]}
        if source not in entry["sources"]:
            entry["sources"].append(source)
    order = {name: n for n, (name, _) in enumerate(HEIGHT_GROUPS)}
    return sorted(merged.values(), key=lambda h: (order[h["group"]], -len(h["sources"]), -h["feet"]))


def verification_note(question: str, evidence: list[dict]) -> str:
    """When the drawings give more than one height for the question, list them all and ask the user to check.

    Built from the saved entities, not from the model, so it cannot invent or drop a value.
    """
    if not _floor_key(question) and not ASKS_ABOUT_STOREY.search(question):
        return ""  # "total building height" is not a question about one floor
    options = height_options(question, evidence)
    if len({_fold(option["value"]) for option in options}) < 2:
        return ""
    lines = []
    for kind, label in KIND_TEXT.items():
        grouped: dict[tuple, list[str]] = {}
        for option in options:
            group = option.get("role") if option["kind"] == "clear_height" else option["kind"]
            if option["kind"] == "ceiling_note":
                group = "ceiling"
            if group == kind:
                span = f"{option['from']} to {option['to']}" if option["from"] else "note"
                if option.get("room"):
                    span += f", {option['room'].title()}"
                grouped.setdefault((option["value"], span), []).append(f"{option['sheet'] or '-'} p{option['page']}")
        if grouped:
            lines.append(f"- {label}: " + "; ".join(
                f"{value} ({span}; sheets {', '.join(dict.fromkeys(places[:4]))})" for (value, span), places in list(grouped.items())[:8]))
    total = len({_fold(option["value"]) for option in options})
    return (f"I found {total} different height values for this question, so I cannot tell which one you mean. "
            "Please verify them on the drawings yourself:\n" + "\n".join(lines))


# ---------------------------------------------------------------- outline


def _outline_text(db: Session, context: Session | None, plans: list[PlanFile], sheets: _Sheets,
                  catalog: list[dict], marks: list[tuple[WallInstance, Sheet]], cap: int) -> str:
    head = [f"Project outline: {len(plans)} PDF file(s), {len(sheets.rows)} sheet(s) on record."]
    if catalog:
        head.append(f"Wall tags in the catalog ({len(catalog)}): " + "; ".join(
            f"{entry['tag']} ({_one_line(entry.get('description') or '', 70)})" for entry in catalog[:40])
            + (f"; and {len(catalog) - 40} more." if len(catalog) > 40 else "."))
    counts = Counter()
    display = {}
    for wall, _ in marks:
        counts[tag_key(_effective_tag(wall))] += 1
        display.setdefault(tag_key(_effective_tag(wall)), _effective_tag(wall))
    if counts:
        head.append("Wall marks detected by this app: " + ", ".join(
            f"{display[key]} x{count}" for key, count in counts.most_common(25)) + ".")
    lines = []
    for plan in plans:
        pages = []
        if context is not None:
            try:
                offset = 0
                while True:
                    chunk = store.list_pages(context, plan.id, limit=200, offset=offset)
                    pages.extend(chunk)
                    if len(chunk) < 200:
                        break
                    offset += 200
            except SQLAlchemyError:
                pages = []
        lines.append(f"File {plan.filename} ({plan.page_count or len(pages)} pages):")
        if pages:
            for page in pages:
                kinds = sorted({item["kind"] for item in page.get("categories") or []})[:4]
                mapped = sheets.by_page.get((plan.id, page["page_number"]))
                title = (sheets.title_of(mapped) if mapped else None) or page.get("title") or "-"
                lines.append(f"  page {page['page_number']} · {page.get('sheet_number') or '-'} · "
                             f"{_one_line(title, 70)}" + (f" [{', '.join(kinds)}]" if kinds else ""))
        else:
            for sheet in (s for s in sheets.rows if s.file_id == plan.id):
                lines.append(f"  page {sheet.page_index + 1} · {sheet.number or '-'} · "
                             f"{_one_line(sheets.title_of(sheet) or '-', 70)}")
    text, size = [], 0
    for index, line in enumerate(head + lines):
        if size + len(line) + 1 > cap:
            text.append(f"… {len(head) + len(lines) - index} more lines were left out to fit.")
            break
        text.append(line)
        size += len(line) + 1
    return "\n".join(text)


# ---------------------------------------------------------------- public API


def _meaning_hits(context: Session, plan_ids: list[str], question: str) -> dict[str, list[dict]]:
    """Pages close in meaning to the question (embedding search), {page_id: [chunks]}; empty when unavailable. A PDF
    indexed before meaning search existed is queued for embedding, and keyword search carries this question."""
    from app.services.context import semantic

    if not question.strip() or not semantic.configured():
        return {}
    try:
        state = semantic.snapshot(context, plan_ids)
        waiting = semantic.missing(context, plan_ids, state=state)
        if waiting:
            from app.worker import embed_document_task

            for file_id in waiting:
                embed_document_task.delay(file_id)
        hits, usage = semantic.search(context, plan_ids, question, state=state)
    except Exception as exc:  # noqa: BLE001 - meaning search adds evidence, it must never block an answer
        usage = getattr(exc, "usage", None)
        if usage:
            from app.services.ai import qto_assistant

            qto_assistant._log_usage("meaning search (failed)", usage)
        log.warning("Meaning search skipped (%s)", type(exc).__name__)
        return {}
    if usage:
        from app.services.ai import qto_assistant

        qto_assistant._log_usage("meaning search", usage)
    pages: dict[str, list[dict]] = {}
    for hit in hits:
        pages.setdefault(hit["page_id"], []).append(hit)
    return pages


ASKS_ABOUT_HEIGHT = re.compile(r"(?<![a-z])(?:heights?|tall|high|ceilings?|clg|decks?|floor[\s-]to[\s-]floor|storey|story)(?![a-z])",
                               re.I)


def _floor_heights_evidence(db: Session, context: Session | None, project_id: str, current: Sheet | None,
                            sheets: "_Sheets", question: str) -> dict | None:
    """For a height question: every height printed for the floor (the open plan's floor, or the floor the question
    names), grouped as floor to floor, floor to deck, floor to ceiling, heights the drawing names itself, ceiling notes
    and other vertical dimensions, each with its sheets. Read from the saved entities, so it cannot invent a value."""
    if context is None or not question or not ASKS_ABOUT_HEIGHT.search(question):
        return None
    floor_sheet = None
    asked = _floors(question)
    if asked:
        floor_sheet = next((sheet for sheet in sheets.rows if "plan" in _fold(sheet.title or "")
                            and _floors(f"{sheet.title or ''} {sheet.number or ''}") == asked), None)
    floor_sheet = floor_sheet or current
    if floor_sheet is None:
        return None
    try:
        found = floor_height_list(db, context, project_id, floor_sheet)["heights"]
    except Exception as exc:  # noqa: BLE001 - the list helps, it must never block an answer
        log.warning("Floor heights skipped (%s)", type(exc).__name__)
        return None
    if not found:
        return None
    lines = [f"Every height printed in the drawings for {floor_sheet.title or floor_sheet.number} (read from the "
             "sections and notes, grouped by what each measures):"]
    for item in found:
        what = ", ".join(part for part in (item["label"], item["room"],
                                           f"{item['from']} to {item['to']}" if item["from"] and item["to"] else "") if part)
        where = ", ".join(f"{source['sheet'] or '-'} page {source['page']}" for source in item["sources"][:4])
        lines.append(f"- {item['group_label']}: {item['value']}" + (f" ({what})" if what else "") + f"; sheets {where}.")
    return {"kind": "floor_heights", "text": "\n".join(lines), "sheet_id": None, "file_id": None, "page_number": None,
            "sheet_number": "", "title": "", "box": None}


def recover_wall_definitions(db: Session, project_id: str, tags: list[str]) -> None:
    """Re-read original PDF text for the tags in a question, without another paid vision call."""
    import fitz
    from PIL import Image
    from app.models import WallPage
    from app.services.ai import wall_pipeline_providers as provider

    wanted = {tag_key(tag) for tag in tags}
    if not wanted:
        return
    for plan in _plans(db, project_id):
        try:
            with fitz.open(plan.path) as document:
                for sheet in db.query(Sheet).filter_by(file_id=plan.id, archived_at=None).all():
                    if not 0 <= sheet.page_index < len(document):
                        continue
                    lines = wall_workflow.jev_page_lines(sheet, document)
                    if not any(_hit_matches(line["text"], tag) for line in lines for tag in tags):
                        continue
                    with Image.open(sheet.image_path) as image:
                        records, _ = provider.extract_wall_types(image, lines, sheet.page_index + 1, specified_only=True)
                    records = [{**record, "file_id": plan.id, "sheet_id": sheet.id, "page_number": sheet.page_index + 1,
                                "processed_at": wall_workflow.now().isoformat(), "model": "PDF text recheck"}
                               for record in records if tag_key(record["tag"]) in wanted]
                    if not records:
                        continue
                    page = db.get(WallPage, sheet.id)
                    if page is None:
                        page = WallPage(sheet_id=sheet.id)
                        db.add(page)
                    wall_workflow._assign_colors(db, project_id, records)
                    page.wall_types = wall_workflow.merge_definitions(page.wall_types or [], records)
            db.commit()
        except (OSError, RuntimeError, ValueError):
            db.rollback()
            log.exception("The original PDF could not be rechecked for wall definitions")


def recheck_document_text(db: Session, context: Session | None, project_id: str, terms: list[str]) -> bool:
    """Search the original text of every project PDF and repair missing context for matching pages."""
    if context is None or not terms:
        return False
    import fitz
    from app.services.context.indexing import _index_sheet

    repaired = False
    for plan in _plans(db, project_id):
        try:
            with fitz.open(plan.path) as document:
                if context.get(ContextDocument, plan.id) is None:
                    store.ensure_document(context, document_id=plan.id, project_id=project_id,
                                          filename=plan.filename, page_count=len(document), original_path=plan.path)
                    context.commit()
                for sheet in db.query(Sheet).filter_by(file_id=plan.id, archived_at=None).all():
                    if not 0 <= sheet.page_index < len(document):
                        continue
                    text = document[sheet.page_index].get_text()
                    matches = [term for term in terms if _hit_matches(text, term)]
                    if not matches:
                        continue
                    saved = " ".join(context.scalars(select(ContextText.text).where(ContextText.page_id == sheet.id)))
                    if all(_hit_matches(saved, term) for term in matches):
                        continue
                    _index_sheet(db, context, plan.id, document[sheet.page_index], sheet)
                    repaired = True
        except (OSError, RuntimeError, ValueError):
            db.rollback()
            context.rollback()
            log.exception("Could not recheck PDF text for the assistant")
    return repaired


def asks_project_facts(question: str) -> bool:
    return bool(re.search(r"\b(?:project facts|estimator decisions|saved decisions|saved project decisions)\b", question, re.I))


def _current_project_facts(db: Session, project_id: str, plans: list[PlanFile]) -> dict | None:
    import json

    active_items = (select(TakeoffItem.id).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
                    .where(Sheet.project_id == project_id, Sheet.archived_at.is_(None),
                           Sheet.file_id.in_([plan.id for plan in plans]), TakeoffItem.deleted_at.is_(None)))
    facts = (db.query(ProjectFact).filter(ProjectFact.project_id == project_id, ProjectFact.status == "confirmed",
             ProjectFact.trade == "drywall",
             or_(ProjectFact.subject_type != "wall_item", ProjectFact.subject_key.in_(active_items)))
             .order_by(ProjectFact.confirmed_at.desc(), ProjectFact.id).limit(100).all())
    if not facts:
        return None
    return {"kind": "project_facts", "sheet_id": None, "file_id": None, "page_number": None,
            "sheet_number": "", "title": "", "box": None,
            "text": _clip("Current project decisions saved by the estimator:\n" + "\n".join(
                f"{fact.subject_type} {fact.subject_key}, {fact.key}, revision {fact.revision}, "
                f"status {fact.status}: {json.dumps(fact.value, ensure_ascii=False)}" for fact in facts), 5000)}


def gather_evidence(db: Session, context: Session | None, project_id: str, *, sheet_id: str | None,
                    terms: list[str], tags: list[str], want_outline: bool = False,
                    budget_chars: int = 24000, question: str = "", file_id: str | None = None) -> list[Evidence]:
    """Evidence for one question, ordered by relevance, with ids E1, E2, ... and a total size cap.

    Hybrid search: the keyword search finds pages that print the question's words (exact for tags, sheet numbers and
    values); the meaning search finds pages that talk about the same thing in other words. A page found by both ranks
    highest; a page found only by meaning adds its closest text."""
    budget = max(1000, int(budget_chars))
    plans = _plans(db, project_id)
    if file_id:
        plans = [plan for plan in plans if plan.id == file_id]
    if not plans:
        return []
    fact_evidence = _current_project_facts(db, project_id, plans)
    if asks_project_facts(question):
        return [{"id": "E1", **(fact_evidence or {"kind": "project_facts", "sheet_id": None, "file_id": None,
                 "page_number": None, "sheet_number": "", "title": "", "box": None,
                 "text": "No current confirmed estimator decisions are saved for active project elements. "
                         "Decisions linked to removed walls, and stale or proposed values, are not current decisions."})}]
    sheets = _Sheets(db, project_id, plans)
    current = sheets.by_id.get(sheet_id or "")
    catalog = _catalog(db, project_id, current, sheets)
    by_key = {tag_key(entry["tag"]): entry for entry in catalog}
    wanted = _wanted_tags(tags, catalog)
    marks = _marks(db, project_id)

    # Read current decisions at question time; deleted wall facts remain in audit history, outside current evidence.
    fixed = [fact_evidence] if fact_evidence else []
    for display, key in wanted:
        if key in by_key:
            fixed.extend(_definition_evidence(source, sheets, context) for source in _ranked_sources(by_key[key])
                         if not file_id or source.get("file_id") == file_id)
            fixed.extend(item for item in by_key[key].get("related_information", []) if item.get("text")
                         and (not file_id or item.get("file_id") == file_id))
    for display, key in wanted:
        evidence = _marks_evidence(display, key, marks, current, sheets)
        if evidence:
            fixed.append(evidence)
        elif key in by_key:
            # Defined in a legend but never found on a plan: say so, so the user checks instead of assuming zero.
            how = ("A numbered tag is marked only where it is printed alone and confirmed as a wall tag (a number is also a "
                   "room number or grid mark), and none was confirmed, so please check the plans yourself."
                   if display.strip().isdigit() else
                   "No printed callout of it was found on any floor plan, so it may be missing or printed in a way I could not read.")
            fixed.append({"kind": "wall_marks", "sheet_id": None, "file_id": None, "page_number": None, "sheet_number": "",
                          "title": "", "box": None,
                          "text": f"Tag {display} is defined in the wall legend, but has no marks on the floor plans. {how}"})
    traced = traced_evidence(db, project_id, " ".join([*(terms or []), *tags]))
    if traced is not None:  # the walls the estimator traced: first when the question is about measuring, else after the tags
        front = traced.pop("front", True)
        fixed = [traced, *fixed] if front else [*fixed, traced]
    heights = _floor_heights_evidence(db, context, project_id, current, sheets, question)
    if heights is not None:  # every height of the floor asked about, read from the sections without a model call
        fixed = [heights, *fixed]
    fixed_chars = sum(len(item["text"]) for item in fixed)
    if fixed_chars > budget * 0.4:  # Tag evidence must never starve the page text.
        share = max(300, int(budget * 0.4 / len(fixed)))
        fixed = [{**item, "text": _clip(item["text"], share)} for item in fixed]
        fixed_chars = sum(len(item["text"]) for item in fixed)

    outline = []
    if want_outline:
        text = _outline_text(db, context, plans, sheets, catalog, marks, max(1500, int(budget * 0.45)))
        outline.append({"kind": "outline", "text": text, "sheet_id": None, "file_id": None, "page_number": None,
                        "sheet_number": "", "title": "", "box": None})

    page_items, current_item, structured = [], None, []
    if context is not None:
        remaining = max(0, budget - fixed_chars - sum(len(item["text"]) for item in outline))
        current_page = _context_page(context, current) if current is not None else None
        search_terms = []
        for term in [*(terms or []), *(display for display, _ in wanted)]:
            cleaned = _clean(str(term))
            if len(cleaned) >= 2 and _fold(cleaned) not in {_fold(t) for t in search_terms}:
                search_terms.append(cleaned)
        found = _search(context, [plan.id for plan in plans], search_terms[:MAX_TERMS]) if search_terms else {}
        words = _specific_words(search_terms)
        printed = not words or _widen_search(context, [plan.id for plan in plans], found, words)
        order = _page_scores(found, [*search_terms, *words], current_page.id if current_page else None)
        meaning = _meaning_hits(context, [plan.id for plan in plans], question)
        if not (printed or meaning or wanted or heights or want_outline):
            note = (f"I searched the text and tables of all {_ready_pages(context, plans)} saved pages and found none "
                    f"of these words: {', '.join(words)}.")
            fixed = [{"kind": "not_found", "text": note, "sheet_id": None, "file_id": None, "page_number": None,
                      "sheet_number": "", "title": "", "box": None}, *fixed]
            remaining -= len(note)
        if meaning:
            best = {page_id: max(hit["score"] for hit in hits) for page_id, hits in meaning.items()}
            order = sorted(((score + 10 * best.get(page_id, 0.0), page_id) for score, page_id in order),
                           key=lambda item: -item[0])
        if current_page is not None:  # The open sheet always leads, whether or not it scored among the top pages.
            order = [(0.0, current_page.id)] + [item for item in order if item[1] != current_page.id]
        structured = _structured_evidence(context, plans, sheets, search_terms, [page_id for _, page_id in order],
                                          min(int(remaining * STRUCTURED_SHARE), 9000))
        remaining -= sum(len(item["text"]) for item in structured)
        for _, page_id in order[:MAX_PAGES]:
            if remaining < 200:
                break
            entry = found.get(page_id)
            if entry is not None:
                hit = entry["page"]
                number, title, page_number, document_id = (hit.get("sheet_number") or "", hit.get("title") or "",
                                                           hit["page_number"], hit["document_id"])
                body, box = _snippet(context, page_id, list(entry["hits"].values()), min(PAGE_CAP, remaining) - 160)
            else:
                number, title, page_number, document_id = (current_page.sheet_number or "", current_page.title or "",
                                                           current_page.page_number, current_page.document_id)
                body, box = ("No text matching the question was found on this sheet. "
                             f"Sheet title: {_one_line(title, 120) or 'not printed'}.", None)
            header = _page_header(number, _one_line(title, 120), page_number, sheets.filenames.get(document_id, ""))
            text = _clip(f"{header}\n{body}", min(PAGE_CAP, remaining))
            sheet = sheets.by_page.get((document_id, page_number))
            item = {"kind": "page_text", "text": text, "sheet_id": sheet.id if sheet else None,
                    "file_id": document_id, "page_number": page_number, "sheet_number": number or "",
                    "title": title or "", "box": box}
            remaining -= len(text)
            if current_page is not None and page_id == current_page.id:
                current_item = item
            else:
                page_items.append(item)

        listed = {item.get("page_number") and (item.get("file_id"), item.get("page_number")) for item in page_items}
        if current_item:
            listed.add((current_item.get("file_id"), current_item.get("page_number")))
        for page_id, hits in sorted((meaning or {}).items(), key=lambda kv: -max(h["score"] for h in kv[1]))[:MEANING_PAGES]:
            first = hits[0]
            if (first["document_id"], first["page_number"]) in listed or remaining < 300:
                continue
            sheet = sheets.by_page.get((first["document_id"], first["page_number"]))
            number, title = (sheet.number or "", sheet.title or "") if sheet else ("", "")
            header = _page_header(number, _one_line(title, 120), first["page_number"],
                                  sheets.filenames.get(first["document_id"], ""))
            body = "\n".join(hit["text"] for hit in hits[:3])
            text = _clip(f"{header}\n(Found by meaning: this page talks about the question in its own words.)\n{body}",
                         min(PAGE_CAP, remaining))
            page_items.append({"kind": "page_meaning", "text": text, "sheet_id": sheet.id if sheet else None,
                               "file_id": first["document_id"], "page_number": first["page_number"],
                               "sheet_number": number, "title": title, "box": None})
            remaining -= len(text)

    seeds = [item.get("sheet_id") for item in [*fixed, *page_items, *structured] if item.get("sheet_id")]
    if current:
        seeds.append(current.id)
    related = linked_page_evidence(context, [plan.id for plan in plans], seeds,
                                   budget_chars=max(1000, budget // 3)) if context else []
    ordered = ([current_item] if current_item else []) + fixed + related + structured + page_items + outline
    result, left = [], budget
    for item in ordered:
        text = item["text"] if len(item["text"]) <= left else _clip(item["text"], left)
        if len(text) < 80 and result:
            break
        if not text:
            continue
        result.append({**item, "text": text})
        left -= len(text)
    return [{**item, "id": f"E{index}"} for index, item in enumerate(result, 1)]  # type: ignore[misc]


def linked_page_evidence(context: Session, plan_ids: list[str], seeds: list[str], *,
                         budget_chars: int = 8000) -> list[dict]:
    """Follow project drawing references across pages, with cycle detection and an explicit evidence budget."""
    pages = list(context.scalars(select(ContextPage).where(ContextPage.document_id.in_(plan_ids))))
    by_id = {page.id: page for page in pages}
    by_number: dict[str, list] = defaultdict(list)
    for page in pages:
        by_number[tag_key(page.sheet_number or "")].append(page)
    frontier = list(dict.fromkeys(seed for seed in seeds if seed in by_id))
    visited, result, left = set(frontier), [], budget_chars
    while frontier and left >= 200:
        references = context.scalars(select(ContextReference).where(
            ContextReference.source_page_id.in_(frontier),
            ContextReference.kind.in_(store.SHEET_RELATION_KINDS)).order_by(ContextReference.id)).all()
        frontier = []
        for reference in references:
            targets = [by_id[reference.target_page_id]] if reference.target_page_id in by_id else (
                by_number.get(tag_key(reference.target_sheet_number or ""), []))
            if len(targets) != 1:
                continue  # repeated sheet numbers across revisions must be clarified, never guessed
            page = targets[0]
            if page.id in visited:
                continue
            visited.add(page.id)
            frontier.append(page.id)
            source = by_id[reference.source_page_id]
            lines = context.scalars(select(ContextText.text).where(
                ContextText.page_id == page.id, ContextText.kind.notin_(("word", "table_row")))
                .order_by(ContextText.position)).all()
            body = "\n".join(dict.fromkeys(lines))
            text = _clip(f"Sheet {source.sheet_number} refers to {reference.label or page.sheet_number}. "
                         f"Referenced sheet {page.sheet_number}, page {page.page_number}:\n{body}", min(PAGE_CAP, left))
            result.append({"kind": "referenced_page", "text": text, "sheet_id": page.id,
                           "file_id": page.document_id, "page_number": page.page_number,
                           "sheet_number": page.sheet_number or "", "title": page.title or "", "box": reference.box})
            left -= len(text)
            if left < 200:
                break
    return result


def suggest_questions(db: Session, context: Session | None, project_id: str, sheet_id: str | None,
                      limit: int = 3) -> list[str]:
    """Short questions built only from what is really in the project: its tags, marks, sheets and PDFs."""
    plans = _plans(db, project_id)
    limit = max(0, limit)
    candidates: list[str] = []
    if plans:
        sheets = _Sheets(db, project_id, plans)
        current = sheets.by_id.get(sheet_id or "")
        catalog = _catalog(db, project_id, current, sheets)
        counts, display = Counter(), {}
        for wall, _ in _marks(db, project_id):
            key = tag_key(_effective_tag(wall))
            counts[key] += 1
            display.setdefault(key, _effective_tag(wall))
        catalog_keys = {tag_key(entry["tag"]): entry["tag"] for entry in catalog}
        ranked = [catalog_keys.get(key, display[key]) for key, _ in sorted(
            counts.items(), key=lambda item: (-item[1], item[0]))] + [
            tag for key, tag in catalog_keys.items() if key not in counts]
        number = (current.number if current is not None else "") or ""
        if current is not None and not number and context is not None:
            try:
                page = _context_page(context, current)
                number = page.sheet_number if page else ""
            except SQLAlchemyError:
                number = ""
        on_sheet = bool(current is not None and any(sheet.id == current.id for _, sheet in _marks(db, project_id)))
        if ranked:
            candidates.append(f"What is wall type {ranked[0]}?")
        candidates.append(GENERIC_QUESTIONS[0])
        if current is not None and number:
            candidates.append(f"What is on sheet {number}?")
        elif ranked:
            candidates.append(f"Where is wall type {ranked[0]} used?")
        if ranked:
            candidates.append(f"Where is wall type {ranked[0]} used?")
        if on_sheet:
            candidates.append("Which wall types are marked on this sheet?")
        candidates.extend(f"What is wall type {tag}?" for tag in ranked[1:3])
    candidates.extend(GENERIC_QUESTIONS)
    seen, result = set(), []
    for question in candidates:
        if question.casefold() not in seen:
            seen.add(question.casefold())
            result.append(question)
    return result[:limit]
