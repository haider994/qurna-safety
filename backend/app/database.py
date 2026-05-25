"""Database engine and session."""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings

settings = get_settings()

_db_url = settings.resolved_database_url()
_connect_args = {"check_same_thread": False} if _db_url.startswith("sqlite") else {}

engine = create_engine(
    _db_url,
    connect_args=_connect_args,
    pool_pre_ping=True,
    future=True,
)

# SQLite does not enforce foreign key constraints (and therefore ON DELETE
# SET NULL / CASCADE) unless `PRAGMA foreign_keys = ON` is set per connection.
# Without this, deleting a driver leaves equipment rows pointing at a missing
# driver_id (or - with ORM cascade - silently deletes them). Enable FK
# enforcement so the model's declared ON DELETE behaviour actually applies.
if _db_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _record):  # type: ignore[no-redef]
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA foreign_keys=ON")
        finally:
            cur.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
