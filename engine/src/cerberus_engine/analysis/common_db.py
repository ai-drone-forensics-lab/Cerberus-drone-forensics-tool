"""Read-only access to the COMMON DB an analysis run works on."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .errors import AnalysisError

# The engine reads COMMON schema 5 (migration 0005: coordinate frames GNSS_NATIVE and SOURCE_LOCAL).
COMMON_SCHEMA_VERSION = 5
# Runs that hold stored rows. A FAILED, CANCELLED or INTERRUPTED run has none the analysis may use.
USABLE_STATUS = ("SUCCEEDED", "PARTIAL")
PLATFORMS = ("aircraft", "android", "ios")


@dataclass(frozen=True, slots=True)
class CommonRun:
    common_run_id: str
    plugin_id: str
    manufacturer: str | None
    run_status: str
    started_at_utc: str
    source_input_ref: str
    source_parse_run_id: str
    mapping_version: str | None = None

    @property
    def rule_id(self) -> str:
        """The plugin rule that gave the run's rows their roles: plugin_id@mapping_version."""
        return f"{self.plugin_id}@{self.mapping_version}"


@dataclass(frozen=True, slots=True)
class SourceRecord:
    source_record_id: str
    common_run_id: str
    platform: str | None
    source_sequence: int | None
    source_file_ref: str = ""     # Evidence file_entry_id, hex


@dataclass(frozen=True, slots=True)
class RecordTimes:
    """Distinct UTC values the result rows of one source record carry.

    samples holds the times of the record itself: time_position.sample_time_utc_s, behavior.sample_time_utc_s
    and control.event_time_utc_s. media_starts and media_ends hold the media times.
    """

    samples: tuple[float, ...] = ()
    media_starts: tuple[float, ...] = ()
    media_ends: tuple[float, ...] = ()


# COMMON tables with one row per result of a source record.
RESULT_TABLES = ("time_position", "behavior", "control", "media", "aircraft", "device", "app_info", "analysis_input")
# Columns that hold the UTC time of the record itself, by result table. The names go into SQL.
RECORD_TIME_COLUMNS = (("time_position", "sample_time_utc_s"), ("behavior", "sample_time_utc_s"),
                       ("control", "event_time_utc_s"))


@dataclass(frozen=True, slots=True)
class PositionRow:
    """Position and height columns of one time_position row with the observation role of the row.
    position_status is not among them: it keeps a manufacturer's text, which the engine does not read."""

    observation_role: str | None
    latitude_deg: float | None
    longitude_deg: float | None
    position_x_m: float | None
    position_y_m: float | None
    height_m: float | None
    height_ref: str | None
    pos_basis_id: str | None
    height_basis_id: str | None


@dataclass(frozen=True, slots=True)
class RecordSamples:
    """What the time_position rows of one source record say besides its UTC time."""

    roles: tuple[str, ...] = ()                 # observation roles of the rows that describe a position
    positions: tuple[PositionRow, ...] = ()     # distinct rows that carry a position or a height, with their role
    elapsed: tuple[str, float] | None = None    # first elapsed time of the record: column name and seconds
    row_roles: tuple[str | None, ...] = ()      # roles of all its rows, None for a row without one


# control.event_role values (COMMON migration 0002) and, for a mixed row, the columns that give each role. This is
# the trigger list of COMMON itself; the engine adds nothing to it.
EVENT_ROLES = ("request", "response", "command_state", "action", "control_input")
ROLE_COLUMNS = {
    "request": ("request_command", "request_parameters_json"), "response": ("request_result",),
    "command_state": ("command_state",), "action": ("flight_action",),
    "control_input": ("control_aileron", "control_elevator", "control_throttle", "control_rudder"),
}
# behavior columns whose value is a state; a change of value is an event. on_ground is 1 or 0 by its definition.
STATE_COLUMNS = ("flight_mode", "flight_state", "flight_substate", "flight_task", "motor_state", "on_ground",
                 "tracking_state", "target_detection_state")


@dataclass(frozen=True, slots=True)
class ControlRow:
    """The event columns of one control row, as stored."""

    source_record_id: str
    observation_role: str | None
    roles: tuple[str, ...]                      # event roles of the row; a mixed row has several
    link_key: str | None
    request_command: str | None
    request_parameters_json: str | None
    request_result: str | None
    command_state: str | None
    flight_action: str | None


@dataclass(frozen=True, slots=True)
class StateRow:
    """One state value of one behavior row, or the command_state of a control row."""

    source_record_id: str
    observation_role: str | None
    column: str
    value: str                                  # text as stored; on_ground as '1' or '0'
    defined: bool                               # the value has a COMMON reading: on_ground, motor_state 1/0
    link_key: str | None = None


@dataclass(frozen=True, slots=True)
class MediaRow:
    source_record_id: str
    observation_role: str | None
    media_id: str | None
    file_name: str | None
    media_type: str | None
    start_utc_s: float | None
    end_utc_s: float | None


@dataclass(frozen=True, slots=True)
class EventRows:
    """What the control, behavior and media rows of one run hold for the events of step 4."""

    control: list[ControlRow]
    states: list[StateRow]
    warnings: list[tuple[str, str | None, str]]     # source_record_id, observation_role, warning_events_json
    media: list[MediaRow]
    boolean_results: bool                           # request_result is read as 1 approve and 0 reject


def _json_object(text: str | None) -> dict:
    """A JSON object column, or an empty object when it holds none."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _form_is_boolean(values: list[str]) -> bool:
    """Every scalar of a column is written in the true/false form of spec 9.5. A grouped value (a JSON object)
    is not a scalar. A run that writes any other scalar keeps a manufacturer's code there."""
    scalars = [value for value in values if not value.startswith("{")]
    return bool(scalars) and all(value in ("0", "1") for value in scalars)


class CommonDb:
    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise AnalysisError("INPUT_NOT_FOUND", f"The COMMON DB {self.path} does not exist.")
        self._db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version != COMMON_SCHEMA_VERSION:
            self._db.close()
            raise AnalysisError("UNSUPPORTED_VERSION", f"The COMMON DB has schema version {version}.")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CommonDb":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def sha256(self) -> str:
        digest = hashlib.sha256()
        with self.path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def runs(self) -> list[CommonRun]:
        rows = self._db.execute(
            """SELECT common_run_id, plugin_id, manufacturer, run_status, started_at_utc,
                      hex(source_input_ref), hex(source_parse_run_id), mapping_version
               FROM common_run ORDER BY started_at_utc, common_run_id"""
        )
        return [CommonRun(r[0], r[1], r[2], r[3], r[4], r[5].lower(), r[6].lower(), r[7]) for r in rows]

    def select_runs(self, common_run_ids: list[str] | None = None) -> list[CommonRun]:
        """The runs an analysis reads.

        Named runs are taken as given when they hold rows. Otherwise every usable run is taken, and of
        several loads of the same parsing attempt only the latest, so a record is not counted twice.
        """
        usable = [run for run in self.runs() if run.run_status in USABLE_STATUS]
        if common_run_ids is not None:
            known = {run.common_run_id: run for run in usable}
            missing = [run_id for run_id in common_run_ids if run_id not in known]
            if missing:
                raise AnalysisError("INPUT_NOT_FOUND", f"COMMON runs without stored rows: {missing[:5]}")
            return [known[run_id] for run_id in dict.fromkeys(common_run_ids)]
        latest: dict[tuple[str, str], CommonRun] = {}
        for run in usable:  # ordered by start time, so a later load replaces an earlier one
            latest[(run.source_input_ref, run.source_parse_run_id)] = run
        return sorted(latest.values(), key=lambda run: (run.started_at_utc, run.common_run_id))

    def records(self, run: CommonRun) -> Iterator[SourceRecord]:
        rows = self._db.execute(
            """SELECT source_record_id, common_run_id, platform, source_sequence, lower(hex(source_file_ref))
               FROM source_record
               WHERE common_run_id = ? ORDER BY source_file_ref, source_sequence IS NULL, source_sequence,
                                              source_record_id""",
            (run.common_run_id,),
        )
        for row in rows:
            yield SourceRecord(*row)

    def record_samples(self, run: CommonRun) -> dict[str, RecordSamples]:
        """Roles, positions and elapsed times of the time_position rows of a run, by source record. roles are the
        roles of the rows that describe a position: they hold a coordinate, a height or a position or height basis,
        whether or not the position is usable. A row with a time alone describes none (track.py, missing)."""
        roles: dict[str, list[str]] = {}
        row_roles: dict[str, list[str | None]] = {}
        positions: dict[str, list[PositionRow]] = {}
        elapsed: dict[str, tuple[str, float]] = {}
        for row in self._db.execute(
            """SELECT source_record_id, observation_role, latitude_deg, longitude_deg, position_x_m, position_y_m,
                      height_m, height_ref, pos_basis_id, height_basis_id,
                      boot_elapsed_s, log_elapsed_s, flight_elapsed_s
               FROM time_position WHERE common_run_id = ? ORDER BY source_record_id, occurrence""",
            (run.common_run_id,),
        ):
            record_id, role = row[0], row[1]
            describes = any(value is not None for value in (*row[2:7], row[8], row[9]))
            if describes and role is not None and role not in roles.setdefault(record_id, []):
                roles[record_id].append(role)
            if role not in row_roles.setdefault(record_id, []):
                row_roles[record_id].append(role)
            if any(value is not None for value in row[2:7]):
                position = PositionRow(role, *row[2:10])
                if position not in positions.setdefault(record_id, []):
                    positions[record_id].append(position)
            if record_id not in elapsed:
                for column, value in zip(("boot_elapsed_s", "log_elapsed_s", "flight_elapsed_s"), row[10:13]):
                    if value is not None:
                        elapsed[record_id] = (column, value)
                        break
        return {
            record_id: RecordSamples(tuple(roles.get(record_id, ())), tuple(positions.get(record_id, ())),
                                     elapsed.get(record_id), tuple(row_roles.get(record_id, ())))
            for record_id in roles.keys() | row_roles.keys() | positions.keys() | elapsed.keys()
        }

    def position_frames(self, run: CommonRun) -> dict[str, str]:
        """coordinate_frame of the position bases of a run, by basis_id."""
        rows = self._db.execute(
            "SELECT basis_id, coordinate_frame FROM value_basis WHERE common_run_id = ? AND basis_kind = 'position'",
            (run.common_run_id,),
        )
        return dict(rows.fetchall())

    def session_keys(self, run: CommonRun) -> dict[str, str]:
        """session_key of the result rows of a run, by source record. A record with two keys gets none."""
        keys: dict[str, set[str]] = {}
        for table in ("time_position", "behavior", "control", "media"):
            for record_id, key in self._db.execute(
                f"SELECT DISTINCT source_record_id, session_key FROM {table} "   # noqa: S608 - fixed table names
                "WHERE common_run_id = ? AND session_key IS NOT NULL",
                (run.common_run_id,),
            ):
                keys.setdefault(record_id, set()).add(key)
        return {record_id: next(iter(found)) for record_id, found in keys.items() if len(found) == 1}

    def ground_states(self, run: CommonRun) -> dict[str, int]:
        """behavior.on_ground by source record: 1 on the ground, 0 in the air. A record with both gets none."""
        values: dict[str, set[int]] = {}
        for record_id, value in self._db.execute(
            "SELECT source_record_id, on_ground FROM behavior WHERE common_run_id = ? AND on_ground IS NOT NULL",
            (run.common_run_id,),
        ):
            values.setdefault(record_id, set()).add(value)
        return {record_id: next(iter(found)) for record_id, found in values.items() if len(found) == 1}

    def motor_states(self, run: CommonRun) -> dict[str, int]:
        """behavior.motor_state by source record: 1 running, 0 stopped.

        The column keeps a manufacturer's code where the source has one, so it is read only when every motor_state
        of the run is written in the true/false form of spec 9.5, '1' or '0'. A run holding any other value has
        none read. A record with both gets none.
        """
        values: dict[str, set[int]] = {}
        for record_id, value in self._db.execute(
            "SELECT source_record_id, motor_state FROM behavior WHERE common_run_id = ? AND motor_state IS NOT NULL",
            (run.common_run_id,),
        ):
            if value not in ("0", "1"):
                return {}
            values.setdefault(record_id, set()).add(int(value))
        return {record_id: next(iter(found)) for record_id, found in values.items() if len(found) == 1}

    def identity_values(self, run: CommonRun) -> Iterator[tuple[str, str, str]]:
        """(source_record_id, id_kind, value) of the identifiers a run stored in the identifier columns."""
        for kind, sql in (
            ("aircraft", "SELECT source_record_id, serial_number FROM aircraft "
                         "WHERE common_run_id = ? AND serial_number IS NOT NULL"),
            ("device", "SELECT source_record_id, model FROM device WHERE common_run_id = ? AND model IS NOT NULL"),
            ("app", "SELECT source_record_id, app_id FROM app_info WHERE common_run_id = ? AND app_id IS NOT NULL"),
            ("account", "SELECT source_record_id, account_email FROM app_info "
                        "WHERE common_run_id = ? AND account_email IS NOT NULL"),
        ):
            for record_id, value in self._db.execute(sql, (run.common_run_id,)):
                yield record_id, kind, value

    def source_record(self, source_record_id: str) -> dict | None:
        """One source record with its COMMON run and the location of each of its result rows, for a trace."""
        cursor = self._db.execute(
            """SELECT source_record_id, common_run_id, lower(hex(source_input_ref)), lower(hex(source_file_ref)),
                      parent_record_id, platform, record_kind, source_sequence, record_locator
               FROM source_record WHERE source_record_id = ?""",
            (source_record_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        keys = ("source_record_id", "common_run_id", "source_input_ref", "source_file_ref", "parent_record_id",
                "platform", "record_kind", "source_sequence", "record_locator")
        record = dict(zip(keys, row))
        record["record_locator"] = json.loads(record["record_locator"])
        run = self._db.execute(
            """SELECT common_run_id, plugin_id, manufacturer, parser_version, mapping_version, normalization_version,
                      run_status, started_at_utc, lower(hex(source_parse_run_id))
               FROM common_run WHERE common_run_id = ?""",
            (record["common_run_id"],),
        ).fetchone()
        record["run"] = dict(zip(("common_run_id", "plugin_id", "manufacturer", "parser_version", "mapping_version",
                                  "normalization_version", "run_status", "started_at_utc", "source_parse_run_id"), run))
        record["rows"] = []
        for table in RESULT_TABLES:
            for occurrence, role, location in self._db.execute(
                f"SELECT occurrence, observation_role, source_location FROM {table} "   # noqa: S608 - fixed names
                "WHERE source_record_id = ? ORDER BY occurrence",
                (source_record_id,),
            ):
                record["rows"].append({"table": table, "occurrence": occurrence, "observation_role": role,
                                       "source_location": json.loads(location)})
        return record

    def aircraft_models(self, run: CommonRun) -> dict[str, str]:
        """aircraft.model by source record. A record naming two models gets none."""
        models: dict[str, set[str]] = {}
        for record_id, model in self._db.execute(
            "SELECT source_record_id, model FROM aircraft WHERE common_run_id = ? AND model IS NOT NULL",
            (run.common_run_id,),
        ):
            models.setdefault(record_id, set()).add(model)
        return {record_id: next(iter(found)) for record_id, found in models.items() if len(found) == 1}

    def record_times(self, run: CommonRun) -> dict[str, RecordTimes]:
        """UTC values of the time_position, behavior, control and media rows of a run, by source record."""
        found: dict[str, set[float]] = {}
        starts: dict[str, list[float]] = {}
        ends: dict[str, list[float]] = {}
        for table, column in RECORD_TIME_COLUMNS:
            for record_id, value in self._db.execute(
                f"SELECT DISTINCT source_record_id, {column} FROM {table} "      # noqa: S608 - fixed names
                f"WHERE common_run_id = ? AND {column} IS NOT NULL",
                (run.common_run_id,),
            ):
                found.setdefault(record_id, set()).add(value)
        samples = {record_id: sorted(values) for record_id, values in found.items()}
        for record_id, start, end in self._db.execute(
            """SELECT source_record_id, media_start_utc_s, media_end_utc_s FROM media
               WHERE common_run_id = ? AND (media_start_utc_s IS NOT NULL OR media_end_utc_s IS NOT NULL)
               ORDER BY 1, occurrence""",
            (run.common_run_id,),
        ):
            if start is not None and start not in starts.setdefault(record_id, []):
                starts[record_id].append(start)
            if end is not None and end not in ends.setdefault(record_id, []):
                ends[record_id].append(end)
        return {
            record_id: RecordTimes(
                tuple(samples.get(record_id, ())), tuple(starts.get(record_id, ())), tuple(ends.get(record_id, ()))
            )
            for record_id in samples.keys() | starts.keys() | ends.keys()
        }

    def record_rel_times(self, run: CommonRun) -> dict[str, tuple[tuple[str, float], ...]]:
        """Seconds on a relative clock of the time_position rows of a run, by source record (step 1): each distinct
        (clock, seconds). A row counts when it has no UTC time, its time basis reads a relative clock
        (value_basis.time_basis 'relative', spec 4.3) and it holds exactly one of the elapsed columns; a row with two
        does not say which of them its basis describes. The clock is named by what COMMON states, within the Evidence
        input: clock.id of the basis, else its reference_key, else its basis_key and the file; the elapsed column is
        part of the name, so two counters are never one clock because they share a reference."""
        found: dict[str, set[tuple[str, float]]] = {}
        for record_id, file_ref, boot, log, flight, key, reference, text in self._db.execute(
            """SELECT t.source_record_id, lower(hex(s.source_file_ref)), t.boot_elapsed_s, t.log_elapsed_s,
                      t.flight_elapsed_s, v.basis_key, v.reference_key, v.uncertainty_json
               FROM time_position t
               JOIN value_basis v ON v.basis_id = t.time_basis_id AND v.common_run_id = t.common_run_id
               JOIN source_record s ON s.source_record_id = t.source_record_id
               WHERE t.common_run_id = ? AND t.sample_time_utc_s IS NULL AND v.time_basis = 'relative'""",
            (run.common_run_id,),
        ):
            values = [(column, value) for column, value in (("boot_elapsed_s", boot), ("log_elapsed_s", log),
                                                            ("flight_elapsed_s", flight)) if value is not None]
            if len(values) != 1:
                continue
            column, value = values[0]
            clock = _json_object(text).get("clock")
            clock_id = clock.get("id") if isinstance(clock, dict) else None
            if isinstance(clock_id, str) and clock_id:
                name = f"{run.source_input_ref}|clock|{clock_id}|{column}"
            elif reference:
                name = f"{run.source_input_ref}|reference|{reference}|{column}"
            else:
                name = f"{run.source_input_ref}|file|{file_ref}|{key}|{column}"
            found.setdefault(record_id, set()).add((name, float(value)))
        return {record_id: tuple(sorted(entries)) for record_id, entries in found.items()}

    def time_clocks(self, run: CommonRun) -> dict[str, tuple[str, tuple[str, float, float] | None]]:
        """The clock each time basis of a run reads (spec 4.3, value_basis.uncertainty_json.clock): basis_key ->
        (clock name, (followed clock name, offset_min_s, offset_max_s) or None). The name is clock.id, else the
        basis_key itself. A clock that follows another reads it plus an offset between the two bounds. An entry
        that is not of that form is not read."""
        clocks: dict[str, tuple[str, tuple[str, float, float] | None]] = {}
        for key, text in self._db.execute(
            "SELECT basis_key, uncertainty_json FROM value_basis WHERE common_run_id = ? AND basis_kind = 'time'",
            (run.common_run_id,),
        ):
            clock = _json_object(text).get("clock")
            clock = clock if isinstance(clock, dict) else {}
            name = clock.get("id") if isinstance(clock.get("id"), str) and clock.get("id") else key
            follows, low, high = clock.get("follows"), clock.get("offset_min_s"), clock.get("offset_max_s")
            bound = None
            if (isinstance(follows, str) and follows and follows != name
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (low, high))
                    and low <= high):
                bound = (follows, float(low), float(high))
            clocks[key] = (name, bound)
        return clocks

    def record_clocks(self, run: CommonRun) -> dict[str, str]:
        """The clock of the time of each record of a run: that of the COMMON time basis of its own time rows, or of
        its media rows when it has none (time_clocks). A record whose times come from two clocks gets none."""
        names = {key: name for key, (name, _) in self.time_clocks(run).items()}
        keys: dict[str, set[str]] = {}
        for table, column in RECORD_TIME_COLUMNS:
            for record_id, key in self._db.execute(
                f"SELECT DISTINCT t.source_record_id, v.basis_key FROM {table} t "      # noqa: S608 - fixed names
                f"JOIN value_basis v ON v.basis_id = t.time_basis_id "
                f"WHERE t.common_run_id = ? AND t.{column} IS NOT NULL",
                (run.common_run_id,),
            ):
                keys.setdefault(record_id, set()).add(key)
        media: dict[str, set[str]] = {}
        for record_id, key in self._db.execute(
            """SELECT DISTINCT t.source_record_id, v.basis_key FROM media t
               JOIN value_basis v ON v.basis_id = t.time_basis_id
               WHERE t.common_run_id = ? AND (t.media_start_utc_s IS NOT NULL OR t.media_end_utc_s IS NOT NULL)""",
            (run.common_run_id,),
        ):
            media.setdefault(record_id, set()).add(key)
        for record_id, found in media.items():
            keys.setdefault(record_id, found)
        clocks = {record_id: {names.get(key, key) for key in found} for record_id, found in keys.items()}
        return {record_id: next(iter(found)) for record_id, found in clocks.items() if len(found) == 1}

    def event_rows(self, run: CommonRun) -> EventRows:
        """The control, behavior and media rows of a run that step 4 turns into events."""
        control: list[ControlRow] = []
        states: list[StateRow] = []
        results: list[str] = []
        for row in self._db.execute(
            """SELECT source_record_id, observation_role, event_role, link_key, request_command,
                      request_parameters_json, request_result, command_state, flight_action, control_aileron,
                      control_elevator, control_throttle, control_rudder
               FROM control WHERE common_run_id = ? ORDER BY source_record_id, occurrence""",
            (run.common_run_id,),
        ):
            record_id, role, event_role, link_key = row[:4]
            columns = dict(zip(("request_command", "request_parameters_json", "request_result", "command_state",
                                "flight_action", "control_aileron", "control_elevator", "control_throttle",
                                "control_rudder"), row[4:]))
            if event_role in EVENT_ROLES:
                roles = (event_role,)
            elif event_role == "mixed":
                roles = tuple(name for name in EVENT_ROLES
                              if any(columns[column] is not None for column in ROLE_COLUMNS[name]))
            else:
                roles = ()
            if not roles:
                continue
            control.append(ControlRow(record_id, role, roles, link_key, *row[4:9]))
            if "response" in roles and columns["request_result"] is not None:
                results.append(columns["request_result"])
            if "command_state" in roles and columns["command_state"] is not None:
                states.append(StateRow(record_id, role, "command_state", columns["command_state"], False, link_key))
        motor_defined = True
        motor_values = [value for (value,) in self._db.execute(
            "SELECT DISTINCT motor_state FROM behavior WHERE common_run_id = ? AND motor_state IS NOT NULL",
            (run.common_run_id,))]
        if motor_values and not all(value in ("0", "1") for value in motor_values):
            motor_defined = False
        warnings = []
        for row in self._db.execute(
            f"""SELECT source_record_id, observation_role, warning_events_json, {", ".join(STATE_COLUMNS)}
                FROM behavior WHERE common_run_id = ? ORDER BY source_record_id, occurrence""",   # noqa: S608
            (run.common_run_id,),
        ):
            record_id, role, warning = row[:3]
            if warning is not None:
                warnings.append((record_id, role, warning))
            for column, value in zip(STATE_COLUMNS, row[3:]):
                if value is None:
                    continue
                defined = column == "on_ground" or (column == "motor_state" and motor_defined)
                states.append(StateRow(record_id, role, column, str(value), defined))
        media = [MediaRow(*row) for row in self._db.execute(
            """SELECT source_record_id, observation_role, media_id, file_name, media_type, media_start_utc_s,
                      media_end_utc_s
               FROM media WHERE common_run_id = ? AND (media_start_utc_s IS NOT NULL OR media_end_utc_s IS NOT NULL)
               ORDER BY source_record_id, occurrence""",
            (run.common_run_id,),
        )]
        return EventRows(control, states, warnings, media, _form_is_boolean(results))

    def models(self, run: CommonRun) -> list[str]:
        rows = self._db.execute(
            "SELECT DISTINCT model FROM aircraft WHERE common_run_id = ? AND model IS NOT NULL ORDER BY 1",
            (run.common_run_id,),
        )
        return [row[0] for row in rows]

    def platform_counts(self, run: CommonRun) -> dict[str | None, int]:
        rows = self._db.execute(
            "SELECT platform, count(*) FROM source_record WHERE common_run_id = ? GROUP BY platform",
            (run.common_run_id,),
        )
        return dict(rows.fetchall())
