"""Page-sized transactions and evidence-based links for the document context store."""

from collections import Counter, defaultdict
import json
import re
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import case, delete, func, insert, literal_column, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, defer

from app.services.context.models import (
    ContextAsset,
    ContextCategory,
    ContextChunk,
    ContextDocument,
    ContextEntity,
    ContextPage,
    ContextPageCategory,
    ContextReference,
    ContextText,
)


# A page's context status. Every PDF page has one row, and each row is one of these three once it is saved: the page's text,
# tables, title block, scale and entities are all there ("ok"), its text is not all there and OCR still has to read or
# has not read it ("needs_ocr"), or it has no text at all ("no_text"). "failed" is a page that could not be saved.
PAGE_OK, PAGE_NEEDS_OCR, PAGE_NO_TEXT, PAGE_FAILED = "ok", "needs_ocr", "no_text", "failed"
# "pending" is a page the indexing did not reach before its time limit: it is indexed again by the next run (a retry).
PAGE_PENDING = "pending"
# "ready" is the status older releases wrote for a fully saved page; it still counts as saved so that projects
# analysed before the rename do not stay locked forever. Pages saved again get the new names.
PAGE_LEGACY_READY = "ready"
PAGE_FINAL = (PAGE_OK, PAGE_NEEDS_OCR, PAGE_NO_TEXT, PAGE_LEGACY_READY)


def _clean(value):
    """PostgreSQL text and JSONB reject the null character found in some PDF exports."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(item) for item in value]
    return value


def _search_key(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().split())


def _link_key(value: str) -> str:
    key = re.sub(r"\s+", "", _search_key(value).translate(str.maketrans("‐‑‒–—−", "------")))
    return re.sub(r"^([a-z]+)-(?=\d)", r"\1", key)


def _sheet_key(value: str) -> str:
    key = _link_key(value)
    return re.sub(r"^([a-z]+\d+)\.0+$", r"\1", key)


def _category_key(value: str) -> str:
    return _search_key(value).replace(" ", "_").replace("-", "_")


def _uuid(kind: str, *parts) -> str:
    key = json.dumps(parts, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return str(uuid5(NAMESPACE_URL, f"qto:pdf-context:{kind}:{key}"))


def _upsert(model, db: Session):
    return sqlite_insert(model) if db.get_bind().dialect.name == "sqlite" else postgres_insert(model)


def _write_asset(db: Session, document_id: str, page_id: str | None, kind: str, path: str | None) -> None:
    if not path:
        return
    statement = _upsert(ContextAsset, db).values(
        id=_uuid("asset", page_id or document_id, kind),
        document_id=document_id, page_id=page_id, kind=kind, storage_path=_clean(path),
    )
    db.execute(statement.on_conflict_do_update(index_elements=["id"],
                                               set_={"storage_path": statement.excluded.storage_path}))


def ensure_document(db: Session, *, document_id: str, project_id: str, filename: str, page_count: int,
                    original_path: str | None = None, metadata: dict | None = None) -> None:
    values = {"id": document_id, "project_id": project_id, "filename": _clean(filename),
              "page_count": page_count, "original_path": _clean(original_path), "details": _clean(metadata or {})}
    statement = _upsert(ContextDocument, db).values(**values)
    changes = {"filename": statement.excluded.filename, "page_count": statement.excluded.page_count,
               "updated_at": func.now()}
    if original_path is not None:
        changes["original_path"] = statement.excluded.original_path
    if metadata is not None:
        changes["details"] = statement.excluded.details
    updated_id = db.scalar(statement.on_conflict_do_update(
        index_elements=["id"], set_=changes, where=ContextDocument.project_id == project_id,
    ).returning(ContextDocument.id))
    if updated_id != document_id:
        raise ValueError("This context document already belongs to another project.")
    _write_asset(db, document_id, None, "original_pdf", original_path)


def _resolve_references(db: Session, document_id: str, page: ContextPage, old_sheet_key: str,
                        entity_keys: set[tuple[str, str]]) -> None:
    # Recheck outbound references and inbound references affected by this page alone.
    affected = [
        ContextReference.source_page_id == page.id,
        ContextReference.target_page_number == page.page_number,
    ]
    sheet_keys = {old_sheet_key, page.sheet_key} - {""}
    if sheet_keys:
        affected.append(ContextReference.target_sheet_key.in_(sheet_keys))
    if entity_keys:
        affected.append(tuple_(ContextReference.target_entity_kind, ContextReference.target_entity_key).in_(entity_keys))
    links = db.scalars(select(ContextReference).where(
        ContextReference.document_id == document_id, or_(*affected),
    ).execution_options(populate_existing=True)).all()
    if not links:
        return

    by_number: dict[int, list[str]] = defaultdict(list)
    by_sheet: dict[str, list[str]] = defaultdict(list)
    by_entity: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    numbers = {link.target_page_number for link in links if link.target_page_number is not None}
    keys = {link.target_sheet_key for link in links if link.target_sheet_key}
    kinds = {(link.target_entity_kind, link.target_entity_key) for link in links if link.target_entity_key}
    if numbers or keys:
        pages = db.execute(select(ContextPage.id, ContextPage.page_number, ContextPage.sheet_key).where(
            ContextPage.document_id == document_id,
            or_(ContextPage.page_number.in_(numbers), ContextPage.sheet_key.in_(keys)),
        ))
        for page_id, number, key in pages:
            by_number[number].append(page_id)
            by_sheet[key].append(page_id)
    if kinds:
        entities = db.execute(select(ContextEntity.id, ContextEntity.page_id, ContextEntity.kind,
                                     ContextEntity.value_key).where(
            ContextEntity.document_id == document_id,
            tuple_(ContextEntity.kind, ContextEntity.value_key).in_(kinds),
        ))
        for entity_id, page_id, kind, key in entities:
            by_entity[kind, key].append((entity_id, page_id))

    for link in links:
        if link.target_page_number is not None:
            page_ids = by_number[link.target_page_number]
        elif link.target_sheet_key:
            page_ids = by_sheet[link.target_sheet_key]
        else:
            page_ids = None
        if link.target_entity_key:
            candidates = by_entity[link.target_entity_kind, link.target_entity_key]
            if page_ids is not None:
                candidates = [(entity_id, page_id) for entity_id, page_id in candidates if page_id in page_ids]
        else:
            candidates = [(None, page_id) for page_id in (page_ids or [])]
        if len(candidates) == 1:
            link.target_entity_id, link.target_page_id = candidates[0]
            link.status = "resolved"
        else:
            link.target_entity_id = link.target_page_id = None
            link.status = "ambiguous" if candidates else "pending"


def save_page_context(db: Session, *, document_id: str, page_id: str, page_number: int,
                      sheet_number: str, title: str, width: int, height: int, dpi: float,
                      image_path: str | None = None, thumbnail_path: str | None = None,
                      scale: dict | None = None, text_source: str | None = None, texts=(),
                      categories=(), entities=(), references=(), status: str = PAGE_OK,
                      error: str | None = None, metadata: dict | None = None) -> None:
    """Replace one page's extracted rows and resolve its links within one caller-owned transaction."""
    if db.scalar(select(ContextDocument.id).where(ContextDocument.id == document_id).with_for_update()) is None:
        raise ValueError("Save the context document before saving its pages.")
    page = db.get(ContextPage, page_id)
    prior_text = (page.sheet_number, page.title, page.full_text) if page is not None else None
    old_sheet_key = ""
    affected_entities = set()
    if page is not None:
        if page.document_id != document_id or page.page_number != page_number:
            raise ValueError("A context page cannot change its source PDF or page number.")
        old_sheet_key = page.sheet_key
        affected_entities.update(db.execute(select(ContextEntity.kind, ContextEntity.value_key)
                                            .where(ContextEntity.page_id == page_id)).all())
        for model, condition in (
            (ContextReference, ContextReference.source_page_id == page_id),
            (ContextPageCategory, ContextPageCategory.page_id == page_id),
            (ContextEntity, ContextEntity.page_id == page_id),
            (ContextText, ContextText.page_id == page_id),
        ):
            db.execute(delete(model).where(condition))
    else:
        page = ContextPage(id=page_id, document_id=document_id, page_number=page_number)
        db.add(page)

    page.sheet_number = _clean(sheet_number or "")[:50]
    page.sheet_key = _sheet_key(page.sheet_number)
    page.title = _clean(title or "")[:255]
    page.width, page.height, page.dpi = width, height, dpi
    if image_path is not None:
        page.image_path = _clean(image_path)
    if thumbnail_path is not None:
        page.thumbnail_path = _clean(thumbnail_path)
    page.scale, page.text_source = _clean(scale), text_source
    page.status, page.error, page.details = status, _clean(error), _clean(metadata or {})
    text_ids: dict[int, str] = {}
    text_rows = []
    occurrences: Counter = Counter()
    for ordinal, item in enumerate(texts):
        content = _clean(item.get("text") or "")
        if not content.strip():
            continue
        source, kind = item.get("source") or text_source or "pdf", item.get("kind") or "line"
        box = item.get("box")
        identity = _uuid("text", page_id, source, kind, content, box)
        occurrence = occurrences[identity]
        occurrences[identity] += 1
        text_id = identity if occurrence == 0 else _uuid("text-occurrence", identity, occurrence)
        text_ids[ordinal] = text_id
        text_rows.append({
            "id": text_id, "page_id": page_id, "position": ordinal,
            "text": content, "search_text": _search_key(content), "box": box, "source": source, "kind": kind,
            "confidence": item.get("confidence", item.get("score")), "block_index": item.get("block_index"),
            "line_index": item.get("line_index"),
        })
    # Prefer complete OCR/PDF lines for reconstruction, avoiding a duplicate word copy.
    # Table rows repeat text that is already a line of the page, so they stay out of the reading copy.
    lines = [item["text"] for item in text_rows if item["kind"] not in ("word", "table_row")]
    page.full_text = "\n".join(lines or [item["text"] for item in text_rows])
    if prior_text is not None and prior_text != (page.sheet_number, page.title, page.full_text):
        db.execute(delete(ContextChunk).where(ContextChunk.page_id == page_id))
    db.flush()
    _write_asset(db, document_id, page_id, "page_image", image_path)
    _write_asset(db, document_id, page_id, "thumbnail", thumbnail_path)
    if text_rows:
        db.execute(insert(ContextText), text_rows)

    category_rows = {}
    links = {}
    for value in categories:
        item = {"kind": value} if isinstance(value, str) else value
        kind = _category_key(_clean(item["kind"]))
        category_id = _uuid("category", kind)
        category_rows[category_id] = {"id": category_id, "kind": kind}
        text_id = text_ids.get(item.get("text_index"))
        link_id = _uuid("page-category", page_id, category_id, text_id)
        links[link_id] = {"id": link_id, "page_id": page_id, "category_id": category_id, "text_id": text_id,
                          "evidence": _clean(item.get("evidence")), "confidence": item.get("confidence")}
    if category_rows:
        db.execute(_upsert(ContextCategory, db).on_conflict_do_nothing(index_elements=["id"]), list(category_rows.values()))
        db.execute(insert(ContextPageCategory), list(links.values()))

    entity_rows = {}
    for item in entities:
        kind, value = _category_key(_clean(item["kind"])), _clean(item.get("value") or item.get("label") or "")
        text_id, box = text_ids.get(item.get("text_index")), item.get("box")
        entity_id = _uuid("entity", page_id, kind, value, text_id, box)
        value_key = _link_key(value)[:300]
        entity_rows[entity_id] = {
            "id": entity_id, "document_id": document_id, "page_id": page_id, "text_id": text_id, "kind": kind,
            "value": value, "value_key": value_key, "box": box, "confidence": item.get("confidence"),
            "details": _clean(item.get("metadata") or {}),
        }
        affected_entities.add((kind, value_key))
    if entity_rows:
        db.execute(insert(ContextEntity), list(entity_rows.values()))

    reference_rows = {}
    for item in references:
        kind = _category_key(_clean(item["kind"]))
        target_sheet = _clean(item.get("target_sheet_number"))
        target_number = item.get("target_page_number")
        if item.get("target_page_index") is not None:
            target_number = item["target_page_index"] + 1
        entity_kind = _category_key(_clean(item["target_entity_kind"])) if item.get("target_entity_kind") else None
        entity_value = _clean(item.get("target_entity_value"))
        text_id, box = text_ids.get(item.get("text_index")), item.get("box")
        label, evidence = _clean(item.get("label")), _clean(item.get("evidence"))
        ref_id = _uuid("reference", page_id, kind, target_sheet, target_number, entity_kind, entity_value,
                       text_id, box, label, evidence)
        reference_rows[ref_id] = {
            "id": ref_id, "document_id": document_id, "source_page_id": page_id, "text_id": text_id, "kind": kind,
            "target_sheet_number": target_sheet, "target_sheet_key": _sheet_key(target_sheet)[:100] if target_sheet else None,
            "target_page_number": target_number, "target_entity_kind": entity_kind, "target_entity_value": entity_value,
            "target_entity_key": _link_key(entity_value)[:300] if entity_value else None,
            "label": label, "box": box, "evidence": evidence, "confidence": item.get("confidence"), "status": "pending",
        }
    if reference_rows:
        db.execute(insert(ContextReference), list(reference_rows.values()))
    _resolve_references(db, document_id, page, old_sheet_key, affected_entities)
    db.execute(update(ContextDocument).where(ContextDocument.id == document_id).values(updated_at=func.now()))


def document_summaries(db: Session, document_ids) -> list[dict]:
    ids = tuple(dict.fromkeys(document_ids))
    if not ids:
        return []
    counts = select(
        ContextPage.document_id.label("document_id"), func.count(ContextPage.id).label("saved"),
        func.sum(case((ContextPage.status == PAGE_OK, 1), else_=0)).label("ready"),
        func.sum(case((ContextPage.status == PAGE_NEEDS_OCR, 1), else_=0)).label("needs_ocr"),
        func.sum(case((ContextPage.status == PAGE_NO_TEXT, 1), else_=0)).label("no_text"),
        func.sum(case((ContextPage.status == PAGE_FAILED, 1), else_=0)).label("failed"),
    ).where(ContextPage.document_id.in_(ids)).group_by(ContextPage.document_id).subquery()
    rows = db.execute(select(ContextDocument, counts.c.saved, counts.c.ready, counts.c.needs_ocr, counts.c.failed,
                             counts.c.no_text)
                      .outerjoin(counts, counts.c.document_id == ContextDocument.id).where(ContextDocument.id.in_(ids)))
    by_id = {}
    for document, saved, ready, needs_ocr, failed, no_text in rows:
        status = "indexing"
        if saved and saved >= document.page_count:
            # "ready": every saved page is final (its text is saved, or it has none); "partial": some still need OCR.
            complete = (ready or 0) + (no_text or 0)
            status = "failed" if saved == failed else "ready" if complete == saved else "partial"
        by_id[document.id] = {
            "id": document.id, "document_id": document.id, "project_id": document.project_id, "filename": document.filename,
            "page_count": document.page_count, "saved_pages": saved or 0, "ready_pages": ready or 0,
            "needs_ocr_pages": needs_ocr or 0, "failed_pages": failed or 0, "status": status, "metadata": document.details,
            "created_at": document.created_at, "updated_at": document.updated_at,
            "original_pdf_id": _uuid("asset", document.id, "original_pdf") if document.original_path else None,
        }
    return [by_id[key] for key in ids if key in by_id]


def document_summary(db: Session, document_id: str) -> dict | None:
    return next(iter(document_summaries(db, (document_id,))), None)


def page_statuses(db: Session, document_id: str) -> dict[str, str]:
    return dict(db.execute(select(ContextPage.id, ContextPage.status).where(ContextPage.document_id == document_id)).all())


def stale_pages(db: Session, document_id: str, version: int) -> set[str]:
    """Pages saved by an older extractor, which would now find more information."""
    rows = db.execute(select(ContextPage.id, ContextPage.details).where(ContextPage.document_id == document_id))
    return {page_id for page_id, details in rows if int((details or {}).get("extractor_version") or 0) < version}


def _page_categories(db: Session, page_ids: list[str]) -> dict[str, list[dict]]:
    rows = db.execute(select(ContextPageCategory, ContextCategory.kind)
                      .join(ContextCategory, ContextCategory.id == ContextPageCategory.category_id)
                      .where(ContextPageCategory.page_id.in_(page_ids)).order_by(ContextCategory.kind, ContextPageCategory.id))
    matches = defaultdict(list)
    for category, kind in rows:
        matches[category.page_id].append({
            "id": category.id, "category_id": category.category_id, "kind": kind, "text_id": category.text_id,
            "evidence": category.evidence, "confidence": category.confidence,
        })
    return matches


def _page_row(page: ContextPage, categories: list[dict]) -> dict:
    return {
        "id": page.id, "document_id": page.document_id, "page_number": page.page_number,
        "sheet_number": page.sheet_number, "title": page.title, "status": page.status, "error": page.error,
        "text_source": page.text_source, "width": page.width, "height": page.height, "dpi": page.dpi,
        "scale": page.scale, "metadata": page.details, "categories": categories,
        "created_at": page.created_at, "updated_at": page.updated_at,
        "assets": [
            {"id": _uuid("asset", page.id, kind), "kind": kind}
            for kind, path in (("page_image", page.image_path), ("thumbnail", page.thumbnail_path)) if path
        ],
    }


def list_pages(db: Session, document_id: str, *, limit: int = 50, offset: int = 0) -> list[dict]:
    pages = db.scalars(select(ContextPage).options(defer(ContextPage.full_text)).where(ContextPage.document_id == document_id)
                       .order_by(ContextPage.page_number).limit(limit).offset(offset)).all()
    categories = _page_categories(db, [page.id for page in pages])
    return [_page_row(page, categories[page.id]) for page in pages]


def _text_row(record: ContextText) -> dict:
    return {
        "id": record.id, "page_id": record.page_id, "position": record.position, "text": record.text,
        "box": record.box, "source": record.source, "kind": record.kind, "confidence": record.confidence,
        "block_index": record.block_index, "line_index": record.line_index,
    }


def page_detail(db: Session, document_id: str, page_id: str, *, limit: int = 100, offset: int = 0) -> dict | None:
    page = db.scalar(select(ContextPage).where(ContextPage.id == page_id, ContextPage.document_id == document_id))
    if page is None:
        return None
    texts = db.scalars(select(ContextText).where(ContextText.page_id == page_id).order_by(ContextText.position)
                       .limit(limit).offset(offset)).all()
    entities = db.scalars(select(ContextEntity).where(ContextEntity.page_id == page_id)
                          .order_by(ContextEntity.kind, ContextEntity.id)).all()
    references = db.scalars(select(ContextReference).where(ContextReference.source_page_id == page_id)
                            .order_by(ContextReference.kind, ContextReference.id)).all()
    return {
        **_page_row(page, _page_categories(db, [page_id])[page_id]), "full_text": page.full_text,
        "texts": [_text_row(row) for row in texts],
        "text_count": db.scalar(select(func.count(ContextText.id)).where(ContextText.page_id == page_id)),
        "entities": [{"id": row.id, "kind": row.kind, "value": row.value, "text_id": row.text_id,
                      "box": row.box, "confidence": row.confidence, "metadata": row.details} for row in entities],
        "references": [{
            "id": row.id, "kind": row.kind, "source_page_id": row.source_page_id, "text_id": row.text_id,
            "target_page_id": row.target_page_id, "target_page_number": row.target_page_number,
            "target_sheet_number": row.target_sheet_number, "target_entity_id": row.target_entity_id,
            "target_entity_kind": row.target_entity_kind, "target_entity_value": row.target_entity_value,
            "status": row.status, "label": row.label, "box": row.box, "evidence": row.evidence,
            "confidence": row.confidence,
        } for row in references],
    }


SHEET_RELATION_KINDS = ("printed_sheet_reference", "section_reference", "pdf_page_link")


def sheet_relations(db: Session, document_ids, *, page_id: str | None = None) -> list[dict]:
    """Which sheet points to which: callouts ("3/A-300"), section marks, "SEE SHEET X" and the PDF's own page links.

    Pass the PDFs of one project that are in use (not archived). With `page_id`, only the relations from or to that page.
    A sheet named in another of these PDFs (a set uploaded in parts) is resolved here when exactly one page has that
    number; links within one PDF are resolved when they are saved. `status` is resolved, ambiguous (several pages have
    the number) or pending (no page has it)."""
    ids = (document_ids,) if isinstance(document_ids, str) else tuple(document_ids)
    if not ids:
        return []
    pages = {row.id: row for row in db.execute(
        select(ContextPage.id, ContextPage.document_id, ContextPage.page_number, ContextPage.sheet_number,
               ContextPage.sheet_key).where(ContextPage.document_id.in_(ids)))}
    by_sheet = defaultdict(list)
    for row in pages.values():
        by_sheet[row.sheet_key].append(row.id)
    statement = select(ContextReference).where(ContextReference.document_id.in_(ids),
                                               ContextReference.kind.in_(SHEET_RELATION_KINDS))
    if page_id is not None:
        if page_id not in pages:
            return []
        mine = [ContextReference.source_page_id == page_id, ContextReference.target_page_id == page_id]
        if pages[page_id].sheet_key:
            mine.append(ContextReference.target_sheet_key == pages[page_id].sheet_key)
        statement = statement.where(or_(*mine))

    found = []
    for link in db.scalars(statement.execution_options(populate_existing=True)):
        source = pages.get(link.source_page_id)
        target_id, status = link.target_page_id, link.status
        if status == "pending" and link.target_sheet_key:
            matches = by_sheet.get(link.target_sheet_key, [])
            if len(matches) == 1:
                target_id, status = matches[0], "resolved"
            elif matches:
                status = "ambiguous"
        target = pages.get(target_id)
        if source is None or (page_id is not None and page_id not in (source.id, target_id)):
            continue
        found.append({
            "kind": link.kind, "status": status, "label": link.label, "box": link.box, "evidence": link.evidence,
            "source_document_id": source.document_id, "source_page_id": source.id,
            "source_page_number": source.page_number, "source_sheet_number": source.sheet_number,
            "target_document_id": target.document_id if target else None, "target_page_id": target_id,
            "target_page_number": target.page_number if target else link.target_page_number,
            "target_sheet_number": target.sheet_number if target else link.target_sheet_number,
        })
    return sorted(found, key=lambda row: (ids.index(row["source_document_id"]), row["source_page_number"], row["kind"],
                                          row["target_sheet_number"] or "", row["label"] or ""))


def search_document(db: Session, document_ids, query: str, *, category: str | None = None,
                    limit: int = 100, offset: int = 0) -> list[dict]:
    ids = (document_ids,) if isinstance(document_ids, str) else tuple(document_ids)
    q = _search_key(_clean(query))
    if not ids or not q:
        return []
    exact = ContextText.search_text.contains(q, autoescape=True)
    # Preserve punctuated drawing IDs and allow substring lookups. Multiword prose can use the GIN index.
    if db.get_bind().dialect.name == "postgresql" and re.fullmatch(r"\w+(?: \w+)+", q):
        dictionary = literal_column("'simple'")
        match = func.to_tsvector(dictionary, ContextText.search_text).op("@@")(func.plainto_tsquery(dictionary, q))
    else:
        entity = select(ContextEntity.id).where(ContextEntity.text_id == ContextText.id,
                                               ContextEntity.page_id == ContextPage.id,
                                               ContextEntity.value_key == _link_key(q)).exists()
        match = or_(exact, entity)
    statement = select(ContextText, ContextPage.document_id, ContextPage.page_number, ContextPage.sheet_number,
                       ContextPage.title).join(ContextPage, ContextPage.id == ContextText.page_id).where(
        ContextPage.document_id.in_(ids), match,
    )
    if category:
        statement = statement.where(select(ContextPageCategory.id)
                                    .join(ContextCategory, ContextCategory.id == ContextPageCategory.category_id)
                                    .where(ContextPageCategory.page_id == ContextPage.id,
                                           ContextCategory.kind == _category_key(category)).exists())
    hits = db.execute(statement.order_by(ContextPage.document_id, ContextPage.page_number, ContextText.position)
                      .limit(limit).offset(offset))
    return [{**_text_row(row), "document_id": document_id, "page_number": page_number,
             "sheet_number": sheet_number, "title": title} for row, document_id, page_number, sheet_number, title in hits]


def delete_document(db: Session, document_id: str) -> None:
    db.execute(delete(ContextDocument).where(ContextDocument.id == document_id))


def delete_project(db: Session, project_id: str) -> None:
    db.execute(delete(ContextDocument).where(ContextDocument.project_id == project_id))
