"""Write and read project facts. The callers commit; a fact is written in the same transaction as the change it records."""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models import ProjectFact, ProjectFactEvent


def sheet_key(sheet) -> str:
    """A sheet is named by its printed number so the fact survives a re-upload; the id is the fallback."""
    return ((sheet.number or "").strip() or sheet.id)[:100]  # the column holds 100 characters


def record(db: Session, project_id: str, subject_type: str, subject_key: str, key: str, value, *,
           source: str = "estimator", by: str | None = None, status: str = "confirmed",
           evidence: dict | None = None) -> ProjectFact:
    """Set the current fact (project, subject, key). Same value and status again changes nothing."""
    fact = (db.query(ProjectFact).filter_by(project_id=project_id, subject_type=subject_type,
                                            subject_key=subject_key, key=key).one_or_none())
    now = datetime.now(timezone.utc)
    confirmed = status == "confirmed"
    if fact is None:
        fact = ProjectFact(project_id=project_id, subject_type=subject_type, subject_key=subject_key, key=key,
                           value=value, source=source, status=status, evidence=evidence, revision=1,
                           confirmed_by=by if confirmed else None, confirmed_at=now if confirmed else None)
        db.add(fact)
        db.flush()
        old = None
    elif fact.value == value and fact.status == status:
        return fact
    else:
        old = fact.value
        fact.value, fact.source, fact.status, fact.evidence = value, source, status, evidence
        fact.revision = (fact.revision or 1) + 1
        fact.confirmed_by, fact.confirmed_at = (by, now) if confirmed else (None, None)
    db.add(ProjectFactEvent(project_id=project_id, fact_id=fact.id, subject_type=subject_type,
                            subject_key=subject_key, key=key, old=old, new=value, by=by))
    return fact


def clear(db: Session, project_id: str, subject_type: str, subject_key: str, key: str, by: str | None = None) -> None:
    """The estimator removed a decision (for example "back to one height"): record the removal and drop the fact."""
    fact = (db.query(ProjectFact).filter_by(project_id=project_id, subject_type=subject_type,
                                            subject_key=subject_key, key=key).one_or_none())
    if fact is None:
        return
    db.add(ProjectFactEvent(project_id=project_id, fact_id=fact.id, subject_type=subject_type,
                            subject_key=subject_key, key=key, old=fact.value, new=None, by=by))
    db.delete(fact)


def facts_for(db: Session, project_id: str, subject_type: str | None = None, subject_key: str | None = None) -> list[ProjectFact]:
    query = db.query(ProjectFact).filter(ProjectFact.project_id == project_id)
    if subject_type:
        query = query.filter(ProjectFact.subject_type == subject_type)
    if subject_key:
        query = query.filter(ProjectFact.subject_key == subject_key)
    return query.order_by(ProjectFact.subject_type, ProjectFact.subject_key, ProjectFact.key).all()
