"""Independent database sessions for extracted document context."""

from threading import Lock

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings
from app.core.pg_session import connect_args_for


class ContextBase(DeclarativeBase):
    pass


FOREIGN_KEY_INDEXES = (
    ("context_entities", "text_id"), ("context_page_categories", "text_id"), ("context_references", "text_id"),
    ("context_references", "target_page_id"), ("context_references", "target_entity_id"),
)
ContextSessionLocal = sessionmaker(expire_on_commit=False)
_engine = None
_initialize_lock = Lock()


def init_context_database() -> bool:
    """Create the additive context schema on first use, independently of the takeoff database."""
    global _engine
    if not settings.context_database_url:
        return False
    if _engine is not None:
        return True
    with _initialize_lock:
        if _engine is not None:
            return True
        from app.services.context import models  # noqa: F401 - register context tables

        context = make_url(settings.context_database_url)
        main = make_url(settings.database_url)
        if (context.get_backend_name(), context.host, context.port or 5432, context.database) == (
            main.get_backend_name(), main.host, main.port or 5432, main.database
        ):
            raise SQLAlchemyError("Document context requires a separate database.")
        postgres = context.get_backend_name() == "postgresql"
        connect_args = connect_args_for(
            settings.context_database_url, idle_in_transaction_s=settings.db_idle_in_transaction_timeout_s,
            statement_s=settings.context_db_statement_timeout_s, lock_s=settings.db_lock_timeout_s,
        )
        if postgres:
            connect_args["connect_timeout"] = 4
        engine = create_engine(context, pool_pre_ping=True, pool_timeout=5, connect_args=connect_args)
        if context.get_backend_name() == "sqlite":
            @event.listens_for(engine, "connect")
            def use_foreign_keys(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")

        try:
            with engine.begin() as connection:
                if postgres:
                    connection.execute(text("SELECT pg_advisory_xact_lock(1100121135)"))
                ContextBase.metadata.create_all(connection)
                if postgres:
                    # create_all never adds an index to a table that already exists. Without these, every delete of
                    # a text or entity row scans the tables that point at it (ON DELETE SET NULL) and hits the timeout.
                    for table, column in FOREIGN_KEY_INDEXES:
                        connection.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column} ON {table} ({column})"))
        except Exception:
            engine.dispose()
            raise
        ContextSessionLocal.configure(bind=engine)
        _engine = engine
    return True
