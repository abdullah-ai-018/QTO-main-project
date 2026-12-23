import hashlib
import logging
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.services.documents.housekeeping import disk_state
from app.core.deps import get_file, get_project
from app.models import PlanFile, User, uid
from app.schemas import PlanFileOut
from app.services.documents import ocr_fallback, revisions
from app.services.documents.pdf_processing import check_pdf, processing_state
from app.worker import index_document_context_task, process_file_task

router = APIRouter(tags=["files"])
log = logging.getLogger(__name__)
CHUNK = 1024 * 1024
NAME_CHARS = 200  # the stored file name column is 300 characters; leave room for the copy's own suffixes


def pdf_file_name(raw: str | None) -> str:
    """The name to show for an uploaded file. Clients send the file name only, but a Windows path (with backslashes) or a
    very long name must not break the upload: the folder part is dropped on either kind of separator, control
    characters are removed and the name is kept within the column size. A name with no extension gets .pdf (the
    content is checked separately); any other extension is returned as it is and refused by the caller."""
    name = re.split(r"[\\/]", raw or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip().strip(".").strip()
    if not name:
        return "plans.pdf"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, "pdf"
    if ext.lower() != "pdf":
        return name[:NAME_CHARS]
    suffix = f".{ext}"
    if len(stem) + len(suffix) > NAME_CHARS:
        stem = stem[: NAME_CHARS - len(suffix)]
    return f"{stem}{suffix}"


@router.post("/projects/{project_id}/files", response_model=PlanFileOut, status_code=201)
def upload_file(project_id: str, file: UploadFile, replaces: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(require_editor)):
    """Upload a PDF. With `replaces` (the id of a PDF of this project) it takes that PDF's place, but only once it has
    been read: until then the old PDF stays in use, and if the new one fails the old one is simply kept."""
    get_project(db, project_id, user)
    if replaces is not None:
        old = db.get(PlanFile, replaces)
        if old is None or old.project_id != project_id or old.archived_at is not None:
            raise HTTPException(404, "The PDF to replace was not found in this project")
    name = pdf_file_name(file.filename)
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are supported")

    if settings.min_free_disk_mb > 0 and disk_state()["free_mb"] < settings.min_free_disk_mb:
        raise HTTPException(507, "The server is nearly out of disk space, so this PDF was not accepted. "
                                 "Free some space or contact the administrator.")
    fid = uid()
    folder = os.path.join(settings.storage_dir, "projects", project_id, "files")
    os.makedirs(folder, exist_ok=True)
    path = Path(folder, f"{fid}.pdf")
    limit = settings.max_upload_mb * CHUNK
    size = 0
    digest = hashlib.sha256()
    try:
        # The sync route keeps PDF parsing, disk writes and database calls off the event loop.
        with path.open("wb") as out:
            while chunk := file.file.read(CHUNK):
                # The PDF header may follow a few bytes of junk (the spec allows it and readers accept it).
                if not size and b"%PDF" not in chunk[:1024]:
                    raise HTTPException(400, "This file is not a valid PDF")
                size += len(chunk)
                digest.update(chunk)
                if size > limit:
                    raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "File is empty")
        pages, problem = check_pdf(str(path))
        if problem:
            raise HTTPException(400, problem)
        checksum = digest.hexdigest()
        seen = revisions.earlier_copy(db, project_id, checksum)
        if seen is None:
            # The renderer archives the older PDF when the new one is ready.
            f = PlanFile(id=fid, project_id=project_id, filename=name, path=str(path), size_bytes=size,
                         page_count=pages, sha256=checksum, replaces_id=replaces)
            db.add(f)
            db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise

    if seen is not None:
        path.unlink()
        was_hidden = seen.archived_at is not None
        walls = revisions.restore(db, seen)
        if replaces and replaces != seen.id:
            old = db.get(PlanFile, replaces)
            if old is not None and old.archived_at is None:
                revisions.archive(db, old)
        db.commit()
        db.refresh(seen)
        seen.restored = "restored" if was_hidden else "already_here"
        seen.restored_walls = walls
        _set_processing(db, [seen])
        return seen

    try:
        process_file_task.delay(fid, user.id)
    except (BrokerError, OSError) as exc:
        log.warning("Could not dispatch PDF %s (%s)", fid, type(exc).__name__)
        message = "The rendering worker could not be reached. Upload the PDF again to retry."
        changed = db.query(PlanFile).filter_by(id=fid, status="uploaded").update(
            {PlanFile.status: "failed", PlanFile.error: message}, synchronize_session=False,
        )
        db.commit()
        if changed:
            raise HTTPException(503, message) from exc
        db.refresh(f)
    return f


def _set_processing(db: Session, files: list[PlanFile]) -> None:
    """Each file's processing gate (processing_done and its steps), for the status the client shows."""
    for f in files:
        state = processing_state(db, f)
        f.processing_done = state["processing_done"]
        f.processing_steps = state["steps"]


@router.get("/projects/{project_id}/files", response_model=list[PlanFileOut])
def list_files(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    files = (db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None))
             .order_by(PlanFile.created_at).all())
    waiting = ocr_fallback.waiting_counts(db, [f.id for f in files])
    for f in files:
        f.ocr_pending = waiting.get(f.id, 0)
    _set_processing(db, files)
    return files


@router.get("/projects/{project_id}/processing")
def project_processing(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The project's processing gate: shared PDF steps plus independent per-trade processing pipelines."""
    from app.services.documents.trade_processing import aggregate_project_trades
    from app.trades import registry

    project = get_project(db, project_id, user)
    files = (db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None))
             .order_by(PlanFile.created_at).all())
    states = [(f, processing_state(db, f)) for f in files]
    file_entries = [
        {
            "file_id": f.id,
            "filename": f.filename,
            "processing_done": state["processing_done"],
            "shared_done": state["shared_done"],
            "shared_steps": state["shared_steps"],
            "trade_pipelines": state["trade_pipelines"],
            "steps": state["steps"],
            "blocking": state["blocking"],
        }
        for f, state in states
    ]
    trades_summary = aggregate_project_trades(project, file_entries)
    shared_done = all(entry["shared_done"] for entry in file_entries)
    return {
        "processing_done": all(entry["processing_done"] for entry in file_entries),
        "shared_done": shared_done,
        "selected_trades": [m.key for m in registry.of_project(project)],
        "trades": trades_summary,
        "files": file_entries,
    }


@router.post("/files/{file_id}/trades/{trade}/retry", status_code=202)
def retry_trade_processing(file_id: str, trade: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Retry a failed or incomplete trade-specific processing pipeline without re-running shared PDF rendering or other trades."""
    from app.services.documents.trade_processing import retry_trade_job

    plan = get_file(db, file_id, user)
    job = retry_trade_job(db, plan, trade, user.id)
    return {"status": job.status, "trade": job.trade, "file_id": job.file_id, "attempts": job.attempts}


@router.post("/projects/{project_id}/processing/retry", status_code=202)
def retry_project_trade_processing(
    project_id: str,
    trade: str | None = None,
    file_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Retry failed/incomplete trade-specific jobs across a project (or specific trade/file)."""
    from app.services.documents.trade_processing import retry_trade_job
    from app.trades import registry

    project = get_project(db, project_id, user)
    q = db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None), PlanFile.status == "ready")
    if file_id:
        q = q.filter(PlanFile.id == file_id)
    files = q.order_by(PlanFile.created_at).all()
    targets = [trade] if trade else [m.key for m in registry.of_project(project)]
    queued: list[dict] = []
    for f in files:
        for t in targets:
            job = retry_trade_job(db, f, t, user.id)
            queued.append({"file_id": f.id, "trade": t, "status": job.status, "attempts": job.attempts})
    return {"queued": queued}


@router.post("/files/{file_id}/document-context/retry", status_code=202)
def retry_document_context(file_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    plan = get_file(db, file_id, user)
    if plan.status != "ready":
        raise HTTPException(409, "Wait for the PDF to finish rendering before indexing its context.")
    if not settings.context_database_url:
        raise HTTPException(503, "Document context storage is unavailable.")
    try:
        index_document_context_task.delay(plan.id)
    except (BrokerError, OSError) as exc:
        raise HTTPException(503, "The context indexing worker could not be reached.") from exc
    return {"status": "queued"}


@router.delete("/files/{file_id}", status_code=204)
def delete_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Remove a PDF from the project. It is archived, not erased: uploading the same PDF again brings it back with its
    analysis, scales, heights and traced walls, so work is never lost by a wrong click."""
    f = get_file(db, file_id, user)
    revisions.archive(db, f)
    db.commit()
    return Response(status_code=204)
