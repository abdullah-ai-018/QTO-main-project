"""Postgres session limits for the application's connections (idle transactions, statements, lock waits).

The limits are passed as libpq options, so every connection the pool opens carries them. Other databases (the SQLite
engines the tests use) get no connect arguments.
"""

from sqlalchemy.engine import make_url


def session_options(*, idle_in_transaction_s: float, statement_s: float, lock_s: float) -> str:
    """libpq options string, e.g. '-c idle_in_transaction_session_timeout=60000 -c ...' (values in milliseconds)."""
    values = {
        "idle_in_transaction_session_timeout": idle_in_transaction_s,
        "statement_timeout": statement_s,
        "lock_timeout": lock_s,
    }
    return " ".join(f"-c {name}={int(seconds * 1000)}" for name, seconds in values.items())


def connect_args_for(url: str, *, idle_in_transaction_s: float, statement_s: float, lock_s: float) -> dict:
    """SQLAlchemy connect_args that apply the session limits to a Postgres URL; {} for any other database."""
    if make_url(url).get_backend_name() != "postgresql":
        return {}
    return {"connect_timeout": 4, "options": session_options(idle_in_transaction_s=idle_in_transaction_s, statement_s=statement_s,
                                       lock_s=lock_s)}
