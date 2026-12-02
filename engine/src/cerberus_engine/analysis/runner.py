"""One analysis run: read the COMMON DB, write the analysis result DB.

Steps: the run row and the base record rows, step 0 (acquisition condition), step 1 (record time and the clock
offset of linked sessions), step 2 (position check), step 3 (sessions, session links, identifiers), step 6
(tracks), step 4 (events and event chains), step 5 (verdicts), step 7 (the course of each action), step 9 (what a
plugin hands over under the common observation contract), step 10 (what the observations of a session establish
together) and step 8 (the flow of each session). Every step reads
COMMON columns and common keys whose meaning is the same for all aircraft and applies one rule to all of them;
nothing is decided per manufacturer or per plugin.
The rows of a run are written in one transaction. A run that fails keeps its analysis_run row with the status
failed and none of its other rows. The error that stopped the run is the one raised: SQLite may have rolled the
transaction back by itself (a full disk, say), so only an open transaction is rolled back, and when the failed
status cannot be written either, that second error is added to the first as a note (issue #86). A full disk
leaves the run row as running; the run can be started again once there is space, with nothing of it kept.
"""

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import acquisition as step_acquisition
from . import actions as step_actions
from . import assess as step_assess
from . import events as step_events
from . import flow as step_flow
from . import identity as step_identity
from . import links as step_links
from . import observations as step_observations
from . import position as step_position
from . import record_time as step_time
from . import sessions as step_sessions
from . import track as step_track
from .common_db import CommonDb, RecordSamples
from .records import Rec, clock_root
from .store import (add_assessments, add_axis_definitions, add_control_axes, add_control_parts, add_diagnostics,
                    add_events_and_actions, add_flows, add_identities, add_link, add_measurements, add_overlaps,
                    add_record, add_session, add_state_intervals, add_warning_conditions, add_warning_intervals,
                    begin_run, finish_run, open_analysis_db, set_acquisition, set_members, set_relative)

# 0.11.0: analysis DB schema 9 (clock relation of a linked pair, assessments that weigh evidence, #196); 0.10.0:
# schema 8 (assessments, #179); 0.9.0: schema 7 (common observations, #171); 0.8.0: schema 6 (state intervals,
# control axes, session flow, #167); 0.7.0: schema 5 (#140)
ENGINE_VERSION = "0.11.0"
RULE_VERSIONS = {
    "acquisition": step_acquisition.RULE_VERSION, "record_time": step_time.RULE_VERSION,
    "position": step_position.RULE_VERSION, "session": step_sessions.RULE_VERSION,
    "session_link": step_links.RULE_VERSION, "identity": step_identity.RULE_VERSION,
    "track": step_track.RULE_VERSION, "event": step_events.RULE_VERSION, "action": step_actions.RULE_VERSION,
    "flow": step_flow.RULE_VERSION, "observation": step_observations.RULE_VERSION,
    # the contract the run reads: a result made before a contract was read is not one made with it
    "observation_contract": step_observations.CONTRACT,
    # step 10 and each of its rules: a result made under another version of a rule is not one made under this one
    "assessment": step_assess.RULE_VERSION, **{f"rule:{name}": version for name, version in step_assess.RULES.items()},
}
NO_SAMPLES = RecordSamples()


@dataclass(frozen=True, slots=True)
class RunSummary:
    analysis_run_id: int
    status: str
    common_runs: int
    records: int
    time_confirmed: int
    time_ambiguous: int
    acquisition: dict
    positions: dict = field(default_factory=dict)       # records by pos_status
    position_ambiguous: int = 0
    height_rows: dict = field(default_factory=dict)     # records by height_source: a height of another row (#156)
    session_ambiguous: int = 0                          # records whose UTC lies in several sessions: in none (#97)
    sessions: dict = field(default_factory=dict)        # sessions by source
    links: dict = field(default_factory=dict)           # session links by state
    offsets: int = 0                                    # linked pairs with a clock offset
    identities: dict = field(default_factory=dict)      # identifiers by kind
    track_points: int = 0
    events: dict = field(default_factory=dict)          # events by event_type
    actions: dict = field(default_factory=dict)         # actions by link_state
    verdicts: dict = field(default_factory=dict)        # "request/execute" verdict pairs of the actions
    time_relative: int = 0                              # records with seconds on a relative clock
    references: dict = field(default_factory=dict)      # events with a code reference, and refused entries by reason
    warning_intervals: int = 0
    overlaps: dict = field(default_factory=dict)        # event_overlap rows by other_kind
    warning_conditions: dict = field(default_factory=dict)  # warning_condition stretches by result
    state_intervals: dict = field(default_factory=dict)     # state_interval rows by ended_by
    control_axes: int = 0                                   # control_input_axis rows
    flow_items: dict = field(default_factory=dict)          # session_flow rows by kind
    measurements: dict = field(default_factory=dict)        # measurement_series rows by quantity
    measurement_values: int = 0                             # measurement_value rows
    control_samples: dict = field(default_factory=dict)     # control input samples by reading
    axis_definitions: int = 0                               # control_axis_definition rows
    semantics: int = 0                                      # state intervals with a semantic key
    observation_diagnostics: dict = field(default_factory=dict)    # rows noted, by "origin/part/code"
    assessments: dict = field(default_factory=dict)         # assessment rows by "rule_id/status"


def run_analysis(
    common_db: Path,
    analysis_db: Path,
    *,
    common_run_ids: list[str] | None = None,
    previous_run_id: int | None = None,
) -> RunSummary:
    """Analyse the COMMON DB at common_db into the analysis DB at analysis_db (created when missing)."""
    with CommonDb(common_db) as common:
        runs = common.select_runs(common_run_ids)
        scope = {
            "inputs": sorted({run.source_input_ref for run in runs}),
            "common_runs": [run.common_run_id for run in runs],
        }
        db = open_analysis_db(Path(analysis_db))
        try:
            run_id = begin_run(
                db, scope=scope, engine_version=ENGINE_VERSION, rule_versions=RULE_VERSIONS,
                common_db_sha256=common.sha256(), previous_run_id=previous_run_id,
            )
            db.execute("BEGIN IMMEDIATE")
            try:
                acquired = step_acquisition.acquisition(common, runs)
                set_acquisition(db, run_id, acquired)

                recs: list[Rec] = []
                readings: list[step_sessions.Reading] = []
                identifiers: list[tuple[int, str, str]] = []
                events: list[step_events.Event] = []
                state_readings: list[tuple] = []
                input_readings: list[tuple] = []
                clock_bounds: dict[str, tuple[str, float, float]] = {}
                reader = step_observations.Reader()
                confirmed = ambiguous = position_ambiguous = 0
                for run in runs:
                    times, samples = common.record_times(run), common.record_samples(run)
                    kept = step_position.position_roles(samples.values())       # roles that ever hold a position
                    role_records = step_position.role_counts(
                        [role for role in sample.row_roles if role in kept] for sample in samples.values())
                    frames, keys = common.position_frames(run), common.session_keys(run)
                    models, ground, motor = common.aircraft_models(run), common.ground_states(run), common.motor_states(run)
                    clocks, relative = common.record_clocks(run), common.record_rel_times(run)
                    homes, speeds = common.home_points(run), common.horizontal_speeds(run)
                    for name, bound in common.time_clocks(run).values():
                        if bound is not None:   # names of one Evidence input
                            follows, low, high = bound
                            clock_bounds[f"{run.source_input_ref}:{name}"] = (
                                f"{run.source_input_ref}:{follows}", low, high)
                    by_source: dict[str, Rec] = {}
                    for record in common.records(run):
                        source_id = record.source_record_id
                        when = step_time.record_time(times.get(source_id))
                        sample = samples.get(source_id, NO_SAMPLES)
                        position, differs = step_position.check(
                            sample.positions, frames, role_records, tuple(r for r in sample.row_roles if r in kept))
                        record_id = add_record(
                            db, run_id, source_record_id=source_id, source_type=record.platform,
                            source_order=record.source_sequence, utc_s=when.utc_s, end_utc_s=when.end_utc_s,
                            time_status=when.time_status, position=position,
                        )
                        rec = Rec(record_id, source_id, run.source_input_ref, run.plugin_id, record.platform,
                                  record.source_file_ref, record.source_sequence, when.utc_s, when.end_utc_s,
                                  sample.roles, sample.elapsed, position, keys.get(source_id), models.get(source_id))
                        rec.run_ref = run.common_run_id
                        rec.home, rec.speed = homes.get(source_id), speeds.get(source_id)
                        if source_id in clocks:
                            rec.clock = f"{run.source_input_ref}:{clocks[source_id]}"
                        rel = step_time.record_rel(relative.get(source_id))
                        if rel is not None:
                            rec.rel_base, rec.rel_s = rel
                        recs.append(rec)
                        by_source[source_id] = rec
                        confirmed += when.time_status == step_time.CONFIRMED
                        ambiguous += when.ambiguous
                        position_ambiguous += differs
                        if source_id in ground:         # 0 in the air
                            readings.append(step_sessions.Reading(rec, step_sessions.ON_GROUND, ground[source_id] == 0))
                        if source_id in motor:          # 1 running
                            readings.append(step_sessions.Reading(rec, step_sessions.MOTOR_STATE, motor[source_id] == 1))
                    for source_id, kind, value in common.identity_values(run):
                        identifiers.append((by_source[source_id].record_id, kind, value))
                    rows = common.event_rows(run)
                    found, states, inputs = step_events.run_events(rows, by_source, run.rule_id)
                    events.extend(found)
                    state_readings.extend(states)
                    input_readings.extend(inputs)
                    reader.read((*rows.observations, *common.position_observations(run)), by_source,
                                common.time_bases(run))

                for rec in recs:        # the clock each record's clock follows; every run's time bases are read
                    if rec.clock is not None:
                        rec.clock_root = clock_root(rec.clock, clock_bounds)
                step_time.clock_stretches(recs)
                set_relative(db, recs)
                step_acquisition.time_conditions(acquired, recs)        # step 0, once step 1 has the times
                set_acquisition(db, run_id, acquired)
                identities = step_identity.identities(identifiers)
                serials: dict[int, set[str]] = {}
                for row in identities:
                    if row.id_kind == "aircraft":
                        serials.setdefault(row.record_id, set()).add(row.id_hash)
                own_serials: dict[str, set[str]] = {}       # every serial number an input carries
                for rec in recs:
                    if rec.record_id in serials:
                        own_serials.setdefault(rec.input_ref, set()).update(serials[rec.record_id])
                masks = {row.id_hash: row.id_masked for row in identities if row.id_kind == "aircraft"}

                sessions, session_ambiguous = step_sessions.build_sessions(recs, readings)
                links = step_links.build_links(sessions, serials, own_serials, masks, recs)
                track_points = 0
                tracks: dict[int, step_track.Track] = {}
                for session in sessions:
                    track = step_track.build_track(session)
                    add_session(db, run_id, session, track)
                    set_members(db, session, track)
                    track_points += len(track.points)
                    tracks[id(session)] = track
                for link in links:
                    add_link(db, link)
                add_identities(db, identities)

                events += step_events.state_events(state_readings, events) + step_events.input_events(input_readings)
                events.sort(key=lambda e: (e.utc_s is None, e.utc_s or 0.0, e.rec.record_id))
                conditions = {plugin: group["condition"] for plugin, group in acquired.items()}
                actions = step_actions.build_actions(events, sessions, tracks, links, clock_bounds, conditions)
                add_events_and_actions(db, events, actions)
                intervals = step_events.warning_intervals(events)
                overlaps = step_events.overlaps(events, intervals)
                add_warning_intervals(db, intervals)
                stretches = step_events.condition_stretches(intervals)
                add_warning_conditions(db, stretches)
                add_overlaps(db, overlaps)
                add_state_intervals(db, events)
                semantics = reader.semantics(events)
                parts = reader.control_parts(events)
                control_axes = add_control_axes(db, events)
                add_axis_definitions(db, run_id, reader.definitions)
                add_control_parts(db, parts, reader.definitions)
                series = reader.series(sessions)
                measurement_values = add_measurements(db, run_id, series)
                notes = reader.notes()
                add_diagnostics(db, run_id, notes)
                assessments = step_assess.assess(sessions, events, parts, series, intervals, links)
                add_assessments(db, run_id, assessments)
                flows = step_flow.build_flows(sessions, tracks, events, intervals, links)
                add_flows(db, flows)

                common.unchanged()      # every COMMON row and the hash came from one state (issue #106)
                finish_run(db, run_id, "done")
                db.execute("COMMIT")
            except BaseException as error:
                # SQLite may have rolled the transaction back already (disk full); the first error is the one raised
                try:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    finish_run(db, run_id, "failed")
                except sqlite3.Error as second:
                    error.add_note(f"The run could not be marked failed: {second}")
                raise
            return RunSummary(
                run_id, "done", len(runs), len(recs), confirmed, ambiguous, acquired,
                time_relative=sum(1 for rec in recs if rec.rel_base is not None),
                positions=dict(Counter(rec.position.pos_status for rec in recs
                                       if rec.position is not None and rec.position.pos_status is not None)),
                position_ambiguous=position_ambiguous, session_ambiguous=session_ambiguous,
                height_rows=dict(Counter(rec.position.height_source for rec in recs
                                         if rec.position is not None and rec.position.height_source is not None)),
                sessions=dict(Counter(session.platform or "unconfirmed" for session in sessions)),
                links=dict(Counter(link.state for link in links)),
                offsets=sum(1 for link in links if link.offset_s is not None),
                identities=dict(Counter(row.id_kind for row in identities)),
                track_points=track_points,
                events=dict(Counter(event.event_type for event in events)),
                actions=dict(Counter(action.link_state for action in actions)),
                verdicts=dict(Counter(f"{a.request_verdict}/{a.execute_verdict}" for a in actions)),
                references={"used": sum(1 for e in events if e.reference is not None),
                            "refused": dict(Counter(e.refused for e in events if e.refused is not None))},
                warning_intervals=len(intervals),
                overlaps=dict(Counter(o.kind for o in overlaps)),
                warning_conditions=dict(Counter(s.result for s in stretches)),
                state_intervals=dict(Counter(e.ended_by for e in events if e.kind == step_events.STATE)),
                control_axes=control_axes,
                flow_items=dict(Counter(item.kind for item in flows)),
                measurements=dict(Counter(group.head.quantity for group in series)),
                measurement_values=measurement_values,
                control_samples={name: sum(part.counts()[number] for part in parts)
                                 for number, name in enumerate(("neutral", "non_neutral", "unknown"))},
                axis_definitions=len(reader.definitions),
                semantics=semantics,
                observation_diagnostics=dict(sum(
                    (Counter({f"{origin}/{part}/{code}": usage.records})
                     for _, origin, part, _, code, _, usage in notes), Counter())),
                assessments=dict(Counter(f"{item.rule_id}/{item.status}" for item in assessments)),
            )
        finally:
            db.close()
