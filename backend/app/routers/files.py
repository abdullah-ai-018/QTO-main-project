import os

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_file, get_project
from app.models import PlanFile, Sheet, User, uid
from app.schemas import PlanFileOut
from app.worker import process_file_task

router = APIRouter(tags=["files"])
CHUNK = 1024 * 1024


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
    try:
        with open(path, "wb") as out:
            first = True
            while chunk := await file.read(CHUNK):
                if first and not chunk.startswith(b"%PDF"):
                    raise HTTPException(400, "This file is not a valid PDF")
                first = False
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "File is empty")
    except HTTPException:
        os.remove(path)
        raise

    f = PlanFile(id=fid, project_id=project_id, filename=name, path=path, size_bytes=size)
    db.add(f)
    db.commit()
    process_file_task.delay(fid)
    return f


@router.get("/projects/{project_id}/files", response_model=list[PlanFileOut])
def list_files(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    return (db.query(PlanFile).filter(PlanFile.project_id == project_id)
            .order_by(PlanFile.created_at).all())


@router.delete("/files/{file_id}", status_code=204)
def delete_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    f = get_file(db, file_id, user)
    paths = [f.path]
    for s in db.query(Sheet).filter(Sheet.file_id == f.id):
        paths += [s.image_path, s.thumb_path]
    db.delete(f)
    db.commit()
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass
    return Response(status_code=204)
