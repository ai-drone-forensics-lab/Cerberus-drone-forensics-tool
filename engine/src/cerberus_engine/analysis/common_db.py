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
    """Position and height columns of one time_position row. position_status is not among them: it keeps a
    manufacturer's text, which the engine does not read."""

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

    roles: tuple[str, ...] = ()                 # observation roles of the rows
    positions: tuple[PositionRow, ...] = ()     # distinct rows that carry a position or a height
    elapsed: tuple[str, float] | None = None    # first elapsed time of the record: column name and seconds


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
                      hex(source_input_ref), hex(source_parse_run_id)
               FROM common_run ORDER BY started_at_utc, common_run_id"""
        )
        return [CommonRun(r[0], r[1], r[2], r[3], r[4], r[5].lower(), r[6].lower()) for r in rows]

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
        """Roles, positions and elapsed times of the time_position rows of a run, by source record."""
        roles: dict[str, list[str]] = {}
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
            if role is not None and role not in roles.setdefault(record_id, []):
                roles[record_id].append(role)
            if any(value is not None for value in row[2:7]):
                position = PositionRow(*row[2:10])
                if position not in positions.setdefault(record_id, []):
                    positions[record_id].append(position)
            if record_id not in elapsed:
                for column, value in zip(("boot_elapsed_s", "log_elapsed_s", "flight_elapsed_s"), row[10:13]):
                    if value is not None:
                        elapsed[record_id] = (column, value)
                        break
        return {
            record_id: RecordSamples(tuple(roles.get(record_id, ())), tuple(positions.get(record_id, ())),
                                     elapsed.get(record_id))
            for record_id in roles.keys() | positions.keys() | elapsed.keys()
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
