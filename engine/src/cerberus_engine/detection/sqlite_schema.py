"""Identify SQLite artifacts from required tables and columns."""

import hashlib
import shutil
import sqlite3
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import closing
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import BinaryIO

from .models import DetectionContext, DetectionRule, FormatProbe, MatchStage


_SIGNATURE = b"SQLite format 3\x00"
_HEADER_SIZE = 100
_STEPS_PER_CHECK = 500
_PROGRESS_CHECKS = 200
_WAL_COPY_LIMIT = 128 * 1024 * 1024
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

type DeclaredTypes = Mapping[str, Mapping[str, str | tuple[str, ...]]]


def _schema_gaps(
    path: Path, required: dict[str, tuple[str, ...]],
    declared_types: DeclaredTypes,
    primary_keys: Mapping[str, Collection[str]],
    not_null: Mapping[str, Collection[str]],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    missing_tables: list[str] = []
    missing_columns: dict[str, list[str]] = {}
    wrong_constraints: dict[str, list[str]] = {}
    remaining_checks = _PROGRESS_CHECKS

    def check_progress() -> int:
        nonlocal remaining_checks
        remaining_checks -= 1
        return int(remaining_checks <= 0)

    # Read the main file without applying its WAL.
    uri = f"{path.absolute().as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.set_progress_handler(check_progress, _STEPS_PER_CHECK)
        for table, columns in required.items():
            table_row = db.execute(
                """SELECT 1 FROM main.sqlite_schema
                   WHERE type = 'table' AND rootpage > 0 AND name = ? COLLATE NOCASE LIMIT 1""",
                (table,),
            ).fetchone()
            if table_row is None:
                missing_tables.append(table)
                continue
            definitions = {
                name: (declared, required_value, pk)
                for name, declared, required_value, pk in db.execute(
                    """SELECT lower(name), type, "notnull", pk FROM pragma_table_xinfo(?, 'main')""", (table,),
                )
            }
            missing = [column for column in columns if column.translate(_ASCII_LOWER) not in definitions]
            if missing:
                missing_columns[table] = missing
            differences = []
            for column, expected in declared_types.get(table, {}).items():
                actual = definitions.get(column.translate(_ASCII_LOWER), ("", 0, 0))[0]
                allowed = (expected,) if isinstance(expected, str) else expected
                actual_type = " ".join(actual.upper().split())
                if not any(actual_type == " ".join(declaration.upper().split()) for declaration in allowed):
                    differences.append(f"{column} requires declared type {' or '.join(allowed)}.")
            if table in primary_keys:
                actual_pk = tuple(name for name, values in sorted(definitions.items(), key=lambda item: item[1][2])
                                  if values[2])
                if actual_pk != tuple(column.translate(_ASCII_LOWER) for column in primary_keys[table]):
                    differences.append("Primary key columns differ.")
            for column in not_null.get(table, ()):
                if not definitions.get(column.translate(_ASCII_LOWER), ("", 0, 0))[1]:
                    differences.append(f"{column} requires NOT NULL.")
            if differences:
                wrong_constraints[table] = differences
    return missing_tables, missing_columns, wrong_constraints


def sqlite_schema_rule(
    key: str,
    *,
    tables: Mapping[str, Collection[str]],
    version: str | None = None,
    match: Callable[[str, tuple[str, ...]], MatchStage | Sequence[MatchStage] | None] | None = None,
    declared_types: DeclaredTypes | None = None,
    primary_keys: Mapping[str, Collection[str]] | None = None,
    not_null: Mapping[str, Collection[str]] | None = None,
) -> DetectionRule:
    """Match tables in the verified SQLite main file."""
    if not tables:
        raise ValueError("A SQLite schema rule requires at least one table.")
    required = {table: tuple(sorted(columns)) for table, columns in sorted(tables.items())}

    def probe(stream: BinaryIO, path: Path) -> FormatProbe:
        details = {"schema_scope": "main_file", "wal_included": False}
        header = stream.read(_HEADER_SIZE)
        if not header.startswith(_SIGNATURE):
            return FormatProbe(None, None, "unknown", "No SQLite header was found.", details=details)
        if len(header) < _HEADER_SIZE:
            return FormatProbe(None, None, "invalid", "The SQLite header is truncated.", details=details)

        try:
            missing_tables, missing_columns, wrong_constraints = _schema_gaps(
                path, required, declared_types or {}, primary_keys or {}, not_null or {},
            )
        except sqlite3.Error as error:
            error_code = getattr(error, "sqlite_errorcode", 0) & 0xff
            details["sqlite_error"] = getattr(error, "sqlite_errorname", type(error).__name__)
            if error_code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_FORMAT):
                return FormatProbe(
                    None, None, "invalid", "The main SQLite database or its schema is malformed.", details=details,
                )
            basis = "Could not inspect the SQLite schema."
            if error_code == sqlite3.SQLITE_INTERRUPT:
                basis = "SQLite schema inspection reached its step limit."
            return FormatProbe(None, None, "unknown", basis, details=details)

        details.update(
            required_tables={table: list(columns) for table, columns in required.items()},
            missing_tables=missing_tables, missing_columns=missing_columns, wrong_constraints=wrong_constraints,
        )
        if missing_tables or missing_columns or wrong_constraints:
            return FormatProbe(None, None, "unknown", "The main SQLite file lacks the required schema.", details=details)
        return FormatProbe(
            "sqlite", version, "identified", "Found the required tables and columns in the main SQLite file.",
            details=details,
        )

    return DetectionRule(
        key=key, match=match if match is not None else lambda _path, _parents: None, probe=probe,
        formats=("sqlite",), signature=lambda prefix: prefix.startswith(_SIGNATURE),
    )


def inspect_sqlite_with_wal(
    context: DetectionContext, *, tables: Mapping[str, Collection[str]], version: str | None = None,
    main_file_probe: FormatProbe | None = None,
) -> FormatProbe:
    """Check a disposable snapshot when a WAL was registered."""
    file = context.inventory.files[context.file_id]
    original = PurePosixPath(file.original_path.replace("\\", "/"))
    original_name = original.as_posix().casefold()
    expected = original.with_name(original.name + "-wal").as_posix().casefold()
    representatives = []
    candidates = []
    for item in context.inventory.files.values():
        if item.entry_type != "file" or item.parent_id != file.parent_id:
            continue
        path = PurePosixPath(item.original_path.replace("\\", "/")).as_posix().casefold()
        if path == original_name:
            representatives.append(str(item.file_id))
        elif path == expected:
            candidates.append(item)
    details = {"schema_scope": "wal_snapshot", "wal_candidate_ids": [str(item.file_id) for item in candidates]}
    if len(representatives) != 1:
        return FormatProbe("sqlite", version, "pending", "More than one registered primary matches.", details={
            **details, "wal_state": "AMBIGUOUS_PRIMARY", "primary_candidate_ids": representatives,
        })
    if not candidates and main_file_probe is not None:
        return main_file_probe
    if len(candidates) != 1:
        if candidates:
            state, reason = "AMBIGUOUS", "More than one registered WAL matches."
        elif context.inventory.status == "SUCCEEDED":
            state, reason = "MISSING", "The registered SQLite WAL is missing."
        else:
            state, reason = "NOT_CONFIRMED", "The inventory does not establish whether a SQLite WAL was acquired."
        return FormatProbe("sqlite", version, "pending", reason, details={**details, "wal_state": state})

    try:
        wal = context.resolve_related(candidates[0].file_id)
    except (OSError, ValueError) as error:
        return FormatProbe("sqlite", version, "pending", "The registered SQLite WAL could not be verified.", details={
            **details, "wal_state": "UNAVAILABLE", "wal_error": str(error),
        })
    if wal != context.work_path.with_name(context.work_path.name + "-wal"):
        return FormatProbe("sqlite", version, "pending", "The working WAL is not adjacent with the expected name.",
                           details={**details, "wal_state": "UNSAFE_WORKSPACE_LAYOUT"})
    sizes = (context.work_path.stat().st_size, wal.stat().st_size)
    if sum(sizes) > _WAL_COPY_LIMIT:
        return FormatProbe("sqlite", version, "pending", "The SQLite snapshot exceeds the inspection size limit.",
                           details={**details, "wal_state": "INSPECTION_LIMIT", "copy_limit_bytes": _WAL_COPY_LIMIT})

    rule = sqlite_schema_rule("wal_snapshot", tables=tables, version=version)
    with TemporaryDirectory(prefix="sqlite-inspect-", dir=context.work_path.parent) as directory:
        copy = Path(directory) / "registered.sqlite"
        wal_copy = copy.with_name(copy.name + "-wal")
        for source, target, expected_hash in (
            (context.work_path, copy, context.sha256), (wal, wal_copy, candidates[0].sha256),
        ):
            shutil.copyfile(source, target)
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != (expected_hash or "").casefold():
                    raise OSError("The SQLite copy differs from its registered SHA-256.")
        with closing(sqlite3.connect(f"{copy.as_uri()}?mode=rw", uri=True, timeout=0)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            busy, frames, applied = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if busy or frames <= 0 or frames != applied:
            return FormatProbe("sqlite", version, "pending", "SQLite could not apply the registered WAL completely.",
                               details={**details, "wal_state": "NOT_APPLIED", "wal_frames": frames, "applied_frames": applied})
        with copy.open("rb") as stream:
            found = rule.probe(stream, copy)
    details["verified_wal_file_id"] = str(candidates[0].file_id)
    details["wal_state"] = "VERIFIED"
    return FormatProbe(
        found.format, found.version, found.status, found.basis,
        details={**found.details, **details, "wal_included": True, "applied_frames": applied},
    )
