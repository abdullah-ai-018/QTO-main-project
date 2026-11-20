from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.context_db import ContextBase
from app.core.db import Base, get_db
from app.models import Organization, PlanFile, Project, Sheet, User
from app.routers import document_context
from app.services.context import store


def test_context_routes_search_only_current_projects_files_and_return_source_evidence(monkeypatch):
    app_engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    context_engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(app_engine)
    ContextBase.metadata.create_all(context_engine)
    app_session = sessionmaker(bind=app_engine)
    context_session = sessionmaker(bind=context_engine)
    user = User(id="estimator", org_id="org-a", email="estimator@example.test", password_hash="unused")

    with app_session.begin() as db:
        db.add_all([Organization(id="org-a", name="QTO"), Organization(id="org-b", name="Other")])
        db.add_all([
            Project(id="project-a", org_id="org-a", name="Plans"),
            Project(id="project-peer", org_id="org-a", name="Other plans"),
            Project(id="project-b", org_id="org-b", name="Other organization"),
        ])
        db.add_all([
            PlanFile(id="file-a", project_id="project-a", filename="plan.pdf", path="/private/plan.pdf", page_count=2, status="ready"),
            PlanFile(id="file-old", project_id="project-a", filename="old.pdf", path="/private/old.pdf", page_count=1, status="ready"),
            PlanFile(id="file-peer", project_id="project-peer", filename="peer.pdf", path="/private/peer.pdf", page_count=1, status="ready"),
            PlanFile(id="file-b", project_id="project-b", filename="other.pdf", path="/private/other.pdf", page_count=1, status="ready"),
        ])
        db.add_all([
            Sheet(id="sheet-a", file_id="file-a", project_id="project-a", page_index=0, number="A-101",
                  title="Floor plan", width=1000, height=600, dpi=120, image_path="/private/image", thumb_path="/private/thumb"),
            Sheet(id="sheet-detail", file_id="file-a", project_id="project-a", page_index=1, number="A-401",
                  title="Details", width=1000, height=600, dpi=120, image_path="/private/image", thumb_path="/private/thumb"),
            Sheet(id="sheet-b", file_id="file-b", project_id="project-b", page_index=0, number="B-101",
                  title="Other", width=1000, height=600, dpi=120, image_path="/private/image", thumb_path="/private/thumb"),
        ])

    with context_session.begin() as db:
        for file_id, project_id, count in (
            ("file-a", "project-a", 2), ("file-peer", "project-peer", 1), ("file-b", "project-b", 1),
            ("orphan", "project-a", 1),
        ):
            store.ensure_document(db, document_id=file_id, project_id=project_id, filename="test.pdf", page_count=count,
                                  original_path="/private/context.pdf")
        store.save_page_context(
            db, document_id="file-a", page_id="sheet-a", page_number=1, sheet_number="A-101", title="Floor plan",
            width=1000, height=600, dpi=120, text_source="pdf", categories=["floor_plan"],
            image_path="/private/context.png", thumbnail_path="/private/context-thumb.png",
            texts=[{"text": "WT-11 gypsum wall", "box": [10, 20, 50, 60], "source": "pdf"},
                   {"text": "SEE SHEET A-401", "source": "pdf"}],
            references=[{"kind": "sheet_reference", "target_sheet_number": "A-401", "text_index": 1}],
        )
        store.save_page_context(
            db, document_id="file-a", page_id="sheet-detail", page_number=2, sheet_number="A-401", title="Details",
            width=1000, height=600, dpi=120, status="needs_ocr",
        )
        for file_id, page_id in (("file-peer", "sheet-peer"), ("file-b", "sheet-b"), ("orphan", "sheet-orphan")):
            store.save_page_context(
                db, document_id=file_id, page_id=page_id, page_number=1, sheet_number="A-101", title="Other",
                width=1000, height=600, dpi=120, texts=[{"text": "WT-11 private result", "source": "pdf"}],
            )

    def app_db():
        with app_session() as db:
            yield db

    monkeypatch.setattr(document_context, "init_context_database", lambda: True)
    monkeypatch.setattr(document_context, "ContextSessionLocal", context_session)
    app = FastAPI()
    app.include_router(document_context.router)
    app.dependency_overrides[get_db] = app_db
    app.dependency_overrides[get_current_user] = lambda: user

    with TestClient(app) as client:
        project_context = client.get("/projects/project-a/document-context").json()
        summaries = {item["document_id"]: item for item in project_context["documents"]}
        assert set(summaries) == {"file-a", "file-old"}
        assert summaries["file-a"]["status"] == "partial"
        assert summaries["file-a"]["saved_pages"] == 2
        assert summaries["file-a"]["needs_ocr_pages"] == 1
        assert summaries["file-a"]["original_pdf_id"]
        assert summaries["file-old"]["status"] == "unindexed"

        results = client.get("/projects/project-a/document-context/search", params={"q": "WT-11"}).json()
        assert [(row["text"], row["page_id"], row["box"]) for row in results["hits"]] == [
            ("WT-11 gypsum wall", "sheet-a", [10, 20, 50, 60]),
        ]
        assert results["hits"][0]["id"]
        assert client.get("/projects/project-a/document-context/search", params={"q": "WT-11", "file_id": "file-peer"}).status_code == 404
        assert client.get("/projects/project-b/document-context/search", params={"q": "WT-11"}).status_code == 404

        pages = client.get("/files/file-a/document-context", params={"limit": 1}).json()
        assert [row["id"] for row in pages["pages"]] == ["sheet-a"]
        assert pages["next_offset"] == 1
        assert pages["pages"][0]["categories"][0]["kind"] == "floor_plan"
        assert {row["kind"] for row in pages["pages"][0]["assets"]} == {"page_image", "thumbnail"}
        assert len({row["id"] for row in pages["pages"][0]["assets"]}) == 2
        assert "/private/" not in str(pages)
        assert client.get("/files/file-b/document-context").status_code == 404

        detail = client.get("/sheets/sheet-a/document-context", params={"limit": 1}).json()
        assert detail["next_offset"] == 1
        assert detail["texts"][0]["text"] == "WT-11 gypsum wall"
        assert detail["references"][0]["target_page_id"] == "sheet-detail"
        assert detail["references"][0]["status"] == "resolved"
        assert detail["assets"] == pages["pages"][0]["assets"]
        assert "/private/" not in str(detail)
        assert "full_text" not in detail
        assert "gypsum wall" in client.get("/sheets/sheet-a/document-context", params={"include_full_text": True}).json()["full_text"]
        assert client.get("/sheets/sheet-b/document-context").status_code == 404

        monkeypatch.setattr(document_context, "init_context_database", lambda: False)
        assert client.get("/projects/project-a/document-context").status_code == 503
        assert client.get("/projects/project-b/document-context").status_code == 404
