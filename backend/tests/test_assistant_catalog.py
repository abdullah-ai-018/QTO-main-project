"""How many wall types" and "list them" are answered from the saved catalog itself, not guessed by the model."""

from app.services.ai import qto_assistant as qa


def test_the_catalog_question_is_recognised_in_english_and_hindi_roman():
    assert qa._CATALOG_QUESTION.search("GCG project mein kitne wall types hain?")
    assert qa._CATALOG_QUESTION.search("list all wall types")
    assert qa._CATALOG_QUESTION.search("how many partition types")
    assert not qa._CATALOG_QUESTION.search("Wall type 1C kahan use hui hai")
    assert not qa._CATALOG_QUESTION.search("what is the height of 1C")


def test_an_empty_project_says_no_wall_types_are_saved(monkeypatch):
    from app.services.ai import wall_workflow as ww

    monkeypatch.setattr(ww, "_sheet_rows", lambda db, **kw: _Rows([]))
    monkeypatch.setattr(ww, "_type_rows", lambda rows: [])
    text = qa._catalog_text(_NoConditions(), "project")
    assert text.startswith("**No wall types are saved for this project yet.**")


class _NoConditions:
    """A database session with no wall conditions in it."""

    def query(self, *args):
        return self

    def filter(self, *args):
        return self

    def order_by(self, *args):
        return self

    def all(self):
        return []


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows
