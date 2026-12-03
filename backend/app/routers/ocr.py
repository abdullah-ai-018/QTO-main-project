"""OCR state of each page, and a retry the estimator can ask for one page at a time (the read runs in the worker)."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_sheet
from app.models import User, WallPage
from app.schemas import OcrPageOut, OcrRetryOut
from app.services.documents import ocr_fallback
from app.worker import retry_page_ocr_task

router = APIRouter(tags=["ocr"])
log = logging.getLogger(__name__)


@router.get("/sheets/{sheet_id}/ocr", response_model=OcrPageOut)
def read_ocr(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The OCR state of this page: read, read from cache, skipped, timed out or could not read, with the reason."""
    sheet = get_sheet(db, sheet_id, user)
    return OcrPageOut(sheet_id=sheet.id, ocr=ocr_fallback.page_state(db.get(WallPage, sheet.id)))


@router.post("/sheets/{sheet_id}/ocr/retry", status_code=202, response_model=OcrRetryOut)
def retry_ocr(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Queue one OCR read of this page with the longer retry limit. Returns 202 at once; the read runs in the worker.
    The cache file is replaced only if the new read finds words, and the page's state is updated when it ends."""
    sheet = get_sheet(db, sheet_id, user)
    if not settings.ocr_enabled:
        raise HTTPException(409, "OCR is turned off on this server, so this page cannot be read again.")
    page = db.query(WallPage).filter(WallPage.sheet_id == sheet.id).with_for_update().first()
    if page is None:
        page = WallPage(sheet_id=sheet.id)
        db.add(page)
    if (ocr_fallback.page_state(page) or {}).get("pending"):
        db.rollback()
        raise HTTPException(409, "OCR is already reading this page. Wait for it to finish.")
    prior = {key: value for key, value in (page.ocr or {}).items() if key != "pending_until"}
    ocr_fallback.mark_pending(page, settings.ocr_retry_timeout_s)
    db.commit()  # saved before the task is queued, so the worker and the page list see the same state
    try:
        task = retry_page_ocr_task.delay(sheet.id)
    except (BrokerError, OSError) as exc:
        log.error("Could not queue the OCR retry for sheet %s (%s)", sheet.id, type(exc).__name__)
        page.ocr = prior or None
        db.commit()
        raise HTTPException(503, "Could not reach the worker to read this page. Try again.")
    db.refresh(page)
    return OcrRetryOut(sheet_id=sheet.id, task_id=str(task.id), state="queued",
                       ocr=ocr_fallback.page_state(page))
