from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlmodel import SQLModel

from .models import (
    DW_MODELS, AuditLog, Contract, ContractDocument, DocumentPage, ExtractedField,
    ExtractionRun, Outcome, OutcomeIssue, RiskFlag, Vendor, VendorAlias,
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
    "Outcome",
    "OutcomeIssue",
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
            f"INSERT OR IGNORE INTO {MIGRATION_TABLE} (version, name, applied_at) VALUES (:v, :n, :at)"),
            {"v": version, "n": name, "at": datetime.now(timezone.utc).isoformat()},
        )


def init_db(engine) -> None:
    """Create all DealWise tables and add forward-compatible columns.

    Both operations are fully idempotent: ``create_all`` skips existing tables,
    ``ensure_columns`` skips existing columns. The version table is an audit trail
    that records when each migration step was first applied; it never gates an
    idempotent operation, so a database at any prior state upgrades cleanly.
    """
    _create_schema_table(engine)
    # Always run both: they are safe on fresh, Phase 1, Phase 2, and future DBs.
    SQLModel.metadata.create_all(engine, tables=[m.__table__ for m in DW_MODELS])
    ensure_columns(engine)
    # Record the milestones (INSERT OR IGNORE: harmless if already tracked).
    _record_migration(engine, 1, "initial_dealwise_schema")
    _record_migration(engine, 2, "forward_nullable_columns")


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
