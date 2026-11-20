"""Independent database sessions for extracted document context."""

from threading import Lock

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class ContextBase(DeclarativeBase):
    pass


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
        connect_args = {"connect_timeout": 4, "options": "-c statement_timeout=15000"} if postgres else {}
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
        except Exception:
            engine.dispose()
            raise
        ContextSessionLocal.configure(bind=engine)
        _engine = engine
    return True
