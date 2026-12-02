"""Prepare the repository's canonical COMMON DB v5 for DJI bulk loading."""

from __future__ import annotations

import sqlite3
from pathlib import Path


COMMON_DB_VERSION = 5
_MIGRATIONS = Path(__file__).resolve().parents[2] / "database" / "common" / "migrations"

# These indexes support the child-side lookups performed for source_record FKs.
# They do not change the canonical v5 tables or the user_version value.
_SOURCE_FK_TABLES = (
    "aircraft", "device", "time_position", "behavior", "control",
    "media", "app_info", "analysis_input",
)

# Inserting a basis also checks deferred references from existing result rows.
# A run-only index still scans every result of that run for each new basis.
_BASIS_FK_COLUMNS = {
    "time_position": ("time_basis_id", "pos_basis_id", "height_basis_id"),
    "behavior": ("time_basis_id",),
    "control": ("time_basis_id",),
    "media": ("time_basis_id",),
    "analysis_input": ("time_basis_id", "pos_basis_id", "height_basis_id"),
}


def migrate_common_db(connection: sqlite3.Connection) -> None:
    """Apply the repository's v1-v5 migrations and DJI load indexes."""

    files = sorted(_MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > COMMON_DB_VERSION:
        raise ValueError(
            f"unsupported COMMON DB version {version}; expected v{COMMON_DB_VERSION}")
    for path in files:
        target = int(path.name[:4])
        if target > COMMON_DB_VERSION or target <= version:
            continue
        if target != version + 1:
            raise ValueError(f"COMMON DB migration gap before {path.name}")
        connection.executescript(path.read_text(encoding="utf-8"))
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != target:
            raise ValueError(f"COMMON DB migration did not reach {target}")
    if version != COMMON_DB_VERSION:
        raise ValueError(f"COMMON DB migrations are missing before v{COMMON_DB_VERSION}")

    connection.execute(
        "CREATE INDEX IF NOT EXISTS ix_dji_value_basis_anchor "
        "ON value_basis (common_run_id, anchor_record_id)")
    for table in _SOURCE_FK_TABLES:
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS ix_dji_{table}_source_fk "
            f"ON {table} (common_run_id, source_record_id, evidence_file_id)")
    for table, columns in _BASIS_FK_COLUMNS.items():
        for column in columns:
            connection.execute(
                f"CREATE INDEX IF NOT EXISTS ix_dji_{table}_{column}_fk "
                f"ON {table} (common_run_id, {column})")
