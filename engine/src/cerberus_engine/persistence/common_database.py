"""Open and migrate the case Common database."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path


MIGRATIONS = Path(__file__).resolve().parents[4] / "database/common/migrations"
COMMON_SCHEMA_VERSION = 5
_DEFAULT_SCHEMA_VERSION = 4
_MIGRATION_FILES = (
    "0001_init.sql",
    "0002_basis_kind_event_role.sql",
    "0003_evidence_alignment.sql",
    "0004_text_value_forms.sql",
    "0005_native_source_frames.sql",
)
_TRANSACTION_STATEMENTS = {
    "BEGIN IMMEDIATE;",
    "COMMIT;",
    "PRAGMA FOREIGN_KEYS=ON;",
    "PRAGMA FOREIGN_KEYS=OFF;",
}


def _statements(path: Path) -> Iterator[str]:
    """Split SQL using SQLite statement boundaries, including trigger bodies."""
    pending = ""
    with path.open(encoding="utf-8") as script:
        for line in script:
            if not pending and (not line.strip() or line.lstrip().startswith("--")):
                continue
            pending += line
            if sqlite3.complete_statement(pending):
                yield pending.strip()
                pending = ""
    if pending.strip():
        raise ValueError(f"Incomplete SQLite migration statement in {path.name}.")


def _version(db: sqlite3.Connection) -> int:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= COMMON_SCHEMA_VERSION:
        raise ValueError(f"Unsupported Common DB schema version: {version}.")
    return version


def _check_foreign_keys(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise sqlite3.IntegrityError("Common DB migration has a foreign key violation.")


def _check_case(db: sqlite3.Connection, case_ref: bytes | None) -> None:
    if case_ref is not None and db.execute(
        "SELECT 1 FROM common_run WHERE case_ref <> ? LIMIT 1", (case_ref,),
    ).fetchone() is not None:
        raise ValueError("The Common database belongs to another case.")


def _ensure_schema(db: sqlite3.Connection, case_ref: bytes | None, schema_version: int) -> None:
    if _version(db) >= schema_version:
        _check_case(db, case_ref)
        return
    # Hold the write lock through migration and check foreign keys before commit.
    # SQLite requires changing foreign_keys before the transaction.
    db.execute("PRAGMA foreign_keys = OFF")
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = _version(db)
        if version:
            _check_case(db, case_ref)
        if version == 0 and db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
        ).fetchone() is not None:
            raise ValueError("Refusing to initialize a nonempty, unversioned Common DB.")
        for expected, filename in enumerate(_MIGRATION_FILES[version:schema_version], start=version + 1):
            for statement in _statements(MIGRATIONS / filename):
                command = " ".join(statement.upper().split()).replace(" = ", "=")
                if command == "PRAGMA FOREIGN_KEY_CHECK;":
                    _check_foreign_keys(db)
                elif command not in _TRANSACTION_STATEMENTS:
                    db.execute(statement)
            if _version(db) != expected:
                raise ValueError(f"{filename} did not set the expected Common DB version {expected}.")
        _check_foreign_keys(db)


def open_common_database(path: Path, *, case_ref: bytes | None = None,
                         schema_version: int = _DEFAULT_SCHEMA_VERSION) -> sqlite3.Connection:
    """Open Common at the requested minimum schema version."""
    if case_ref is not None and (type(case_ref) is not bytes or len(case_ref) != 16):
        raise ValueError("A Common case reference must be a 16-byte UUID.")
    if type(schema_version) is not int or not _DEFAULT_SCHEMA_VERSION <= schema_version <= COMMON_SCHEMA_VERSION:
        raise ValueError(f"Unsupported requested Common DB schema version: {schema_version}.")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30.0)
    try:
        db.row_factory = sqlite3.Row
        _ensure_schema(db, case_ref, schema_version)
        # Observation clocks are resolved per source record, including undated
        # samples. A run-only index repeatedly scans every preceding sample.
        with db:
            db.execute("""CREATE INDEX IF NOT EXISTS ix_time_position_source_record
                          ON time_position (common_run_id, source_record_id)""")
        db.execute("PRAGMA foreign_keys = ON")
        return db
    except BaseException:
        db.close()
        raise
