from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings
from app.core.pg_session import connect_args_for

engine = create_engine(
    settings.database_url, pool_pre_ping=True, pool_timeout=5,
    connect_args=connect_args_for(settings.database_url, idle_in_transaction_s=settings.db_idle_in_transaction_timeout_s,
                                  statement_s=settings.db_statement_timeout_s, lock_s=settings.db_lock_timeout_s),
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
