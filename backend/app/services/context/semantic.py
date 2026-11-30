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

import httpx
import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.ai.llm import AIError
from app.services.context.models import ContextChunk, ContextPage, ContextText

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
    vectors, tokens = [], 0
    for start in range(0, len(texts), BATCH):
        batch = texts[start:start + BATCH]
        body = {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": text}]}, "taskType": task,
                              "outputDimensionality": settings.embedding_dims} for text in batch]}
        try:
            reply = httpx.post(URL.format(model=model), headers={"x-goog-api-key": settings.gemini_api_key},
                               json=body, timeout=60)
        except httpx.HTTPError as exc:
            raise AIError(f"The embedding service could not be reached ({type(exc).__name__}).") from exc
        if reply.status_code != 200:
            raise AIError(f"The embedding service answered {reply.status_code}.")
        data = reply.json()
        found = [item.get("values") or [] for item in data.get("embeddings") or []]
        if len(found) != len(batch) or any(not values for values in found):
            raise AIError("The embedding service returned an incomplete answer.")
        vectors += found
        usage = data.get("usageMetadata") or {}
        tokens += int(usage.get("promptTokenCount") or usage.get("totalTokenCount") or sum(len(t) // 4 for t in batch))
    return vectors, {"provider": "gemini", "model": model, "input_tokens": tokens, "output_tokens": 0, "calls": 1}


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


def embed_document(context: Session, document_id: str) -> dict | None:
    """Cut every page of one PDF into chunks and embed the ones not embedded yet. Returns the usage, or None when there
    was nothing new to embed."""
    pages = context.execute(select(ContextPage.id, ContextPage.page_number, ContextPage.sheet_number, ContextPage.title)
                            .where(ContextPage.document_id == document_id)).all()
    done = set(context.scalars(select(ContextChunk.page_id).where(ContextChunk.document_id == document_id,
                                                                    ContextChunk.model == settings.embedding_model)
                               .distinct()).all())
    todo = []
    for page_id, page_number, sheet_number, title in pages:
        if page_id in done:
            continue
        lines = context.scalars(select(ContextText.text).where(ContextText.page_id == page_id)
                                .order_by(ContextText.position)).all()
        head = " ".join(part for part in (f"Sheet {sheet_number}" if sheet_number else "", title or "",
                                          f"page {page_number}") if part)
        for position, text in enumerate(_chunks(lines)):
            todo.append((page_id, page_number, position, f"{head}: {text}"))
    if not todo:
        return None
    vectors, usage = _embed([text for *_, text in todo], "RETRIEVAL_DOCUMENT")
    context.execute(delete(ContextChunk).where(ContextChunk.page_id.in_({page_id for page_id, *_ in todo})))
    context.add_all(ContextChunk(id=str(uuid.uuid4()), document_id=document_id, page_id=page_id, page_number=page_number,
                                 position=position, text=text, embedding=[round(v, 6) for v in vector],
                                 model=settings.embedding_model)
                    for (page_id, page_number, position, text), vector in zip(todo, vectors))
    context.commit()
    return {**usage, "chunks": len(todo)}


def missing(context: Session, document_ids: list[str]) -> list[str]:
    """The PDFs that have saved pages but no chunks yet (indexed before meaning search existed)."""
    with_pages = set(context.scalars(select(ContextPage.document_id).where(ContextPage.document_id.in_(document_ids))
                                     .distinct()).all())
    with_chunks = set(context.scalars(select(ContextChunk.document_id).where(ContextChunk.document_id.in_(document_ids))
                                      .distinct()).all())
    return sorted(with_pages - with_chunks)


def search(context: Session, document_ids: list[str], question: str, limit: int = 6) -> tuple[list[dict], dict | None]:
    """The chunks closest in meaning to the question, best first, each with its page; and the usage of the one
    embedding call (None when nothing was searched)."""
    rows = context.execute(select(ContextChunk.page_id, ContextChunk.page_number, ContextChunk.document_id,
                                  ContextChunk.text, ContextChunk.embedding)
                           .where(ContextChunk.document_id.in_(document_ids),
                                  ContextChunk.model == settings.embedding_model)).all()
    if not rows or not question.strip():
        return [], None
    [query], usage = _embed([question], "RETRIEVAL_QUERY")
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

    if not configured() or not init_context_database():
        return
    try:
        with ContextSessionLocal() as context:
            usage = embed_document(context, file_id)
    except AIError as exc:
        log.warning("Meaning search could not embed PDF %s: %s", file_id, exc)
        return
    if not usage:
        return
    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        if plan is None:
            return
        db.add(AiRun(project_id=plan.project_id, file_id=file_id, kind="embeddings", status="done", model=usage["model"],
                     input_tokens=usage["input_tokens"], output_tokens=0,
                     cost_usd=estimate_cost("gemini", usage["model"], usage["input_tokens"], 0),
                     result={"chunks": usage["chunks"]}))
        db.commit()
