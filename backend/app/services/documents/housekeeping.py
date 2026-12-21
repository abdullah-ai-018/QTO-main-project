"""Keeping the stack from getting stuck or full.

* A PDF whose task was lost (the queue was emptied by a Redis restart) is queued again; one a worker abandoned is marked
  failed so the estimator can upload it again instead of waiting for ever.
* AI jobs a worker never finished are released (the same rule enqueue() already applies when a new job is started).
* Clean-view pictures are made again on demand, so old ones are removed.
* Disk: free space is checked and logged, files nothing points to are reported (never deleted), and, only when
  ARCHIVE_RETENTION_DAYS is set, PDFs that were replaced or deleted long ago are removed completely.

Every function here is safe to run again at any time and never touches a PDF that is in use."""

import logging
import os
import shutil
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core import limits
from app.core.config import settings
from app.models import AiRun, PlanFile, Sheet

log = logging.getLogger(__name__)
ORPHAN_MIN_AGE_S = 7 * 86400  # a file nothing points to is reported only after this long
STALE_TEMP_S = 3600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(moment: datetime | None) -> datetime | None:
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _dispatch(file_id: str) -> None:
    from app.worker import process_file_task

    process_file_task.delay(file_id, None)


def requeue_lost_uploads(db: Session, now: datetime | None = None, dispatch=None) -> int:
    """Queue the reading of a PDF again when it has stayed "uploaded" for stuck_uploaded_after_s and no worker holds it.
    At most once an hour per PDF; a second copy of the task that runs later does nothing (see process_file_task)."""
    now = now or _now()
    cutoff = now - timedelta(seconds=settings.stuck_uploaded_after_s)
    queued = 0
    for plan in db.query(PlanFile).filter(PlanFile.status == "uploaded", PlanFile.archived_at.is_(None)).all():
        created = _aware(plan.created_at)
        if created is None or created >= cutoff or limits.task_lock_held(f"process_file:{plan.id}"):
            continue
        if limits.task_lock(f"requeue:{plan.id}", 3600) is None:
            continue
        try:
            (dispatch or _dispatch)(plan.id)
            queued += 1
            log.warning("PDF %s had waited %s s without being read; queued it again", plan.id, settings.stuck_uploaded_after_s)
        except Exception:  # noqa: BLE001 - the broker is down: try again at the next round
            log.warning("Could not queue PDF %s again", plan.id)
    return queued


def fail_abandoned_processing(db: Session, now: datetime | None = None) -> int:
    """Mark a PDF failed when it has been "processing" for stuck_processing_after_s since upload and no worker holds it."""
    now = now or _now()
    cutoff = now - timedelta(seconds=settings.stuck_processing_after_s)
    failed = 0
    for plan in db.query(PlanFile).filter(PlanFile.status == "processing", PlanFile.archived_at.is_(None)).all():
        created = _aware(plan.created_at)
        if created is None or created >= cutoff or limits.task_lock_held(f"process_file:{plan.id}"):
            continue
        changed = (db.query(PlanFile).filter_by(id=plan.id, status="processing")
                   .update({PlanFile.status: "failed",
                            PlanFile.error: "Reading this PDF was interrupted. Upload it again."},
                           synchronize_session=False))
        failed += changed
    db.commit()
    if failed:
        log.warning("Marked %s abandoned PDF(s) as failed", failed)
    return failed


def release_stuck_ai_runs(db: Session) -> int:
    """Fail AI runs a worker never finished, in every project (enqueue() does this for one project when a job starts)."""
    from app.routers.ai import STUCK_QUEUED, STUCK_RUNNING, clear_stuck

    now = _now()
    ids = [pid for (pid,) in db.query(AiRun.project_id).filter(or_(
        and_(AiRun.status == "running", AiRun.updated_at < now - STUCK_RUNNING),
        and_(AiRun.status == "queued", AiRun.updated_at < now - STUCK_QUEUED))).distinct()]
    released = sum(clear_stuck(db, pid) for pid in ids)
    db.commit()
    return released


def reap(db: Session) -> dict:
    """One round of the checks above."""
    return {"requeued": requeue_lost_uploads(db), "failed": fail_abandoned_processing(db),
            "ai_runs": release_stuck_ai_runs(db)}


# ---------------------------------------------------------------- disk

def _projects_dir(root: str | None = None) -> str:
    return os.path.join(root or settings.storage_dir, "projects")


def _sheet_files(root: str | None = None):
    base = _projects_dir(root)
    if not os.path.isdir(base):
        return
    for project in os.scandir(base):
        folder = os.path.join(project.path, "sheets")
        if project.is_dir() and os.path.isdir(folder):
            yield from (entry for entry in os.scandir(folder) if entry.is_file())


def prune_clean_cache(days: int | None = None, root: str | None = None) -> int:
    """Remove clean-view pictures that are of an older algorithm version, or have not been used for `days` days, and
    temporary files left by a crash. They are made again the next time somebody asks for them."""
    from app.services.documents.clean_view import CLEAN_VERSION

    days = settings.clean_cache_days if days is None else days
    current = f"_clean{CLEAN_VERSION}."
    now = time.time()
    removed = 0
    for entry in _sheet_files(root):
        name = entry.name
        if "_clean" not in name:
            continue
        age = now - entry.stat().st_mtime
        stale = ("_clean.tmp" in name or ".tmp." in name) and age > STALE_TEMP_S
        old_version = "_clean" in name and current not in name and ".tmp" not in name
        unused = days > 0 and age > days * 86400
        if stale or old_version or unused:
            try:
                os.remove(entry.path)
                removed += 1
            except OSError:
                pass
    return removed


def disk_state(root: str | None = None) -> dict:
    """Free and total space of the storage disk, in MB, and the free share in percent."""
    path = root or settings.storage_dir
    if not os.path.isdir(path):
        path = os.path.dirname(path) or "."
    usage = shutil.disk_usage(path)
    return {"free_mb": usage.free // 1_000_000, "total_mb": usage.total // 1_000_000,
            "free_pct": round(100 * usage.free / usage.total, 1) if usage.total else 100.0}


def warn_if_disk_low(root: str | None = None) -> dict:
    state = disk_state(root)
    if state["free_pct"] < 5:
        log.error("Storage disk is almost full: %s MB free (%s%%)", state["free_mb"], state["free_pct"])
    elif state["free_pct"] < 15:
        log.warning("Storage disk is getting full: %s MB free (%s%%)", state["free_mb"], state["free_pct"])
    return state


def report_orphans(db: Session, root: str | None = None) -> dict:
    """Count (never delete) page images and PDFs no database row points to, older than a week."""
    known = {path for (path,) in db.query(PlanFile.path)}
    for image, thumb in db.query(Sheet.image_path, Sheet.thumb_path):
        known.update((image, thumb))
    now = time.time()
    count, size = 0, 0
    for entry in _sheet_files(root):
        name = entry.name
        if "_clean" in name or name.endswith(("_ocr.json", "_ocr_engine.json")) or entry.path in known:
            continue
        if now - entry.stat().st_mtime > ORPHAN_MIN_AGE_S:
            count, size = count + 1, size + entry.stat().st_size
    if count:
        log.warning("%s file(s), %s MB, in storage are not used by any PDF (older than a week). Not deleted.",
                    count, size // 1_000_000)
    return {"files": count, "mb": size // 1_000_000}


def purge_archived(db: Session, days: int | None = None, now: datetime | None = None) -> int:
    """Remove, completely, PDFs that were replaced or deleted more than `days` days ago: their pictures and files on disk,
    their rows and the work traced on them (the document database is cleaned through its own queue). A removed PDF can no
    longer be restored; uploading the same file again starts it fresh. Off when days is 0."""
    from app.services.context.indexing import remember_context_deletion, request_context_cleanup

    days = settings.archive_retention_days if days is None else days
    if days <= 0:
        return 0
    cutoff = (now or _now()) - timedelta(days=days)
    purged = 0
    for plan in db.query(PlanFile).filter(PlanFile.archived_at.isnot(None), PlanFile.archived_at < cutoff).all():
        paths = [plan.path]
        for sheet in db.query(Sheet).filter(Sheet.file_id == plan.id):
            stem = os.path.splitext(sheet.image_path)[0]
            paths += [sheet.image_path, sheet.thumb_path, f"{stem}_ocr.json", f"{stem}_ocr_engine.json"]
            folder = os.path.dirname(sheet.image_path)
            base = os.path.basename(stem)
            if os.path.isdir(folder):
                paths += [os.path.join(folder, n) for n in os.listdir(folder) if n.startswith(f"{base}_clean")]
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
        remember_context_deletion(db, "document", plan.id)
        db.delete(plan)  # its sheets and the work on them go with it (ON DELETE CASCADE)
        purged += 1
    db.commit()
    if purged:
        request_context_cleanup()
        log.warning("Removed %s PDF(s) that were archived more than %s days ago", purged, days)
    return purged


def tidy(db: Session) -> dict:
    """The slow, once-in-a-while round: caches, disk check, orphan report, optional purge."""
    return {"clean_removed": prune_clean_cache(), "disk": warn_if_disk_low(), "orphans": report_orphans(db),
            "purged": purge_archived(db)}
