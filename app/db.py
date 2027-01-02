"""Database connection (SQLAlchemy 2)."""

from collections.abc import Iterator

from datetime import timezone

from sqlalchemy import DateTime, TypeDecorator, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str):
    if url.startswith("sqlite"):
        # SQLite: allow use from FastAPI's worker threads
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """One database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_tables(bind=None) -> None:
    """Create missing tables, then add missing columns to existing tables."""
    from . import models  # noqa: F401 – registers the tables
    bind = bind or engine
    Base.metadata.create_all(bind)
    add_missing_columns(bind)


def add_missing_columns(bind) -> list[str]:
    """A small migration: when a new version of TaxiFlow adds columns to a table
    that already exists in your database, add them (empty) so no data is lost.
    Only adds – it never changes or removes anything."""
    added = []
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    with bind.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                col_type = column.type.compile(dialect=bind.dialect)
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}'))
                if column.unique:
                    conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table.name}_{column.name} "
                                      f"ON {table.name} ({column.name})"))
                added.append(f"{table.name}.{column.name}")
    return added


class UtcDateTime(TypeDecorator):
    """A time with time zone. PostgreSQL keeps the zone; SQLite doesn't, and gives times back
    without one. Those are UTC (everything is saved in UTC), so say so: otherwise the browser
    reads "00:35" as Swedish time and every "minutes ago" is an hour wrong in winter."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
