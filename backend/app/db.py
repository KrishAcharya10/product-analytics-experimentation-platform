"""Database engine and the tiny SQL migration runner.

Schema is defined in versioned SQL files (backend/sql/NNN_*.sql) instead of ORM
models: the analytical layer is mostly hand-written SQL, and keeping DDL in SQL
makes indexes, JSONB columns and schemas explicit. SQLAlchemy is used for
connection pooling and parameter binding.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from app.config import get_settings

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"

_engines: dict[str, Engine] = {}


def get_engine(url: str | None = None) -> Engine:
    url = url or get_settings().database_url
    if url not in _engines:
        _engines[url] = create_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True, future=True)
    return _engines[url]


@contextmanager
def connect(url: str | None = None) -> Iterator[Connection]:
    """A transactional connection: commits on success, rolls back on error."""
    with get_engine(url).begin() as conn:
        yield conn


def migrate(url: str | None = None) -> list[str]:
    """Apply any SQL migration files that have not been applied yet."""
    applied_now: list[str] = []
    with connect(url) as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS ops"))
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS ops.schema_migrations ("
            " version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        ))
        conn.execute(text("SELECT pg_advisory_xact_lock(4242)"))
        done = {r[0] for r in conn.execute(text("SELECT version FROM ops.schema_migrations"))}
        for path in sorted(SQL_DIR.glob("*.sql")):
            if path.stem in done:
                continue
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
            conn.execute(text("INSERT INTO ops.schema_migrations (version) VALUES (:v)"), {"v": path.stem})
            applied_now.append(path.stem)
    return applied_now


def reset_database(url: str | None = None) -> None:
    """Drop every platform schema and re-run migrations. Used by tests and the seed script."""
    with connect(url) as conn:
        for schema in ("raw", "core", "analytics", "exp", "ops"):
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
    migrate(url)
