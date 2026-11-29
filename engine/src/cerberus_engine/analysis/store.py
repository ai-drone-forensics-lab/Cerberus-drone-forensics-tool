"""Analysis result DB: schema, run rows and the record rows the steps fill."""

import json
import sqlite3
import time
from pathlib import Path

from .errors import AnalysisError
from .identity import Identity
from .links import Link
from .position import Position
from .sessions import Session
from .track import Track

MIGRATIONS = Path(__file__).resolve().parents[4] / "database/analysis/migrations"
SCHEMA_VERSION = 2
NO_POSITION = Position(None, None, None, None, None, None, None, None, None, None)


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
    position: Position | None = None,
) -> int:
    """One norm_record row for a COMMON source record. basis_id stays NULL: the time is the COMMON value."""
    p = position or NO_POSITION
    cursor = db.execute(
        """INSERT INTO norm_record (analysis_run_id, source_record_id, source_type, source_order, utc_s, end_utc_s,
                                    time_status, pos_kind, lat, lon, x_m, y_m, pos_basis_ref, alt_m, height_ref,
                                    height_basis_ref, pos_status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, source_record_id, source_type, source_order, utc_s, end_utc_s, time_status, p.pos_kind, p.lat, p.lon,
         p.x_m, p.y_m, p.pos_basis_ref, p.alt_m, p.height_ref, p.height_basis_ref, p.pos_status),
    )
    return cursor.lastrowid


def add_session(db: sqlite3.Connection, run_id: int, session: Session, track: Track) -> int:
    """One flight_session row with its track summary. The row is complete: its triggers refuse later changes of
    the run and the source."""
    cursor = db.execute(
        """INSERT INTO flight_session (analysis_run_id, model, source_type, acquisition, group_key, start_utc_s,
                                       end_utc_s, start_raw, end_raw, duration_s, boundary, time_status,
                                       track_pos_kind, takeoff_record_id, landing_record_id, lon_scale, bounds)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, session.model, session.platform, session.acquisition, session.group_key, session.start_utc_s,
         session.end_utc_s, session.start.rec.raw_time, session.end.rec.raw_time, session.duration_s,
         _json([boundary.as_json() for boundary in session.boundaries]), session.time_status, track.pos_kind,
         None if track.takeoff is None else track.takeoff.record_id,
         None if track.landing is None else track.landing.record_id, track.lon_scale,
         None if track.bounds is None else _json(track.bounds)),
    )
    session.session_id = cursor.lastrowid
    return session.session_id


def set_members(db: sqlite3.Connection, session: Session, track: Track) -> None:
    """Session and track segment of the records of a session."""
    db.executemany("UPDATE norm_record SET session_id = ? WHERE record_id = ?",
                   ((session.session_id, rec.record_id) for rec in session.members))
    db.executemany("UPDATE norm_record SET segment_no = ?, break_before = ? WHERE record_id = ?",
                   ((point.segment_no, point.break_before, point.rec.record_id) for point in track.points))


def add_link(db: sqlite3.Connection, link: Link) -> int:
    cursor = db.execute(
        """INSERT INTO session_link (aircraft_session_id, device_session_id, state, matched, mismatched,
                                     candidate_count, offset_s, offset_records)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (link.aircraft.session_id, link.device.session_id, link.state, _json(link.matched), _json(link.mismatched),
         link.candidate_count, link.offset_s, None if link.offset_records is None else _json(link.offset_records)),
    )
    return cursor.lastrowid


def add_identities(db: sqlite3.Connection, rows: list[Identity]) -> None:
    db.executemany("INSERT INTO identity (record_id, id_kind, id_hash, id_masked) VALUES (?, ?, ?, ?)",
                   ((row.record_id, row.id_kind, row.id_hash, row.id_masked) for row in rows))
