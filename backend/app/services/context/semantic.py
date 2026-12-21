"""Meaning search for the chatbot (the "vector" half of a hybrid search).

Each page's saved text is cut into short chunks (whole printed lines, about 700 characters, in reading order). Each
chunk gets an embedding: a list of numbers that places text with a similar meaning close together. A question is
embedded the same way, and the chunks closest to it (cosine similarity) are the pages that talk about the same thing,
even when they use other words ("sheetrock" and "gypsum board", "how tall" and "floor to floor").

The keyword search stays: it is exact for tags, sheet numbers and printed values. The two are merged in
assistant_retrieval.gather_evidence. The vectors live in the context database as JSON and are compared in memory: a
plan set is a few thousand chunks, which takes milliseconds.
"""

import logging
import uuid
from types import SimpleNamespace

import httpx
import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.ai.llm import AIError
from app.services.ai import llm
from app.services.context.models import ContextChunk, ContextDocument, ContextPage, ContextText

log = logging.getLogger(__name__)

CHUNK_CHARS = 700
BATCH = 90                # chunks per embedding request
MIN_SCORE = 0.45          # below this a chunk is not about the question
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"


def configured() -> bool:
    return bool(settings.gemini_api_key) and not settings.ai_mock


def _embed(texts: list[str], task: str) -> tuple[list[list[float]], dict]:
    """Embedding vectors for the texts, and the usage to book (provider, model, input tokens)."""
    model = settings.embedding_model
    from app.services.ai.budget import require_priced
    require_priced("gemini", model)
    vectors, tokens, calls, estimated = [], 0, 0, False

    def recorded_usage():
        return {"provider": "gemini", "model": model, "input_tokens": tokens, "output_tokens": 0,
                "calls": calls, "input_tokens_estimated": estimated}

    try:
        for start in range(0, len(texts), BATCH):
            batch = texts[start:start + BATCH]
            body = {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": text}]}, "taskType": task,
                                  "outputDimensionality": settings.embedding_dims} for text in batch]}
            try:
                reply = llm.http_post(URL.format(model=model), headers={"x-goog-api-key": settings.gemini_api_key},
                                      json=body, timeout=60)
            except httpx.HTTPError as exc:
                raise AIError(f"The embedding service could not be reached ({type(exc).__name__}).") from exc
            if reply.status_code != 200:
                raise AIError(f"The embedding service answered {reply.status_code}.")
            try:
                data = reply.json()
            except ValueError as exc:
                raise AIError("The embedding service returned invalid JSON.") from exc
            if not isinstance(data, dict):
                raise AIError("The embedding service returned an invalid answer.")
            calls += 1
            usage = data.get("usageMetadata") or {}
            printed_tokens = usage.get("promptTokenCount") or usage.get("totalTokenCount")
            estimated = estimated or printed_tokens is None
            tokens += int(printed_tokens if printed_tokens is not None else sum(max(1, len(t) // 4) for t in batch))
            found = [item.get("values") or [] for item in data.get("embeddings") or []]
            if len(found) != len(batch) or any(not _valid_vector(values) for values in found):
                raise AIError("The embedding service returned incomplete or invalid vectors.")
            vectors += found
    except AIError as exc:
        if calls:
            exc.usage = recorded_usage()
        raise
    return vectors, recorded_usage()


def _chunks(lines: list[str]) -> list[str]:
    chunks, current = [], ""
    for line in lines:
        line = " ".join(line.split())
        if not line:
            continue
        if current and len(current) + len(line) + 1 > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current} {line}".strip() if current else line[:CHUNK_CHARS * 2]
    if current:
        chunks.append(current)
    return chunks


def snapshot(context: Session, document_ids: list[str]) -> dict:
    """One request's source text and vectors, checked against the current page, model and dimensions."""
    pages = context.execute(select(ContextPage.id, ContextPage.document_id, ContextPage.page_number,
                                   ContextPage.sheet_number, ContextPage.title)
                            .where(ContextPage.document_id.in_(document_ids))).all()
    by_page = {page.id: {"document_id": page.document_id, "page_number": page.page_number,
                         "head": " ".join(part for part in (f"Sheet {page.sheet_number}" if page.sheet_number else "",
                                                              page.title or "", f"page {page.page_number}") if part),
                         "lines": []} for page in pages}
    # PostgreSQL returns one ordered text array per page, avoiding tens of thousands of ORM result rows on big sets.
    # JSON aggregation preserves each row boundary and all table text; chunking and freshness checks stay identical.
    if context.get_bind().dialect.name == "postgresql":
        ordered = aggregate_order_by(ContextText.text, ContextText.position, ContextText.id)
        for page_id, lines in context.execute(select(ContextText.page_id, func.json_agg(ordered))
                                              .where(ContextText.page_id.in_(by_page))
                                              .group_by(ContextText.page_id)):
            by_page[page_id]["lines"] = lines
    else:
        for page_id, text in context.execute(select(ContextText.page_id, ContextText.text)
                                             .where(ContextText.page_id.in_(by_page))
                                             .order_by(ContextText.page_id, ContextText.position, ContextText.id)):
            by_page[page_id]["lines"].append(text)
    for page in by_page.values():
        page["texts"] = [f"{page['head']}: {text}" for text in _chunks(page.pop("lines"))]
    rows = context.execute(select(ContextChunk.id, ContextChunk.page_id, ContextChunk.page_number,
                                   ContextChunk.document_id, ContextChunk.position, ContextChunk.text, ContextChunk.embedding)
                           .where(ContextChunk.document_id.in_(document_ids),
                                  ContextChunk.model == settings.embedding_model)
                           .execution_options(yield_per=64))
    grouped = {}
    for row in rows:
        # Retain compact float32 vectors, not thousands of Python float objects per chunk. Streaming bounds the
        # transient JSON decoding memory; a large plan set no longer keeps both representations in memory.
        chunk = SimpleNamespace(**{**row._mapping, "embedding": _as_vector(row.embedding)})
        grouped.setdefault(row.page_id, []).append(chunk)
    ready = set()
    for page_id, group in grouped.items():
        page = by_page.get(page_id)
        if page is None or len(group) != len(page["texts"]):
            continue
        group.sort(key=lambda row: row.position)
        if any(row.position != position or row.text != page["texts"][position]
               or row.document_id != page["document_id"] or row.page_number != page["page_number"]
               or row.embedding is None for position, row in enumerate(group)):
            continue
        ready.add(page_id)
    return {"pages": by_page, "rows": [row for page_id in by_page if page_id in ready for row in grouped[page_id]], "ready": ready}


def _valid_vector(value) -> bool:
    return _as_vector(value) is not None


def _as_vector(value):
    if not isinstance(value, list) or len(value) != settings.embedding_dims or any(type(n) not in (int, float) for n in value):
        return None
    with np.errstate(over="ignore", invalid="ignore"):
        vector = np.asarray(value, dtype=np.float32)
    return vector if np.isfinite(vector).all() and np.any(vector) else None


def embed_document(context: Session, document_id: str) -> dict | None:
    """Embed changed/incomplete pages; never replace a page with results for older source text."""
    state = snapshot(context, [document_id])
    pending = {page_id: page for page_id, page in state["pages"].items()
               if page["texts"] and page_id not in state["ready"]}
    todo = [(page_id, position, text) for page_id, page in pending.items()
            for position, text in enumerate(page["texts"])]
    if not todo:
        return None
    # No read transaction or row lock waits on a remote provider.
    context.commit()
    vectors, usage = _embed([text for _, _, text in todo], "RETRIEVAL_DOCUMENT")
    if len(vectors) != len(todo) or any(not _valid_vector(vector) for vector in vectors):
        error = AIError("The embedding service returned invalid vector dimensions or values.")
        error.usage = usage
        raise error
    # save_page_context takes this same lock; validate then publish in a short transaction.
    context.execute(select(ContextDocument.id).where(ContextDocument.id == document_id).with_for_update())
    current = snapshot(context, [document_id])
    unchanged = {page_id for page_id, page in pending.items()
                 if current["pages"].get(page_id, {}).get("texts") == page["texts"]
                 and page_id not in current["ready"]}
    context.execute(delete(ContextChunk).where(ContextChunk.page_id.in_(unchanged)))
    saved = []
    for (page_id, position, text), vector in zip(todo, vectors):
        if page_id not in unchanged:
            continue
        saved.append(ContextChunk(id=str(uuid.uuid4()), document_id=document_id, page_id=page_id,
                                   page_number=pending[page_id]["page_number"], position=position, text=text,
                                   embedding=[round(value, 6) for value in vector], model=settings.embedding_model))
    context.add_all(saved)
    context.commit()
    return {**usage, "chunks": len(saved)}


def missing(context: Session, document_ids: list[str], *, state: dict | None = None) -> list[str]:
    """Documents with a readable page whose current model/text/dimensions need embedding."""
    state = state if state is not None else snapshot(context, document_ids)
    return sorted({page["document_id"] for page_id, page in state["pages"].items()
                   if page["texts"] and page_id not in state["ready"]})


def search(context: Session, document_ids: list[str], question: str, limit: int = 6, *,
           state: dict | None = None) -> tuple[list[dict], dict | None]:
    """Only current, complete page embeddings may supply evidence; keyword search remains available."""
    state = state if state is not None else snapshot(context, document_ids)
    rows = state["rows"]
    if not rows or not question.strip():
        return [], None
    [query], usage = _embed([question], "RETRIEVAL_QUERY")
    if not _valid_vector(query):
        error = AIError("The embedding service returned invalid query dimensions or values.")
        error.usage = usage
        raise error
    matrix = np.asarray([row.embedding for row in rows], dtype=np.float32)
    vector = np.asarray(query, dtype=np.float32)
    scores = matrix @ vector / (np.linalg.norm(matrix, axis=1) * np.linalg.norm(vector) + 1e-9)
    best = []
    for index in np.argsort(-scores):
        if scores[index] < MIN_SCORE or len(best) >= limit:
            break
        row = rows[int(index)]
        best.append({"page_id": row.page_id, "page_number": row.page_number, "document_id": row.document_id,
                     "text": row.text, "score": round(float(scores[index]), 4)})
    return best, usage


def embed_saved_pdf(file_id: str) -> None:
    """Embed a PDF's saved pages after they are indexed, and book the cost as an ai_runs row (kind "embeddings")."""
    from app.core.context_db import ContextSessionLocal, init_context_database
    from app.core.db import SessionLocal
    from app.models import AiRun, PlanFile
    from app.services.ai.pricing import estimate_cost

    from app.services.ai.budget import company_lock, exhausted
    from app.models import Project

    if not configured() or not init_context_database():
        return
    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        if plan is None:
            return
        org_id = db.query(Project.org_id).filter_by(id=plan.project_id).scalar()
        with company_lock(db, org_id):
            if exhausted(db, org_id):
                log.warning("Meaning search deferred PDF %s: daily AI budget exhausted", file_id)
                return
            from app.services.ai import spend_guard

            if spend_guard.reached(db, org_id):
                log.warning("Meaning search deferred PDF %s: daily AI limit reached", file_id)
                return
            usage, failed = None, False
            try:
                with ContextSessionLocal() as context:
                    usage = embed_document(context, file_id)
            except AIError as exc:
                failed, usage = True, getattr(exc, "usage", None)
                log.warning("Meaning search could not embed PDF %s (%s)", file_id, type(exc).__name__)
            if not usage:
                return
            db.add(AiRun(project_id=plan.project_id, file_id=file_id, kind="embeddings",
                         status="failed" if failed else "done", model=usage["model"],
                         input_tokens=usage["input_tokens"], output_tokens=0,
                         cost_usd=estimate_cost("gemini", usage["model"], usage["input_tokens"], 0),
                         result={"chunks": usage.get("chunks", 0), "calls": usage.get("calls", 1),
                                 "input_tokens_estimated": usage.get("input_tokens_estimated", False)}))
            db.commit()
