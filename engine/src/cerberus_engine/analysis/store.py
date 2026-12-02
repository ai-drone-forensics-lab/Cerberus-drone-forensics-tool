"""Analysis result DB: schema, run rows and the record rows the steps fill."""

import json
import sqlite3
import time
from pathlib import Path

from .actions import Action, as_row, dumps
from .assess import Assessment
from .errors import AnalysisError
from .events import STATE, ConditionStretch, Event, Overlap, WarningInterval
from .flow import FlowItem
from .identity import Identity
from .links import Link
from .observations import AxisDefinition, ControlPart, Series, Usage, axis_readings
from .position import Position
from .records import UTC, utc_clock
from .sessions import Session
from .track import Track

MIGRATIONS = Path(__file__).resolve().parents[4] / "database/analysis/migrations"
SCHEMA_VERSION = 9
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


def set_relative(db: sqlite3.Connection, recs: list) -> None:
    """Seconds on a relative clock and the clock stretch (step 1) of the records that have them. The UTC columns
    are not touched: a relative second is never written as UTC."""
    db.executemany("UPDATE norm_record SET rel_s = ?, rel_clock = ? WHERE record_id = ?",
                   ((rec.rel_s, rec.rel_clock, rec.record_id) for rec in recs if rec.rel_base is not None))


def add_session(db: sqlite3.Connection, run_id: int, session: Session, track: Track) -> int:
    """One flight_session row with its track summary. The row is complete: its triggers refuse later changes of
    the run and the source."""
    cursor = db.execute(
        """INSERT INTO flight_session (analysis_run_id, model, source_type, acquisition, group_key, start_utc_s,
                                       end_utc_s, start_raw, end_raw, duration_s, boundary, time_status,
                                       track_pos_kind, takeoff_record_id, landing_record_id, lon_scale, bounds,
                                       rel_clock, rel_start_s, rel_end_s)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, session.model, session.platform, session.acquisition, session.group_key, session.start_utc_s,
         session.end_utc_s, session.start.rec.raw_time, session.end.rec.raw_time, session.duration_s,
         _json([boundary.as_json() for boundary in session.boundaries]), session.time_status, track.pos_kind,
         None if track.takeoff is None else track.takeoff.record_id,
         None if track.landing is None else track.landing.record_id, track.lon_scale,
         None if track.bounds is None else _json(track.bounds),
         session.rel_clock, session.rel_start_s, session.rel_end_s),
    )
    session.session_id = cursor.lastrowid
    return session.session_id


def set_members(db: sqlite3.Connection, session: Session, track: Track) -> None:
    """Session and track segment of the records of a session."""
    db.executemany("UPDATE norm_record SET session_id = ? WHERE record_id = ?",
                   ((session.session_id, rec.record_id) for rec in session.members))
    db.executemany("UPDATE norm_record SET segment_no = ?, break_before = ? WHERE record_id = ?",
                   ((point.segment_no, point.break_before, point.rec.record_id) for point in track.points))
    # a height taken from another record (issue #148): the value, its reference and basis as that record states
    # them, and the record itself
    db.executemany(
        "UPDATE norm_record SET alt_m = ?, height_ref = ?, height_basis_ref = ?, alt_record_id = ? WHERE record_id = ?",
        ((h.position.alt_m, h.position.height_ref, h.position.height_basis_ref, h.record_id, point.rec.record_id)
         for point in track.points for h in (point.height,) if h is not None))


def add_link(db: sqlite3.Connection, link: Link) -> int:
    """One session_link row, once both sessions have their ids. matched and mismatched name the other candidates
    the pair was held against by their sessions (links.Link.grounds, issue #185)."""
    matched, mismatched = link.grounds()
    cursor = db.execute(
        """INSERT INTO session_link (aircraft_session_id, device_session_id, state, matched, mismatched,
                                     candidate_count, offset_s, offset_records, time_relation, clock_relation)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (link.aircraft.session_id, link.device.session_id, link.state, _json(matched), _json(mismatched),
         link.candidate_count, link.offset_s, None if link.offset_records is None else _json(link.offset_records),
         None if link.time_relation is None else _json(link.time_relation),
         None if link.relation is None else _json(link.relation.as_json())),
    )
    link.link_id = cursor.lastrowid
    return link.link_id


def add_identities(db: sqlite3.Connection, rows: list[Identity]) -> None:
    db.executemany("INSERT INTO identity (record_id, id_kind, id_hash, id_masked) VALUES (?, ?, ?, ?)",
                   ((row.record_id, row.id_kind, row.id_hash, row.id_masked) for row in rows))


def add_events_and_actions(db: sqlite3.Connection, events: list[Event], actions: list[Action]) -> None:
    """event and action rows. Ids are given here so that an action can name its events (confirmed_facts,
    candidates) and an event its action; the actions go in first."""
    next_event = db.execute("SELECT coalesce(max(event_id), 0) + 1 FROM event").fetchone()[0]
    for number, event in enumerate(events):
        event.event_id = next_event + number
    next_action = db.execute("SELECT coalesce(max(action_id), 0) + 1 FROM action").fetchone()[0]
    columns = ("session_id", "link_id", "function_name", "link_state", "link_keys", "candidates", "request_verdict",
               "execute_verdict", "reason", "confirmed_facts", "missing_links", "acquisition", "rule_id",
               "exec_from_utc_s", "exec_to_utc_s", "movement", "end_kind", "position_gap")
    json_columns = {"link_keys", "candidates", "confirmed_facts", "missing_links", "movement"}
    for number, action in enumerate(actions):
        action.action_id = next_action + number
        row = as_row(action)
        db.execute(
            f"INSERT INTO action (action_id, {', '.join(columns)}) VALUES ({', '.join('?' * (len(columns) + 1))})",
            (action.action_id, *(dumps(row[c]) if c in json_columns else row[c] for c in columns)),
        )
    db.executemany(
        """INSERT INTO event (event_id, record_id, prev_record_id, action_id, step, step_no, matched_by, event_type,
                              state_item, function_name, value, meaning, reference)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ((e.event_id, e.rec.record_id, None if e.prev is None else e.prev.record_id,
          None if e.action is None else e.action.action_id, e.step, e.step_no, e.matched_by, e.event_type,
          e.state_item, e.function_name, e.value, e.meaning, None if e.reference is None else _json(e.reference))
         for e in events),
    )


def add_state_intervals(db: sqlite3.Connection, events: list[Event]) -> int:
    """state_interval rows of the state events, once the events have their ids (issue #167)."""
    rows = [(e.event_id, e.until.record_id, None if e.next is None else e.next.event_id, e.records, e.repeated,
             e.widest_step, e.ended_by, e.rec.line, utc_clock(e.rec) if e.rec.line == UTC else None, e.rec.at, e.until.at,
             None if e.next is None else e.next.rec.at, e.semantic_key)
            for e in events if e.kind == STATE]
    db.executemany(
        """INSERT INTO state_interval (event_id, until_record_id, next_event_id, records, repeated_times,
                                       widest_step_s, ended_by, timeline, clock, from_at, to_at, next_at,
                                       semantic_key)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    return len(rows)


def add_control_axes(db: sqlite3.Connection, events: list[Event]) -> int:
    """control_input_axis rows of the control input stretches, once the events have their ids and their parts
    (issues #167 and #171): the raw values of each axis, and how its values read under the definitions given."""
    rows = []
    for e in events:
        if not e.axes:
            continue
        readings = axis_readings(e)
        rows += [(e.event_id, axis, v["records"], v["repeated_times"], v["min"], v["max"], v["first"], v["last"],
                  v["distinct"], v["changes"], *readings[axis]) for axis, v in e.axes.items()]
    db.executemany(
        """INSERT INTO control_input_axis (event_id, axis, records, repeated_times, min_value, max_value,
                                           first_value, last_value, distinct_values, changes, neutral, non_neutral,
                                           unknown, activity)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    return len(rows)


def add_axis_definitions(db: sqlite3.Connection, run_id: int, definitions: dict[AxisDefinition, Usage]) -> None:
    """control_axis_definition rows of the definitions that were applied to a sample; their ids are given here so
    that a part can name them (issue #171)."""
    next_id = db.execute("SELECT coalesce(max(definition_ref), 0) + 1 FROM control_axis_definition").fetchone()[0]
    rows = []
    for number, (d, usage) in enumerate(definitions.items()):
        usage.row_id = next_id + number
        low, high = d.neutral if d.neutral is not None else (None, None)
        rows.append((usage.row_id, run_id, d.axis, d.definition_id, d.unit, d.minimum, d.maximum, low, high,
                     d.direction, d.basis, d.scope, usage.records, usage.first.record_id, usage.last.record_id))
    db.executemany(
        """INSERT INTO control_axis_definition (definition_ref, analysis_run_id, axis, definition_id, unit, minimum,
                                                maximum, neutral_low, neutral_high, direction, basis, scope, records,
                                                first_record_id, last_record_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)


def add_control_parts(db: sqlite3.Connection, parts: list[ControlPart],
                      definitions: dict[AxisDefinition, Usage]) -> None:
    """control_input_part and control_input_part_axis rows, once the events and the definitions have their ids."""
    next_id = db.execute("SELECT coalesce(max(part_id), 0) + 1 FROM control_input_part").fetchone()[0]
    rows, axes = [], []
    for number, part in enumerate(parts):
        part.part_id = next_id + number
        neutral, non_neutral, unknown, reasons = part.counts()
        rows.append((part.part_id, part.event.event_id, part.part_no, part.rec.record_id, part.until.record_id,
                     part.records, neutral, non_neutral, unknown, _json(reasons)))
        for axis, definition in zip(part.axes, part.definitions):
            neutral, non_neutral, unknown, reasons = part.counts(part.axes[axis])
            axes.append((part.part_id, axis, None if definition is None else definitions[definition].row_id, neutral,
                         non_neutral, unknown, _json(reasons)))
    db.executemany(
        """INSERT INTO control_input_part (part_id, event_id, part_no, record_id, until_record_id, records, neutral,
                                           non_neutral, unknown, unknown_reasons)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    db.executemany(
        """INSERT INTO control_input_part_axis (part_id, axis, definition_ref, neutral, non_neutral, unknown,
                                                unknown_reasons)
           VALUES (?, ?, ?, ?, ?, ?, ?)""", axes)


def add_measurements(db: sqlite3.Connection, run_id: int, series: list[Series]) -> int:
    """measurement_series and measurement_value rows, once the sessions have their ids (issue #171). Gives the
    number of values."""
    next_id = db.execute("SELECT coalesce(max(series_id), 0) + 1 FROM measurement_series").fetchone()[0]
    rows, values = [], []
    for number, group in enumerate(series):
        group.series_id = next_id + number
        m, found = group.head, group.values
        low, high = min(found, key=lambda v: v[3].value), max(found, key=lambda v: v[3].value)
        timed = group.timeline is not None
        rows.append((group.series_id, run_id, None if group.session is None else group.session.session_id,
                     m.quantity, m.unit, m.value_kind, *m.reference, _json(list(m.fields)), m.time_kind,
                     m.time_status, group.timeline, group.clock, m.basis, m.derivation, len(found),
                     group.repeated, found[0][0].record_id, found[-1][0].record_id,
                     found[0][0].at if timed else None, found[-1][0].at if timed else None,
                     found[0][3].value, found[-1][3].value, low[3].value, high[3].value, low[0].record_id,
                     high[0].record_id))
        values += [(group.series_id, rec.record_id, table, occurrence, v.item, v.value, rec.at if timed else None)
                   for rec, table, occurrence, v in found]
    db.executemany(
        """INSERT INTO measurement_series (series_id, analysis_run_id, session_id, quantity, unit, value_kind,
                                           reference_kind, reference_key, reference_status, source_fields,
                                           time_kind, time_status, timeline, clock, basis, derivation, samples,
                                           repeated_times, first_record_id, last_record_id, from_at, to_at,
                                           first_value, last_value, min_value, max_value, min_record_id,
                                           max_record_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    db.executemany(
        """INSERT INTO measurement_value (series_id, record_id, source_table, occurrence, item, value, at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""", values)
    return len(values)


def add_assessments(db: sqlite3.Connection, run_id: int, assessments: list[Assessment]) -> None:
    """assessment and assessment_evidence rows, once the sessions, the events, the parts, the warning intervals and
    the series have their ids (issue #179)."""
    next_id = db.execute("SELECT coalesce(max(assessment_id), 0) + 1 FROM assessment").fetchone()[0]
    rows, evidence = [], []
    for number, a in enumerate(assessments):
        a.assessment_id = next_id + number
        rows.append((a.assessment_id, run_id, a.session.session_id, a.rule_id, a.rule_version,
                     _json(a.parameters), a.status,
                     a.rec.record_id, a.until.record_id, a.rec.line, utc_clock(a.rec) if a.rec.line == UTC else None,
                     a.rec.at, a.until.at, _json(a.missing), _json(a.limits), _json(a.detail)))
        evidence += [(a.assessment_id, seq, e.role, e.kind, None if e.event is None else e.event.event_id,
                      None if e.part is None else e.part.part_id,
                      None if e.interval is None else e.interval.interval_id,
                      None if e.series is None else e.series.series_id, e.rec.record_id, e.until.record_id, e.rec.at,
                      e.until.at, None if e.detail is None else _json(e.detail), e.bearing,
                      None if e.link is None else e.link.link_id, e.shift_s, e.time_error_s)
                     for seq, e in enumerate(a.evidence)]
    db.executemany(
        """INSERT INTO assessment (assessment_id, analysis_run_id, session_id, rule_id, rule_version, parameters,
                                   status, record_id, until_record_id, timeline, clock, from_at, to_at,
                                   missing_requirements, limits, detail)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    db.executemany(
        """INSERT INTO assessment_evidence (assessment_id, seq, role, kind, event_id, part_id, interval_id, series_id,
                                            record_id, until_record_id, from_at, to_at, detail, bearing, link_id,
                                            shift_s, time_error_s)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", evidence)


def add_diagnostics(db: sqlite3.Connection, run_id: int, notes: list[tuple]) -> None:
    """observation_diagnostic rows: what the engine did not read and what the plugin reports (issue #171)."""
    db.executemany(
        """INSERT INTO observation_diagnostic (analysis_run_id, source_table, origin, part, subject, code, reason,
                                               records, first_record_id, last_record_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ((run_id, table, origin, part, subject, code, reason, usage.records, usage.first.record_id,
          usage.last.record_id) for table, origin, part, subject, code, reason, usage in notes),
    )


def add_flows(db: sqlite3.Connection, items: list[FlowItem]) -> None:
    """session_flow rows, once the sessions, links, events and warning intervals have their ids (issue #167)."""
    db.executemany(
        """INSERT INTO session_flow (session_id, timeline, seq, from_at, to_at, kind, item, event_id, interval_id,
                                     record_id, until_record_id, reading, placed_by, link_id, shift_s, time_error_s,
                                     clock, detail)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ((i.session.session_id, i.timeline, i.seq, i.from_at, i.to_at, i.kind, i.item,
          None if i.event is None else i.event.event_id, None if i.interval is None else i.interval.interval_id,
          i.rec.record_id, i.until.record_id, i.reading, i.placed_by, None if i.link is None else i.link.link_id,
          i.shift_s, i.time_error_s, i.clock, None if i.detail is None else _json(i.detail))
         for i in items),
    )


def add_warning_intervals(db: sqlite3.Connection, intervals: list[WarningInterval]) -> None:
    """warning_interval rows; their ids are given here so that event_overlap can name them."""
    next_id = db.execute("SELECT coalesce(max(interval_id), 0) + 1 FROM warning_interval").fetchone()[0]
    for number, interval in enumerate(intervals):
        interval.interval_id = next_id + number
    db.executemany(
        """INSERT INTO warning_interval (interval_id, record_id, until_record_id, code, records, ended_by, reference)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ((i.interval_id, i.rec.record_id, i.until.record_id, i.code, i.records, i.ended_by, _json(i.reference))
         for i in intervals),
    )


def add_warning_conditions(db: sqlite3.Connection, stretches: list[ConditionStretch]) -> None:
    """warning_condition rows, once the warning intervals have their ids."""
    db.executemany(
        """INSERT INTO warning_condition (interval_id, definition, result, method, record_id, until_record_id, records)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ((s.interval.interval_id, s.definition, s.result, s.method, s.rec.record_id, s.until.record_id, s.records)
         for s in stretches),
    )


def add_overlaps(db: sqlite3.Connection, overlaps: list[Overlap]) -> None:
    """event_overlap rows, once the events and the warning intervals have their ids."""
    db.executemany(
        "INSERT INTO event_overlap (event_id, other_kind, other_id, timeline, from_at, to_at) VALUES (?, ?, ?, ?, ?, ?)",
        ((o.event.event_id, o.kind, o.other.event_id if o.kind == "control_input" else o.other.interval_id,
          o.timeline, o.from_at, o.to_at) for o in overlaps),
    )
