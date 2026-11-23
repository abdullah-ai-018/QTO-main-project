"""The people a project's team has added to it. They log in with the email and password the creator chose for them
and see only this project."""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import hash_password, require_editor
from app.core.db import get_db
from app.core.deps import get_project
from app.models import ProjectMember, User
from app.schemas import MAX_PROJECT_MEMBERS, MemberIn, MemberOut

router = APIRouter(tags=["team"])


def _team_only(user: User) -> None:
    if user.role == "member":
        raise HTTPException(403, "Only the team that owns the account can change a project's members")


def _members(db: Session, project_id: str) -> list[User]:
    return (db.query(User).join(ProjectMember, ProjectMember.user_id == User.id)
            .filter(ProjectMember.project_id == project_id).order_by(ProjectMember.created_at).all())


@router.get("/projects/{project_id}/members", response_model=list[MemberOut])
def list_members(project_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    get_project(db, project_id, user)
    return _members(db, project_id)


@router.post("/projects/{project_id}/members", response_model=MemberOut, status_code=201)
def add_member(project_id: str, body: MemberIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    _team_only(user)
    project = get_project(db, project_id, user)
    if len(_members(db, project.id)) >= MAX_PROJECT_MEMBERS:
        raise HTTPException(409, f"A project can have up to {MAX_PROJECT_MEMBERS} added people")
    email = body.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "That email is already registered. Use a different email for this person.")
    member = User(org_id=project.org_id, email=email, name=body.name.strip(), role="member",
                  password_hash=hash_password(body.password))
    db.add(member)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=member.id))
    db.commit()
    return member


@router.delete("/projects/{project_id}/members/{user_id}", status_code=204)
def remove_member(project_id: str, user_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    _team_only(user)
    project = get_project(db, project_id, user)
    link = db.query(ProjectMember).filter_by(project_id=project.id, user_id=user_id).first()
    if not link:
        raise HTTPException(404, "Member not found")
    person = db.get(User, user_id)
    db.delete(link)
    db.flush()
    if person and person.role == "member" and not db.query(ProjectMember).filter_by(user_id=user_id).first():
        db.delete(person)  # they were created for this project only
    db.commit()
    return Response(status_code=204)
