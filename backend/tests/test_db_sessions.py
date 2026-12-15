"""Postgres session limits reach every connection of both databases (idle transactions, statements, lock waits)."""
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url

from app.core import db, pg_session
from app.core.config import Settings, settings

PG = "postgresql+psycopg://drywall:drywall@db:5432/drywall"
PG_CONTEXT = "postgresql+psycopg://drywall_context:drywall_context@context-db:5432/drywall_context"

EXPECTED = "-c idle_in_transaction_session_timeout=60000 -c statement_timeout=120000 -c lock_timeout=5000"


def test_defaults_are_the_agreed_limits():
    assert settings.db_idle_in_transaction_timeout_s == 900
    assert settings.db_statement_timeout_s == 120
    assert settings.db_lock_timeout_s == 5
    assert settings.migrate_statement_timeout_s > settings.db_statement_timeout_s


def test_session_options_are_milliseconds_and_all_three_limits():
    options = pg_session.session_options(idle_in_transaction_s=60, statement_s=120, lock_s=5)
    assert options == EXPECTED


def test_postgres_urls_get_the_options_and_other_databases_get_none():
    args = pg_session.connect_args_for(PG, idle_in_transaction_s=60, statement_s=120, lock_s=5)
    assert args == {"connect_timeout": 4, "options": EXPECTED}
    assert pg_session.connect_args_for("sqlite://", idle_in_transaction_s=60, statement_s=120, lock_s=5) == {}


def test_context_database_keeps_its_own_statement_limit():
    args = pg_session.connect_args_for(PG_CONTEXT, idle_in_transaction_s=settings.db_idle_in_transaction_timeout_s,
                                       statement_s=settings.context_db_statement_timeout_s,
                                       lock_s=settings.db_lock_timeout_s)
    assert "statement_timeout=15000" in args["options"]
    assert "idle_in_transaction_session_timeout=900000" in args["options"]
    assert "lock_timeout=5000" in args["options"]


def test_limits_are_configurable_from_the_environment(monkeypatch):
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_S", "45")
    monkeypatch.setenv("DB_LOCK_TIMEOUT_S", "2")
    s = Settings(_env_file=None)
    assert s.db_statement_timeout_s == 45 and s.db_lock_timeout_s == 2


class _Reached(Exception):
    pass


def _captured_connect_args(engine) -> dict:
    """The connect arguments SQLAlchemy would pass to psycopg, read at connect time without a server."""
    seen = {}

    def capture(dialect, conn_rec, cargs, cparams):
        seen.update(cparams)
        raise _Reached

    event.listen(engine, "do_connect", capture)
    try:
        with pytest.raises(_Reached):
            engine.connect()
    finally:
        event.remove(engine, "do_connect", capture)
    return seen


def test_main_engine_connects_with_the_session_options():
    if make_url(settings.database_url).get_backend_name() != "postgresql":
        pytest.skip("main database is not Postgres")
    assert _captured_connect_args(db.engine).get("options") == EXPECTED.replace("=60000", "=900000")


def test_a_fresh_engine_built_the_same_way_carries_the_options():
    engine = create_engine(PG, connect_args=pg_session.connect_args_for(
        PG, idle_in_transaction_s=60, statement_s=120, lock_s=5))
    assert _captured_connect_args(engine)["options"] == EXPECTED
    engine.dispose()
