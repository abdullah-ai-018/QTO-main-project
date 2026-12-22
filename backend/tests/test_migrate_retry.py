"""The startup migration logs each step, retries a step that waits on a lock, and stops with a clear message."""
import contextlib
import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from app.core import migrate
from app.core.config import settings


class FakeOrig(Exception):
    def __init__(self, message, pgcode=None):
        super().__init__(message)
        self.pgcode = pgcode


def lock_timeout():
    return OperationalError("ALTER TABLE sheets ...", {}, FakeOrig("canceling statement due to lock timeout", "55P03"))


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(migrate.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(settings, "migrate_retry_delay_s", 0.5)
    monkeypatch.setattr(settings, "migrate_max_retries", 4)
    return slept


def test_a_lock_wait_is_retried_then_the_step_succeeds(no_sleep, caplog):
    calls = []

    def action():
        calls.append(1)
        if len(calls) < 3:
            raise lock_timeout()

    with caplog.at_level(logging.WARNING, logger=migrate.log.name):
        migrate._run_step("ALTER TABLE sheets", action)
    assert len(calls) == 3
    assert no_sleep == [0.5, 0.5]
    assert any("waiting for a lock" in r.getMessage() and "attempt 1 of 4" in r.getMessage() for r in caplog.records)


def test_after_the_retries_the_step_stops_with_a_message_naming_it(no_sleep):
    calls = []

    def action():
        calls.append(1)
        raise lock_timeout()

    with pytest.raises(migrate.MigrationError) as info:
        migrate._run_step("ALTER TABLE sheets ADD COLUMN x", action)
    assert len(calls) == 4
    message = str(info.value)
    assert "after 4 attempts" in message and "ALTER TABLE sheets ADD COLUMN x" in message
    assert "idle transaction" in message


def test_a_lost_connection_is_retried_too(no_sleep):
    calls = []

    def action():
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("SELECT 1", {}, FakeOrig("connection refused"))

    migrate._run_step("create missing tables", action)
    assert len(calls) == 2


def test_other_errors_are_not_retried(no_sleep):
    calls = []

    def action():
        calls.append(1)
        raise ValueError("bad statement")

    with pytest.raises(ValueError):
        migrate._run_step("x", action)
    assert calls == [1] and no_sleep == []


def test_migrate_runs_every_step_in_order_and_logs_each(monkeypatch, caplog):
    order = []
    monkeypatch.setattr(migrate, "Base", SimpleNamespace(metadata=SimpleNamespace(
        create_all=lambda engine: order.append("create tables"))))
    monkeypatch.setattr(migrate, "_run_statement", lambda sql: order.append(sql))
    monkeypatch.setattr(migrate, "_one_at_a_time", contextlib.nullcontext)  # the real lock needs PostgreSQL

    with caplog.at_level(logging.INFO, logger=migrate.log.name):
        migrate.migrate()

    assert order == ["create tables"] + migrate.STATEMENTS
    total = len(migrate.STATEMENTS) + 1
    assert f"Migration 1/{total}: create missing tables" in caplog.text
    assert f"Migration {total}/{total} done" in caplog.text


# Statements that are safe to run again without saying "IF NOT EXISTS", each with the reason it is safe. Keeping them
# listed here rather than loosening the rule means a careless new statement still fails this test.
IDEMPOTENT_WITHOUT_IF_NOT_EXISTS = {
    # Fills in the trades of projects made before the column existed. Re-running matches nothing: the rows it set are
    # no longer NULL.
    "UPDATE projects p SET trades": "only touches rows still NULL",
    # Setting the same default and the same NOT NULL again is a no-op in PostgreSQL.
    "ALTER TABLE projects ALTER COLUMN trades SET DEFAULT": "setting the same default twice changes nothing",
    "ALTER TABLE projects ALTER COLUMN trades SET NOT NULL": "the column is already NOT NULL the second time",
}


def test_statements_are_all_idempotent():
    for sql in migrate.STATEMENTS:
        if any(sql.lstrip().startswith(start) for start in IDEMPOTENT_WITHOUT_IF_NOT_EXISTS):
            continue
        assert "IF NOT EXISTS" in sql, sql


def test_every_listed_exception_is_still_in_the_migration():
    """An exception left behind after its statement is gone would quietly excuse a future statement."""
    for start in IDEMPOTENT_WITHOUT_IF_NOT_EXISTS:
        assert any(sql.lstrip().startswith(start) for sql in migrate.STATEMENTS), start


def test_the_project_trades_backfill_runs_after_the_column_it_reads():
    """On a database from before trades existed, reading classifications.trade too early stops the app from starting."""
    at = {name: next(i for i, sql in enumerate(migrate.STATEMENTS) if sql.lstrip().startswith(start))
          for name, start in (("column", "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS trade "),
                              ("backfill", "UPDATE projects p SET trades"))}
    assert at["column"] < at["backfill"]
