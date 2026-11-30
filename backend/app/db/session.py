"""Engine and session management.

SQLite specifics:
* WAL journal + busy timeout so the API can read while the worker writes.
* Foreign keys enforced (off by default in SQLite).
* pysqlite's implicit transaction handling is disabled and we emit BEGIN ourselves, so that
  `write_locked_session()` can issue `BEGIN IMMEDIATE`. That takes the database write lock at
  the *start* of the transaction — two workers allocating against the same PO balance are
  serialised instead of both reading the same "remaining" amount. On PostgreSQL the same code
  path uses `SELECT ... FOR UPDATE` on the PO row (see repositories in Phase 4).
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None
_ReadSession: sessionmaker[Session] | None = None


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.isolation_level = None  # we control BEGIN ourselves
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_S * 1000}")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn):  # noqa: ANN001
        conn.exec_driver_sql(conn.get_execution_options().get("sqlite_begin", "BEGIN"))


BUSY_TIMEOUT_S = 30  # how long a writer waits for the lock before giving up (never held across OCR / LLM calls)


def build_engine(url: str) -> Engine:
    is_sqlite = url.startswith("sqlite")
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": BUSY_TIMEOUT_S} if is_sqlite else {},
        pool_pre_ping=not is_sqlite,
        future=True,
    )
    if is_sqlite:
        _configure_sqlite(engine)
    return engine


def init_engine(url: str | None = None) -> Engine:
    """(Re)initialise the global engine. Tests call this with a temporary database URL.

    Two session kinds (they differ only on SQLite):
      * SessionLocal() — for work that WRITES (pipeline workers, services, mutating requests). On SQLite each
        transaction starts with BEGIN IMMEDIATE, i.e. takes the write lock first and waits its turn. A deferred
        transaction that reads and then writes fails *immediately* with "database is locked" if another
        connection committed in between (stale WAL snapshot; busy_timeout does not apply) — which is exactly
        what happened with two pipeline workers and concurrent uploads. Code never holds such a session open
        across slow work: it commits before OCR, LLM calls and before helpers that take their own lock.
      * ReadSession() — read-only work (GET requests, the live event stream): deferred, never blocks writers.
    """
    global _engine, _SessionLocal, _ReadSession
    if _engine is not None:
        _engine.dispose()
    _engine = build_engine(url or get_settings().database_url)
    writer = _engine.execution_options(sqlite_begin="BEGIN IMMEDIATE") if _engine.dialect.name == "sqlite" else _engine
    _SessionLocal = sessionmaker(bind=writer, expire_on_commit=False, future=True)
    _ReadSession = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        init_engine()
    assert _engine is not None
    return _engine


def SessionLocal() -> Session:  # noqa: N802 - factory, reads like a class
    if _SessionLocal is None:
        init_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


def ReadSession() -> Session:  # noqa: N802
    if _ReadSession is None:
        init_engine()
    assert _ReadSession is not None
    return _ReadSession()


def get_db() -> Iterator[Session]:
    """FastAPI dependency for read-only endpoints (deferred transactions; never blocks the pipeline)."""
    db = ReadSession()
    try:
        yield db
    finally:
        db.close()


def get_write_db() -> Iterator[Session]:
    """FastAPI dependency for endpoints that write (takes the write lock at transaction start on SQLite)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def write_locked_session() -> Iterator[Session]:
    """Transaction that holds the write lock from its first statement (SQLite BEGIN IMMEDIATE)."""
    engine = get_engine()
    bind = engine.execution_options(sqlite_begin="BEGIN IMMEDIATE") if engine.dialect.name == "sqlite" else engine
    db = Session(bind=bind, expire_on_commit=False, future=True)
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
