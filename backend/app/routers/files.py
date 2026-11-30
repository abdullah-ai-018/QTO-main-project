import hashlib
import os

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_file, get_project
from app.models import PlanFile, User, uid
from app.schemas import PlanFileOut
from app.services.documents import revisions
from app.services.documents.pdf_processing import check_pdf
from app.worker import index_document_context_task, process_file_task

router = APIRouter(tags=["files"])
CHUNK = 1024 * 1024


@router.post("/projects/{project_id}/files", response_model=PlanFileOut, status_code=201)
async def upload_file(project_id: str, file: UploadFile, replaces: str | None = None, db: Session = Depends(get_db),
                      user: User = Depends(require_editor)):
    """Upload a PDF. With `replaces` (the id of a PDF of this project) it takes that PDF's place, but only once it has
    been read: until then the old PDF stays in use, and if the new one fails the old one is simply kept."""
    get_project(db, project_id, user)
    if replaces is not None:
        old = db.get(PlanFile, replaces)
        if old is None or old.project_id != project_id or old.archived_at is not None:
            raise HTTPException(404, "The PDF to replace was not found in this project")
    name = os.path.basename(file.filename or "plans.pdf")
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are supported")

    fid = uid()
    folder = os.path.join(settings.storage_dir, "projects", project_id, "files")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{fid}.pdf")
    limit = settings.max_upload_mb * CHUNK
    size = 0
    digest = hashlib.sha256()
    try:
        with open(path, "wb") as out:
            first = True
            while chunk := await file.read(CHUNK):
                if first and not chunk.startswith(b"%PDF"):
                    raise HTTPException(400, "This file is not a valid PDF")
                first = False
                size += len(chunk)
                digest.update(chunk)
                if size > limit:
                    raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "File is empty")
    except HTTPException:
        os.remove(path)
        raise

    pages, problem = check_pdf(path)
    if problem:
        os.remove(path)
        raise HTTPException(400, problem)

    # This exact PDF was read here before (still in use, or deleted / replaced since): bring that copy back with all
    # its work instead of reading it again, so the estimator carries on where the work stopped.
    seen = revisions.earlier_copy(db, project_id, digest.hexdigest())
    if seen is not None:
        os.remove(path)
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
        return seen

    # The copy this upload replaces (same content, same name, or the PDF picked for "Replace PDF") is archived by the
    # worker once this one is ready (pdf_processing.archive_replaced), never before: a failed upload loses nothing.
    f = PlanFile(id=fid, project_id=project_id, filename=name, path=path, size_bytes=size, page_count=pages,
                 sha256=digest.hexdigest(), replaces_id=replaces)
    db.add(f)
    db.commit()
    process_file_task.delay(fid, user.id)
    return f


@router.get("/projects/{project_id}/files", response_model=list[PlanFileOut])
def list_files(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    return (db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None))
            .order_by(PlanFile.created_at).all())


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
