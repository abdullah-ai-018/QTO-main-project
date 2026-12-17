"""The same plan uploaded again replaces the earlier copy: hidden everywhere, kept in the database."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet
from app.services.documents.pdf_processing import archive_replaced
from app.services.takeoff.materials import legend_sides


def _db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    org = Organization(name="o")
    db.add(org)
    db.flush()
    db.add(Project(id="p", org_id=org.id, name="P"))
    db.commit()
    return db


def _plan(db, fid, name, digest, pages=2):
    plan = PlanFile(id=fid, project_id="p", filename=name, path=f"/x/{fid}.pdf", sha256=digest, page_count=pages)
    db.add(plan)
    for i in range(pages):
        db.add(Sheet(id=f"{fid}-{i}", project_id="p", file_id=fid, page_index=i, image_path="i", thumb_path="t", width=10, height=10, dpi=150))
    db.commit()
    return plan


def test_same_content_or_same_name_archives_the_old_copy():
    db = _db()
    _plan(db, "a", "plans.pdf", "h1")
    _plan(db, "other", "keep.pdf", "h9")
    new = _plan(db, "b", "renamed.pdf", "h1")
    assert archive_replaced(db, new) == 1
    db.commit()
    live = {p.id for p in db.query(PlanFile).filter(PlanFile.archived_at.is_(None))}
    assert live == {"other", "b"}
    assert db.query(Sheet).filter(Sheet.archived_at.is_(None)).count() == 4  # 2 of "other" + 2 of "b"
    assert db.query(Sheet).filter(Sheet.file_id == "a").count() == 2  # still stored

    again = _plan(db, "c", "keep.pdf", "h5")
    assert archive_replaced(db, again) == 1


def test_replace_pdf_archives_the_picked_pdf_only_when_the_new_one_is_ready(monkeypatch, tmp_path):
    """"Replace PDF" with a different file: the old PDF stays in use while the new one is read, and if the new one
    fails the old one is kept. Only a ready replacement hides it."""
    from app.services.documents import pdf_processing as pp

    monkeypatch.setattr(pp.settings, "storage_dir", str(tmp_path))

    db = _db()
    _plan(db, "old", "plans-v1.pdf", "h1")
    new = _plan(db, "new", "plans-v2.pdf", "h2")
    new.replaces_id = "old"
    db.commit()
    live = lambda: {p.id for p in db.query(PlanFile).filter(PlanFile.archived_at.is_(None))}  # noqa: E731
    assert live() == {"old", "new"}  # uploaded, not read yet: nothing hidden

    class _NoClose:
        def __init__(self, session):
            self.session = session

        def __getattr__(self, name):
            return getattr(self.session, name)

        def close(self):
            pass

    monkeypatch.setattr(pp, "SessionLocal", lambda: _NoClose(db))

    def broken(*args, **kwargs):
        raise RuntimeError("cannot open")

    monkeypatch.setattr(pp.fitz, "open", broken)
    try:
        pp.process_file("new")
    except (RuntimeError, ValueError):  # the check at the start of process_file refuses the unreadable file
        pass
    assert db.get(PlanFile, "new").status == "failed"
    assert live() == {"old", "new"}  # the failed replacement hid nothing

    assert archive_replaced(db, db.get(PlanFile, "new")) == 1  # what process_file does once the new PDF is ready
    db.commit()
    assert live() == {"new"}
    assert db.query(Sheet).filter(Sheet.file_id == "old", Sheet.archived_at.is_(None)).count() == 0


def test_legend_sides_reads_each_side_or_asks():
    each = legend_sides('TWO LAYERS OF 5/8" TYPE \'X\' GWB ON EACH SIDE OF 3 5/8" METAL STUDS', 2)
    assert each == [{"material": '5/8" Type X GWB', "layers": 2}] * 2
    one = legend_sides('ONE LAYER OF 5/8" GWB ON KITCHENETTE SIDE OF WALL', 2)
    assert one[0]["layers"] == 1 and one[1] == {"material": None, "layers": 0}
    assert legend_sides("PARTITION, STUDS AT 16 O.C.", 2) == [None, None]


def test_clear_heights_are_split_into_deck_and_ceiling():
    from app.services.ai import assistant_retrieval as r

    def option(kind, value, room="", frm="1ST FL."):
        return {"kind": kind, "value": value, "from": frm, "to": "2ND FL.", "line": "", "room": room, "sheet": "A-301", "page": 24}

    options = [option("floor_to_floor", "14'-10\""), option("clear_height", "14'-1\"", "RETAIL STORES"),
               option("clear_height", "13'-8\"", "LOBBY"), option("clear_height", "8'-0\"", "BATH")]
    r._name_clear_heights(options)
    assert [o.get("role") for o in options[1:]] == ["deck", "deck", "ceiling"]
    assert r._feet("9'-6 3/4\"") == 9.5625
