from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlmodel import SQLModel

from .models import (
    DW_MODELS, AuditLog, Contract, ContractDocument, DocumentPage, ExtractedField,
    ExtractionRun, RiskFlag, Vendor, VendorAlias,
)  # fmt: skip

__all__ = [
    "AuditLog",
    "Contract",
    "Vendor",
    "VendorAlias",
    "ContractDocument",
    "DocumentPage",
    "ExtractionRun",
    "ExtractedField",
    "RiskFlag",
    "init_db",
    "ensure_columns",
    "get_engine",
]


def get_engine():
    """The upstream Kotaemon engine (same SQLite file as the rest of the app)."""
    from ktem.db.engine import engine

    return engine


MIGRATION_TABLE = "dw_schema_migration"


def _create_schema_table(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            f"CREATE TABLE IF NOT EXISTS {MIGRATION_TABLE} ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        ))


def _applied_versions(engine) -> set[int]:
    with engine.connect() as conn:
        return {row[0] for row in conn.execute(text(f"SELECT version FROM {MIGRATION_TABLE}"))}


def _record_migration(engine, version: int, name: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            f"INSERT INTO {MIGRATION_TABLE} (version, name, applied_at) VALUES (:v, :n, :at)"),
            {"v": version, "n": name, "at": datetime.now(timezone.utc).isoformat()},
        )


def _migration_1_initial_schema(engine) -> None:
    """Idempotently create all DealWise-owned tables.

    This is also the safe upgrade path from an earlier Phase 1 database: no
    upstream tables are changed and existing rows are preserved.
    """
    SQLModel.metadata.create_all(engine, tables=[m.__table__ for m in DW_MODELS])


def _migration_2_forward_columns(engine) -> None:
    ensure_columns(engine)


MIGRATIONS = (
    (1, "initial_dealwise_schema", _migration_1_initial_schema),
    (2, "forward_nullable_columns", _migration_2_forward_columns),
)


def init_db(engine) -> None:
    """Apply ordered, tracked, non-destructive DealWise schema migrations."""
    _create_schema_table(engine)
    applied = _applied_versions(engine)
    for version, name, upgrade in MIGRATIONS:
        if version not in applied:
            upgrade(engine)
            _record_migration(engine, version, name)


def ensure_columns(engine) -> None:
    """Minimal forward migration: add nullable columns missing from existing
    ``dw_`` tables (Alembic is disabled upstream)."""
    insp = inspect(engine)
    for model in DW_MODELS:
        table = model.__table__
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            if not col.nullable and col.default is None and col.server_default is None:
                raise RuntimeError(
                    f"Cannot auto-add non-null column {table.name}.{col.name}"
                )
            ddl = col.type.compile(dialect=engine.dialect)
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}"))
