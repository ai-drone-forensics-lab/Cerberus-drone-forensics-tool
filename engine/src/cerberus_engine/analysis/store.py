"""Analysis result DB: schema, run rows and the record rows the steps fill."""

import json
import sqlite3
import time
from pathlib import Path

from .errors import AnalysisError

MIGRATIONS = Path(__file__).resolve().parents[4] / "database/analysis/migrations"
SCHEMA_VERSION = 2


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def open_analysis_db(path: Path) -> sqlite3.Connection:
    """Open the analysis DB, creating it from the migrations when it is new or behind."""
    db = sqlite3.connect(path, isolation_level=None)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        db.close()
        raise AnalysisError("UNSUPPORTED_VERSION", f"The analysis DB has schema version {version}.")
    for script in sorted(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        if int(script.name[:4]) > version:
            db.executescript(script.read_text(encoding="utf-8"))
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        db.close()
        raise AnalysisError("UNSUPPORTED_VERSION", f"The analysis DB migrations end at version {version}.")
    db.execute("PRAGMA foreign_keys = ON")
    return db


def begin_run(
    db: sqlite3.Connection,
    *,
    scope: dict,
    engine_version: str,
    rule_versions: dict,
    common_db_sha256: str,
    previous_run_id: int | None = None,
) -> int:
    """Record a run as running. The row is committed at once, so a run that dies leaves its trace."""
    if previous_run_id is not None and db.execute(
        "SELECT 1 FROM analysis_run WHERE analysis_run_id = ?", (previous_run_id,)
    ).fetchone() is None:
        raise AnalysisError("INPUT_NOT_FOUND", f"Analysis run {previous_run_id} is not in this analysis DB.")
    cursor = db.execute(
        """INSERT INTO analysis_run (previous_analysis_run_id, started_utc_s, status, scope, engine_version,
                                     rule_versions, common_db_sha256)
           VALUES (?, ?, 'running', ?, ?, ?, ?)""",
        (previous_run_id, time.time(), _json(scope), engine_version, _json(rule_versions), common_db_sha256),
    )
    return cursor.lastrowid


def finish_run(db: sqlite3.Connection, run_id: int, status: str) -> None:
    db.execute(
        "UPDATE analysis_run SET status = ?, finished_utc_s = ? WHERE analysis_run_id = ?",
        (status, time.time(), run_id),
    )


def set_acquisition(db: sqlite3.Connection, run_id: int, acquisition: dict) -> None:
    db.execute("UPDATE analysis_run SET acquisition = ? WHERE analysis_run_id = ?", (_json(acquisition), run_id))


def add_record(
    db: sqlite3.Connection,
    run_id: int,
    *,
    source_record_id: str,
    source_type: str | None,
    source_order: int | None,
    utc_s: float | None,
    end_utc_s: float | None,
    time_status: str,
) -> int:
    """One norm_record row for a COMMON source record. basis_id stays NULL: the time is the COMMON value."""
    cursor = db.execute(
        """INSERT INTO norm_record (analysis_run_id, source_record_id, source_type, source_order, utc_s, end_utc_s,
                                    time_status)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (run_id, source_record_id, source_type, source_order, utc_s, end_utc_s, time_status),
    )
    return cursor.lastrowid
