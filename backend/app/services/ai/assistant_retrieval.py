"""Evidence retrieval for the QTO Assistant: everything it may say must come from what this returns.

Every call reads the live project state (saved PDF context, the wall catalog Jev extracted, and the wall marks the
app detected), so new uploads and reruns are reflected at once. Text taken from the PDF is untrusted data. It is
stripped of control characters and handed over as evidence, never as instructions.
"""

import re
from collections import Counter, defaultdict
from typing import TypedDict
from unicodedata import normalize

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer

from app.core.config import settings
from app.models import PlanFile, Sheet, WallInstance
from app.services.ai import wall_workflow
from app.services.ai.wall_pipeline_providers import tag_key
from app.services.context import store
from app.services.context.models import ContextPage, ContextText


class Evidence(TypedDict):
    id: str
    kind: str  # page_text | wall_definition | wall_marks | outline
    text: str
    sheet_id: str | None
    file_id: str | None
    page_number: int | None
    sheet_number: str
    title: str
    box: list | None


PAGE_CAP = 3000  # characters of one page's snippet
FIXED_CAP = 1800  # characters of one wall definition or marks entry
MAX_TERMS = 12
MAX_PAGES = 12
HITS_PER_TERM = 200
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
    return db.query(PlanFile).filter_by(project_id=project_id).order_by(PlanFile.created_at, PlanFile.id).all()


class _Sheets:
    """The project's sheets in reading order, with the lookups the retrieval needs."""

    def __init__(self, db: Session, project_id: str, plans: list[PlanFile]):
        order = {plan.id: index for index, plan in enumerate(plans)}
        rows = db.query(Sheet).filter_by(project_id=project_id).all()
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
        return self.plan_title.get(sheet.id) or sheet.title or ""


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
        anchor = db.query(Sheet).filter_by(project_id=project_id).order_by(Sheet.page_index, Sheet.id).first()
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
            .filter(Sheet.project_id == project_id, WallInstance.review_status != "removed").all())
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


def _definition_evidence(entry: dict, sheets: _Sheets) -> dict:
    source = sheets.by_id.get(entry.get("sheet_id") or "")
    number = source.number if source else ""
    title = sheets.title_of(source) if source else ""
    page = entry.get("page_number") or (source.page_index + 1 if source else None)
    parts = [f"Wall type {entry['tag']} is defined on sheet {_sheet_label(number, title, page)}.",
             f"Printed description: \"{_one_line(entry.get('description') or '', 700)}\"."]
    details = [f"{label}: {_one_line(str(entry[field]), 200)}" for label, field in
               (("Material", "material"), ("Thickness", "thickness"), ("Assembly", "assembly")) if entry.get(field)]
    parts.append(". ".join(details) + "." if details else
                 "No material, thickness or assembly could be read for this type.")
    if entry.get("requires_review"):
        parts.append("This definition is flagged for review because its specification was not clearly printed next to the tag.")
    if entry.get("conflicting_sources"):
        parts.append("The sources for this tag disagree about material, thickness or assembly.")
    lines = (entry.get("evidence") or {}).get("lines") or []
    box = lines[0].get("box") if lines and isinstance(lines[0], dict) else None
    return {"kind": "wall_definition", "text": _clip(" ".join(parts), FIXED_CAP), "sheet_id": entry.get("sheet_id"),
            "file_id": entry.get("file_id"), "page_number": page, "sheet_number": number or "",
            "title": title or "", "box": box}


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
    return {"kind": "wall_marks", "text": _clip(" ".join(parts), FIXED_CAP), "sheet_id": sheet.id,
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
                title = (sheets.plan_title.get(mapped.id) if mapped else None) or page.get("title") or "-"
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


def gather_evidence(db: Session, context: Session | None, project_id: str, *, sheet_id: str | None,
                    terms: list[str], tags: list[str], want_outline: bool = False,
                    budget_chars: int = 24000) -> list[Evidence]:
    """Evidence for one question, ordered by relevance, with ids E1, E2, ... and a total size cap."""
    budget = max(1000, int(budget_chars))
    plans = _plans(db, project_id)
    if not plans:
        return []
    sheets = _Sheets(db, project_id, plans)
    current = sheets.by_id.get(sheet_id or "")
    catalog = _catalog(db, project_id, current, sheets)
    by_key = {tag_key(entry["tag"]): entry for entry in catalog}
    wanted = _wanted_tags(tags, catalog)
    marks = _marks(db, project_id)

    fixed = []
    for display, key in wanted:
        if key in by_key:
            fixed.extend(_definition_evidence(source, sheets) for source in _ranked_sources(by_key[key]))
    for display, key in wanted:
        evidence = _marks_evidence(display, key, marks, current, sheets)
        if evidence:
            fixed.append(evidence)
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

    page_items, current_item = [], None
    if context is not None:
        remaining = max(0, budget - fixed_chars - sum(len(item["text"]) for item in outline))
        current_page = _context_page(context, current) if current is not None else None
        search_terms = []
        for term in [*(terms or []), *(display for display, _ in wanted)]:
            cleaned = _clean(str(term))
            if len(cleaned) >= 2 and _fold(cleaned) not in {_fold(t) for t in search_terms}:
                search_terms.append(cleaned)
        found = _search(context, [plan.id for plan in plans], search_terms[:MAX_TERMS]) if search_terms else {}
        order = _page_scores(found, search_terms, current_page.id if current_page else None)
        if current_page is not None:  # The open sheet always leads, whether or not it scored among the top pages.
            order = [(0.0, current_page.id)] + [item for item in order if item[1] != current_page.id]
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

    ordered = ([current_item] if current_item else []) + fixed + page_items + outline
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
