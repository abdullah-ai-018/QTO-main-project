import hashlib
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_file, get_project
from app.models import PlanFile, Sheet, User, uid
from app.schemas import PlanFileOut
from app.services.documents.pdf_processing import check_pdf
from app.worker import index_document_context_task, process_file_task

router = APIRouter(tags=["files"])
CHUNK = 1024 * 1024


def archive_replaced(db: Session, new: PlanFile) -> int:
    """The same plan uploaded again replaces the earlier copy: that copy (same content or same file name) and its pages are
    hidden everywhere but stay in the database with their traced walls, so nothing is lost and nothing shows twice."""
    same = [PlanFile.sha256 == new.sha256, PlanFile.filename == new.filename]
    old = (db.query(PlanFile).filter(PlanFile.project_id == new.project_id, PlanFile.id != new.id,
                                     PlanFile.archived_at.is_(None), or_(*same)).all())
    now = datetime.now(timezone.utc)
    for plan in old:
        plan.archived_at = now
        db.query(Sheet).filter(Sheet.file_id == plan.id).update({Sheet.archived_at: now}, synchronize_session=False)
    return len(old)


@router.post("/projects/{project_id}/files", response_model=PlanFileOut, status_code=201)
async def upload_file(project_id: str, file: UploadFile, db: Session = Depends(get_db),
                      user: User = Depends(require_editor)):
    get_project(db, project_id, user)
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

    f = PlanFile(id=fid, project_id=project_id, filename=name, path=path, size_bytes=size, page_count=pages,
                 sha256=digest.hexdigest())
    db.add(f)
    archive_replaced(db, f)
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
    from app.services.context.indexing import remember_context_deletion, request_context_cleanup

    f = get_file(db, file_id, user)
    paths = [f.path]
    for s in db.query(Sheet).filter(Sheet.file_id == f.id):
        paths += [s.image_path, s.thumb_path]
    remember_context_deletion(db, "document", file_id)
    db.delete(f)
    db.commit()
    request_context_cleanup()
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass
    return Response(status_code=204)
