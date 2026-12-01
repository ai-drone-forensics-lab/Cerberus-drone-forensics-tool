"""Read-only access to the COMMON DB an analysis run works on."""

import hashlib
import json
import sqlite3
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .contract import KEY as OBSERVATIONS_KEY
from .errors import AnalysisError

# The engine reads COMMON schema 5 (migration 0005: coordinate frames GNSS_NATIVE and SOURCE_LOCAL).
COMMON_SCHEMA_VERSION = 5
# The SQLite WAL file and its wal-index (-shm), as sqlite.org/fileformat2.html and walformat.html give them: a
# 32-byte WAL header, then frames of a 24-byte header and one page; the wal-index starts with two equal copies
# of a 48-byte header (mxFrame at 16, the salts at 32) and keeps nBackfill at 96.
WAL_MAGIC = (0x377F0682, 0x377F0683)
WAL_HEADER_SIZE = 32
WAL_FRAME_HEADER_SIZE = 24
WAL_INDEX_HEADER_SIZE = 48
WAL_INDEX_READ = 100
SNAPSHOT_TRIES = 20
SNAPSHOT_WAIT_S = 0.05
HASH_CHUNK_PAGES = 256
UNREADABLE = object()       # a wal-index that could not be read as one header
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
    # control_aileron, control_elevator, control_throttle and control_rudder as stored: the source's own scale
    axes: tuple[float | None, ...] = (None, None, None, None)
    occurrence: int = 0                         # with source_record_id, the row: its envelope is found by it (#171)


@dataclass(frozen=True, slots=True)
class StateRow:
    """One state value of one behavior row, or the command_state of a control row."""

    source_record_id: str
    observation_role: str | None
    column: str
    value: str                                  # text as stored; on_ground as '1' or '0'
    defined: bool                               # the value has a COMMON reading: on_ground, motor_state 1/0
    link_key: str | None = None
    meaning: object = None                      # quality_json.<column>.context.code_meaning as stored (spec 9.6)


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
class ObservationRow:
    """The common_observations envelope of one time_position, behavior or control row, as stored (issue #171): the
    value of that key beside the columns of its quality_json."""

    table: str
    source_record_id: str
    occurrence: int
    found: object


@dataclass(frozen=True, slots=True)
class EventRows:
    """What the control, behavior and media rows of one run hold for the events of step 4."""

    control: list[ControlRow]
    states: list[StateRow]
    # source_record_id, observation_role, warning_events_json and its quality context warning_bits as stored
    warnings: list[tuple[str, str | None, str, object]]
    media: list[MediaRow]
    boolean_results: bool                           # request_result is read as 1 approve and 0 reject
    observations: tuple[ObservationRow, ...] = ()   # the control and behavior rows that carry common_observations


def _json_object(text: str | None) -> dict:
    """A JSON object column, or an empty object when it holds none."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _contexts(text: str | None, key: str) -> dict[str, object]:
    """The context entry <key> of each column of a quality_json text, as stored: column -> value (spec 9.6). The
    engine reads the common keys code_meaning and warning_bits there and no key a plugin names for itself."""
    if not text or key not in text:
        return {}
    quality = _json_object(text)
    found = {}
    for column, entry in quality.items():
        context = entry.get("context") if isinstance(entry, dict) else None
        if isinstance(context, dict) and key in context:
            found[column] = context[key]
    return found


def _row_entry(text: str | None, key: str) -> tuple[bool, object]:
    """The value a quality_json text holds under a key beside its columns: (True, value), or (False, None) when it
    has no such key. The engine reads the common key common_observations there (issue #171)."""
    if not text or key not in text:
        return False, None
    quality = _json_object(text)
    return (True, quality[key]) if key in quality else (False, None)


def _form_is_boolean(values: list[str]) -> bool:
    """Every scalar of a column is written in the true/false form of spec 9.5. A grouped value (a JSON object)
    is not a scalar. A run that writes any other scalar keeps a manufacturer's code there."""
    scalars = [value for value in values if not value.startswith("{")]
    return bool(scalars) and all(value in ("0", "1") for value in scalars)


def _wal_index(path: Path) -> tuple[bytes, int] | None | object:
    """The wal-index header and nBackfill of the DB at path, None when its -wal holds nothing, or UNREADABLE."""
    try:
        if path.with_name(path.name + "-wal").stat().st_size == 0:
            return None
    except FileNotFoundError:
        return None
    try:
        with path.with_name(path.name + "-shm").open("rb") as stream:
            data = stream.read(WAL_INDEX_READ)
    except FileNotFoundError:
        return UNREADABLE
    size = WAL_INDEX_HEADER_SIZE
    if len(data) < WAL_INDEX_READ or data[:size] != data[size:2 * size] or data[12] != 1:
        return UNREADABLE
    return data[:size], struct.unpack_from("=I", data, 96)[0]


class CommonDb:
    """The COMMON DB as one committed state (issue #93).

    Every query of an analysis run or of a trace, and the hash, have to see the same committed state, while the
    plugins go on loading other inputs into the same DB. How depends on the journal mode of the file:

        WAL       one read transaction is begun and kept until close. A WAL reader does not block writers, so
                  loads go on and are not seen; commits only in the -wal file are part of the state.
        rollback  (the default of the COMMON DB) a reader holding its lock blocks every commit of a writer until
                  it lets go, for the whole analysis. So no transaction is kept: each query reads on its own, and
                  unchanged() tells whether any other connection committed since the DB was opened
                  (PRAGMA data_version). A run or a trace that saw a commit stops instead of mixing two states
                  (issue #106: an analysis beside a load).

    The connection is read-only and does not checkpoint on close: the DB file and its -wal are left as they are,
    and no copy of the DB is made.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise AnalysisError("INPUT_NOT_FOUND", f"The COMMON DB {self.path} does not exist.")
        self._db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True, isolation_level=None)
        try:
            self._db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            self._held = self._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            if self._held:
                self._wal = self._begin_snapshot()
            else:       # rollback journal: no lock is kept, a change is found by the data version
                self._wal = None
                self._version = self._db.execute("PRAGMA data_version").fetchone()[0]
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
        except BaseException:
            self._db.close()
            raise
        if version != COMMON_SCHEMA_VERSION:
            self._db.close()
            raise AnalysisError("UNSUPPORTED_VERSION", f"The COMMON DB has schema version {version}.")

    def unchanged(self) -> None:
        """Raise when another connection committed to the COMMON DB since it was opened. In WAL mode the kept read
        transaction holds one state, and nothing it reads can change."""
        if not self._held and self._db.execute("PRAGMA data_version").fetchone()[0] != self._version:
            raise AnalysisError("INPUT_READ_FAILED",
                                f"The COMMON DB {self.path} was changed by another connection while it was read; "
                                "run again once the load is done.")

    def _begin_snapshot(self) -> tuple[bytes, int] | None:
        """Begin the read transaction. Gives the wal-index header it reads with and the frames then in the DB
        file (nBackfill), or None when the -wal holds nothing. The wal-index is read before and after the
        transaction begins; when it did not change between the two, it is the header the transaction took."""
        for _ in range(SNAPSHOT_TRIES):
            before = _wal_index(self.path)
            self._db.execute("BEGIN")
            self._db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            wal_mode = self._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            after = _wal_index(self.path)
            if after is not UNREADABLE and before == after:
                return after if wal_mode else None
            self._db.execute("ROLLBACK")
            time.sleep(SNAPSHOT_WAIT_S)
        raise AnalysisError("INPUT_READ_FAILED",
                            f"No stable read snapshot of the COMMON DB {self.path}: its -wal index kept changing "
                            "or could not be read.")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CommonDb":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def sha256(self) -> str:
        """SHA-256 of the pages the read snapshot holds, in page order (issue #93). A page a commit put only in
        the -wal is taken from its newest frame the snapshot sees, every other page from the DB file. When the
        -wal holds nothing the DB file has not taken in, this is the SHA-256 of the DB file, the value runs before
        #93 recorded, so their trace still matches. In rollback mode the file is hashed under a short read
        transaction, so no writer changes it meanwhile; a commit before or after that is found by unchanged()."""
        if self._held:
            return self._hash()
        self._db.execute("BEGIN")
        try:
            self._db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            return self._hash()
        finally:
            self._db.execute("COMMIT")

    def _hash(self) -> str:
        page_size = self._db.execute("PRAGMA page_size").fetchone()[0]
        pages = self._db.execute("PRAGMA page_count").fetchone()[0]
        frames = self._wal_frames(page_size, pages)
        digest = hashlib.sha256()
        wal = self.path.with_name(self.path.name + "-wal").open("rb") if frames else None
        try:
            with self.path.open("rb") as stream:
                for first in range(1, pages + 1, HASH_CHUNK_PAGES):
                    count = min(HASH_CHUNK_PAGES, pages - first + 1)
                    stream.seek((first - 1) * page_size)
                    data = stream.read(count * page_size)
                    whole = len(data) // page_size          # pages of the chunk the DB file has
                    if whole == count and not any(first + i in frames for i in range(count)):
                        digest.update(data)
                        continue
                    chunk = bytearray(data[:whole * page_size]) + bytearray((count - whole) * page_size)
                    for index in range(count):
                        offset = frames.get(first + index)
                        if offset is None:
                            if index >= whole:
                                raise AnalysisError("INPUT_READ_FAILED",
                                                    f"Page {first + index} of the COMMON DB {self.path} is in "
                                                    "neither the DB file nor its -wal.")
                            continue
                        wal.seek(offset)
                        page = wal.read(page_size)
                        if len(page) != page_size:
                            raise AnalysisError("INPUT_READ_FAILED", f"The -wal of {self.path} ends inside a frame.")
                        chunk[index * page_size:(index + 1) * page_size] = page
                    digest.update(chunk)
        finally:
            if wal is not None:
                wal.close()
        return digest.hexdigest()

    def _wal_frames(self, page_size: int, pages: int) -> dict[int, int]:
        """The pages the snapshot reads from the -wal: page number -> file offset of its newest frame up to the
        snapshot's last frame (mxFrame). Empty when the DB file holds every frame the snapshot sees; no
        checkpoint can then change those pages while the transaction is open. While the snapshot reads from
        the -wal, SQLite does not restart the -wal, so the frames it sees stay where they are."""
        if self._wal is None:
            return {}
        header, backfilled = self._wal
        last_frame = struct.unpack_from("=I", header, 16)[0]
        if backfilled >= last_frame:
            return {}
        salts = header[32:40]
        unreadable = f"The -wal of the COMMON DB {self.path} does not match its wal-index."
        found: dict[int, int] = {}
        with self.path.with_name(self.path.name + "-wal").open("rb") as stream:
            head = stream.read(WAL_HEADER_SIZE)
            if len(head) < WAL_HEADER_SIZE or struct.unpack_from(">I", head)[0] not in WAL_MAGIC \
                    or struct.unpack_from(">I", head, 8)[0] != page_size or head[16:24] != salts:
                raise AnalysisError("INPUT_READ_FAILED", unreadable)
            commit = 0
            for index in range(last_frame):
                offset = WAL_HEADER_SIZE + index * (WAL_FRAME_HEADER_SIZE + page_size)
                stream.seek(offset)
                frame = stream.read(WAL_FRAME_HEADER_SIZE)
                if len(frame) < WAL_FRAME_HEADER_SIZE or frame[8:16] != salts:
                    raise AnalysisError("INPUT_READ_FAILED", unreadable)
                page, commit = struct.unpack_from(">II", frame)
                if page <= pages:
                    found[page] = offset + WAL_FRAME_HEADER_SIZE
        if commit != pages:     # the last frame seen is the commit of the state read, of that many pages
            raise AnalysisError("INPUT_READ_FAILED", unreadable)
        return found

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

    def home_points(self, run: CommonRun) -> dict[str, tuple[float, float]]:
        """The home point a record of a run states, by source record: latitude and longitude of its time_position
        rows of the role home_point, whose meaning spec 11.7 fixes (the point the aircraft returns to). A record
        with two different home points, and a point at 0/0, give none (issue #115)."""
        found: dict[str, set[tuple[float, float]]] = {}
        for record_id, lat, lon in self._db.execute(
            """SELECT source_record_id, latitude_deg, longitude_deg FROM time_position
               WHERE common_run_id = ? AND observation_role = 'home_point' AND latitude_deg IS NOT NULL""",
            (run.common_run_id,),
        ):
            if lat != 0 or lon != 0:
                found.setdefault(record_id, set()).add((lat, lon))
        return {record_id: next(iter(points)) for record_id, points in found.items() if len(points) == 1}

    def horizontal_speeds(self, run: CommonRun) -> dict[str, float]:
        """behavior.horizontal_speed_m_s of a run as COMMON holds it, by source record; of several rows the highest
        (issue #115). No speed is computed from positions."""
        return dict(self._db.execute(
            """SELECT source_record_id, max(horizontal_speed_m_s) FROM behavior
               WHERE common_run_id = ? AND horizontal_speed_m_s IS NOT NULL GROUP BY source_record_id""",
            (run.common_run_id,),
        ).fetchall())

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
        record["positions"] = {         # the position and height columns of its time_position rows, by occurrence
            row[0]: PositionRow(*row[1:]) for row in self._db.execute(
                """SELECT occurrence, observation_role, latitude_deg, longitude_deg, position_x_m, position_y_m,
                          height_m, height_ref, pos_basis_id, height_basis_id
                   FROM time_position WHERE source_record_id = ?""", (source_record_id,))}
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
        observations: list[ObservationRow] = []
        for row in self._db.execute(
            """SELECT source_record_id, observation_role, event_role, link_key, request_command,
                      request_parameters_json, request_result, command_state, flight_action, control_aileron,
                      control_elevator, control_throttle, control_rudder, quality_json, occurrence
               FROM control WHERE common_run_id = ? ORDER BY source_record_id, occurrence""",
            (run.common_run_id,),
        ):
            record_id, role, event_role, link_key = row[:4]
            carried, found = _row_entry(row[13], OBSERVATIONS_KEY)
            if carried:     # before the roles are looked at: a row without a role may carry an envelope
                observations.append(ObservationRow("control", record_id, row[14], found))
            columns = dict(zip(("request_command", "request_parameters_json", "request_result", "command_state",
                                "flight_action", "control_aileron", "control_elevator", "control_throttle",
                                "control_rudder"), row[4:13]))
            if event_role in EVENT_ROLES:
                roles = (event_role,)
            elif event_role == "mixed":
                roles = tuple(name for name in EVENT_ROLES
                              if any(columns[column] is not None for column in ROLE_COLUMNS[name]))
            else:
                roles = ()
            if not roles:
                continue
            control.append(ControlRow(record_id, role, roles, link_key, *row[4:9], axes=tuple(row[9:13]),
                                      occurrence=row[14]))
            if "response" in roles and columns["request_result"] is not None:
                results.append(columns["request_result"])
            if "command_state" in roles and columns["command_state"] is not None:
                meaning = _contexts(row[13], "code_meaning").get("command_state")
                states.append(StateRow(record_id, role, "command_state", columns["command_state"], False, link_key,
                                       meaning))
        motor_defined = True
        motor_values = [value for (value,) in self._db.execute(
            "SELECT DISTINCT motor_state FROM behavior WHERE common_run_id = ? AND motor_state IS NOT NULL",
            (run.common_run_id,))]
        if motor_values and not all(value in ("0", "1") for value in motor_values):
            motor_defined = False
        warnings = []
        for row in self._db.execute(
            f"""SELECT source_record_id, observation_role, warning_events_json, quality_json, occurrence,
                       {", ".join(STATE_COLUMNS)}
                FROM behavior WHERE common_run_id = ? ORDER BY source_record_id, occurrence""",   # noqa: S608
            (run.common_run_id,),
        ):
            record_id, role, warning, quality = row[:4]
            carried, found = _row_entry(quality, OBSERVATIONS_KEY)
            if carried:
                observations.append(ObservationRow("behavior", record_id, row[4], found))
            meanings = _contexts(quality, "code_meaning")
            if warning is not None:
                warnings.append((record_id, role, warning, _contexts(quality, "warning_bits").get("warning_events_json")))
            for column, value in zip(STATE_COLUMNS, row[5:]):
                if value is None:
                    continue
                defined = column == "on_ground" or (column == "motor_state" and motor_defined)
                states.append(StateRow(record_id, role, column, str(value), defined, None, meanings.get(column)))
        media = [MediaRow(*row) for row in self._db.execute(
            """SELECT source_record_id, observation_role, media_id, file_name, media_type, media_start_utc_s,
                      media_end_utc_s
               FROM media WHERE common_run_id = ? AND (media_start_utc_s IS NOT NULL OR media_end_utc_s IS NOT NULL)
               ORDER BY source_record_id, occurrence""",
            (run.common_run_id,),
        )]
        return EventRows(control, states, warnings, media, _form_is_boolean(results), tuple(observations))

    def position_observations(self, run: CommonRun) -> list[ObservationRow]:
        """The time_position rows of a run that carry common_observations (issue #171). Only rows whose quality_json
        names the key are parsed."""
        rows = []
        for record_id, occurrence, quality in self._db.execute(
            """SELECT source_record_id, occurrence, quality_json FROM time_position
               WHERE common_run_id = ? AND instr(quality_json, ?) > 0 ORDER BY source_record_id, occurrence""",
            (run.common_run_id, OBSERVATIONS_KEY),
        ):
            carried, found = _row_entry(quality, OBSERVATIONS_KEY)
            if carried:
                rows.append(ObservationRow("time_position", record_id, occurrence, found))
        return rows

    def time_bases(self, run: CommonRun) -> set[str]:
        """The ids of the time bases of a run: the bases a time reference of the run may name."""
        return {basis_id for (basis_id,) in self._db.execute(
            "SELECT basis_id FROM value_basis WHERE common_run_id = ? AND basis_kind = 'time'", (run.common_run_id,))}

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
