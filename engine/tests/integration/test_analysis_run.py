"""Analysis run on a COMMON DB built from the repository migrations.

Run row and base records, step 0 (acquisition), step 1 (record time, clock offset), step 2 (position check),
step 3 (sessions, session links, identifiers), step 6 (tracks), step 4 (events, event chains), step 5 (verdicts),
step 7 (the course of an action), step 8 (the flow of a session), step 9 (the common observation contract), step 10
(assessments) and the trace back to the evidence.
"""

import hashlib
import json
import math
import sqlite3
import statistics
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "engine" / "src"))

from cerberus_engine.analysis import AnalysisError, links, run_analysis  # noqa: E402
from cerberus_engine.analysis.acquisition import condition  # noqa: E402
from cerberus_engine.analysis.common_db import RecordTimes  # noqa: E402
from cerberus_engine.analysis.identity import mask  # noqa: E402
from cerberus_engine.analysis.record_time import record_time  # noqa: E402
from cerberus_engine.analysis.records import Rec  # noqa: E402

INPUT_A, INPUT_B, INPUT_C, INPUT_D, FILE_1, FILE_2, FILE_3, FILE_4, CASE = (
    bytes([n]) * 16 for n in (1, 2, 4, 7, 3, 5, 6, 8, 9))
LOCATION = '{"record_locator":{"line":1},"fields":[{"field_path":"t"}]}'
PLUGIN = "potensic_atom2"
BASES = {   # (basis_kind, variant) -> unit, time_basis, coordinate_frame
    ("time", "UTC"): ("s", "UTC", None), ("time", "relative"): ("s", "relative", None),
    ("time", "CAM"): ("s", "UTC", None),            # a second UTC clock, as a camera log keeps beside an app log
    ("time", "CAMSET"): ("s", "UTC", None),         # a camera clock the app set to its own clock in whole seconds
    ("time", "APPA"): ("s", "UTC", None), ("time", "APPB"): ("s", "UTC", None),   # two log files of one phone
    ("time", "CAMBAD"): ("s", "UTC", None),         # a clock whose bounds are given the wrong way round
    ("time", "BOOTA"): ("s", "relative", None), ("time", "BOOTB"): ("s", "relative", None),   # two named counters
    ("position", "WGS84"): ("deg", None, "WGS84"), ("position", "NEU"): ("m", None, "NEU"),
    ("position", "NEU2"): ("m", None, "NEU"), ("height", "takeoff"): ("m", None, None), ("height", "second"): ("m", None, None),
    ("position", "GNSS_NATIVE"): ("deg", None, "GNSS_NATIVE"), ("position", "SOURCE_LOCAL"): ("m", None, "SOURCE_LOCAL"),
}

UNCERTAINTY = {   # value_basis.uncertainty_json of a variant (spec 4.3)
    ("time", "CAMSET"): '{"clock":{"follows":"UTC","offset_min_s":-1.0,"offset_max_s":0.0}}',
    ("time", "APPA"): '{"clock":{"id":"phone"}}', ("time", "APPB"): '{"clock":{"id":"phone"}}',
    ("time", "CAMBAD"): '{"clock":{"follows":"UTC","offset_min_s":0.0,"offset_max_s":-1.0}}',
    ("time", "BOOTA"): '{"clock":{"id":"boot-1"}}', ("time", "BOOTB"): '{"clock":{"id":"boot-2"}}',
}


class CommonFixture:
    """A COMMON DB with the rows a test names. Constraints of the real schema apply to every insert."""

    def __init__(self, folder: Path, schema_version: int = 5):
        self.path = folder / f"common-v{schema_version}.db"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        for script in sorted((REPO / "database/common/migrations").glob("[0-9]*.sql")):
            if int(script.name[:4]) <= schema_version:
                self.db.executescript(script.read_text(encoding="utf-8"))
        assert self.db.execute("PRAGMA user_version").fetchone()[0] == schema_version
        self.db.execute("PRAGMA foreign_keys = ON")
        self._sequence: dict[str, int] = {}
        self._file: dict[str, bytes] = {}

    def run(self, run_id, *, input_ref=INPUT_A, parse_run=1, status="SUCCEEDED", started="2026-01-01T00:00:00Z",
            plugin=PLUGIN):
        finished = None if status == "RUNNING" else "2026-01-01T01:00:00Z"
        self.db.execute(
            """INSERT INTO common_run (common_run_id, case_ref, plugin_id, manufacturer, mapping_version,
                   normalization_version, schema_version, config_hash, run_status, started_at_utc, finished_at_utc,
                   source_manifest_json, source_input_ref, source_parse_run_id)
               VALUES (?, ?, ?, 'Potensic', '0.2.0', '0.2.0', '4', ?, ?, ?, ?, '{"inputs":{},"files":{}}', ?, ?)""",
            (run_id, CASE, plugin, "a" * 64, status, started, finished, input_ref, bytes([parse_run]) * 16),
        )
        return run_id

    def record(self, run_id, record_id, platform, *, input_ref=INPUT_A, file_ref=FILE_1, kind="state_sample",
               numbered=True):
        sequence = self._sequence.get(run_id, 0)
        self._sequence[run_id] = sequence + 1
        sequence = sequence if numbered else None
        self._file[record_id] = file_ref
        self.db.execute(
            """INSERT INTO source_record (source_record_id, common_run_id, source_input_ref, source_file_ref, platform,
                   record_kind, record_locator, source_sequence, record_identity_key)
               VALUES (?, ?, ?, ?, ?, ?, '{"line":1}', ?, ?)""",
            (record_id, run_id, input_ref, file_ref, platform, kind, sequence, record_id),
        )
        return record_id

    @staticmethod
    def basis_id(run_id, kind="time", variant="UTC"):
        """The id of a basis of a run: readable for a readable run id, a UUID for a run whose id is one, as the stored
        ids are and as the contract of issue #171 names a basis."""
        name = f"{run_id}.{kind}.{variant}"
        try:
            uuid.UUID(run_id)
        except ValueError:
            return name
        return str(uuid.uuid5(uuid.NAMESPACE_OID, name))

    def _basis(self, run_id, kind="time", variant="UTC"):
        basis_id = self.basis_id(run_id, kind, variant)
        unit, time_basis, frame = BASES[(kind, variant)]
        uncertainty = UNCERTAINTY.get((kind, variant), "{}")
        self.db.execute(
            """INSERT OR IGNORE INTO value_basis (basis_id, common_run_id, basis_kind, basis_key, unit, time_basis,
                   coordinate_frame, definition_json, uncertainty_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, '{"description":"test"}', ?)""",
            (basis_id, run_id, kind, variant, unit, time_basis, frame, uncertainty),
        )
        return basis_id

    def sample(self, run_id, record_id, utc_s=None, occurrence=0, *, role=None, lat=None, lon=None, x=None, y=None,
               height=None, height_ref=None, status=None, key=None, elapsed=None, frame=None, clock=None, origin="takeoff",
               quality=None):
        """One time_position row. elapsed is (column, seconds); frame names the position basis; clock names the
        time basis variant of the row (UTC for a UTC time and relative for one without, by default)."""
        columns = {"boot_elapsed_s": None, "log_elapsed_s": None, "flight_elapsed_s": None}
        if elapsed is not None:     # one (column, seconds) pair, or a tuple of them
            for column, seconds in (elapsed if isinstance(elapsed[0], tuple) else (elapsed,)):
                columns[column] = seconds
        timed = utc_s is not None or elapsed is not None
        variant = clock or ("UTC" if utc_s is not None else "relative")
        time_basis = self._basis(run_id, "time", variant) if timed else None
        placed = lat is not None or x is not None or y is not None
        pos_basis = self._basis(run_id, "position", frame or ("WGS84" if lat is not None else "NEU")) if placed else None
        height_basis = self._basis(run_id, "height", origin) if height is not None else None
        self.db.execute(
            """INSERT INTO time_position (common_run_id, source_record_id, occurrence, observation_role,
                   evidence_file_id, source_location, quality_json, session_key, time_basis_id, pos_basis_id,
                   height_basis_id, sample_time_utc_s, boot_elapsed_s, log_elapsed_s, flight_elapsed_s, latitude_deg,
                   longitude_deg, height_m, height_ref, position_x_m, position_y_m, position_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, role, self._file[record_id], LOCATION, json.dumps(quality or {}), key,
             time_basis, pos_basis,
             height_basis, utc_s, columns["boot_elapsed_s"], columns["log_elapsed_s"], columns["flight_elapsed_s"],
             lat, lon, height, height_ref, x, y, status),
        )

    def behavior(self, run_id, record_id, *, occurrence=0, on_ground=None, flight_state=None, motor_state=None,
                 utc_s=None, key=None, role=None, tracking_state=None, flight_mode=None, warning=None, clock="UTC",
                 quality=None):
        """One behavior row. quality is the quality_json object of the row (spec 9.6 contexts), {} by default."""
        self.db.execute(
            """INSERT INTO behavior (common_run_id, source_record_id, occurrence, observation_role, evidence_file_id,
                   source_location, quality_json, session_key, time_basis_id, sample_time_utc_s, on_ground,
                   flight_state, motor_state, tracking_state, flight_mode, warning_events_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, role, self._file[record_id], LOCATION, json.dumps(quality or {}), key,
             self._basis(run_id, "time", clock) if utc_s is not None else None, utc_s, on_ground, flight_state,
             motor_state, tracking_state, flight_mode, warning),
        )

    def control(self, run_id, record_id, utc_s=None, *, occurrence=0, key=None, command=None, event_role=None,
                role=None, link_key=None, params=None, result=None, state=None, action=None, stick=None, clock="UTC",
                quality=None):
        """One control row. stick gives the four control axes; clock names the time basis; quality is the
        quality_json object of the row."""
        axes = stick or (None, None, None, None)
        self.db.execute(
            """INSERT INTO control (common_run_id, source_record_id, occurrence, observation_role, evidence_file_id,
                   source_location, quality_json, session_key, time_basis_id, event_time_utc_s, link_key, event_role,
                   request_command, request_parameters_json, request_result, command_state, flight_action,
                   control_aileron, control_elevator, control_throttle, control_rudder)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, role, self._file[record_id], LOCATION, json.dumps(quality or {}), key,
             self._basis(run_id, "time", clock) if utc_s is not None else None, utc_s, link_key, event_role, command,
             params, result, state, action, *axes),
        )

    def media(self, run_id, record_id, start, end, occurrence=0, *, media_id=None, file_name=None, media_type=None):
        timed = start is not None or end is not None
        self.db.execute(
            """INSERT INTO media (common_run_id, source_record_id, occurrence, evidence_file_id, source_location,
                   quality_json, time_basis_id, media_start_utc_s, media_end_utc_s, media_id, file_name, media_type)
               VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, self._file[record_id], LOCATION, self._basis(run_id) if timed else None,
             start, end, media_id, file_name, media_type),
        )

    def aircraft(self, run_id, record_id, serial=None, model=None, occurrence=0):
        self.db.execute(
            """INSERT INTO aircraft (aircraft_id, common_run_id, source_record_id, occurrence, evidence_file_id,
                   source_location, quality_json, serial_number, model) VALUES (?, ?, ?, ?, ?, ?, '{}', ?, ?)""",
            (f"{record_id}.aircraft.{occurrence}", run_id, record_id, occurrence, self._file[record_id], LOCATION,
             serial, model),
        )

    def device(self, run_id, record_id, model):
        self.db.execute(
            """INSERT INTO device (device_id, common_run_id, source_record_id, occurrence, evidence_file_id,
                   source_location, quality_json, model) VALUES (?, ?, ?, 0, ?, ?, '{}', ?)""",
            (f"{record_id}.device", run_id, record_id, self._file[record_id], LOCATION, model),
        )

    def app(self, run_id, record_id, app_id=None, email=None):
        self.db.execute(
            """INSERT INTO app_info (common_run_id, source_record_id, occurrence, evidence_file_id, source_location,
                   quality_json, app_id, account_email) VALUES (?, ?, 0, ?, ?, '{}', ?, ?)""",
            (run_id, record_id, self._file[record_id], LOCATION, app_id, email),
        )

    def close(self):
        self.db.close()


class EngineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.common = CommonFixture(self.folder)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.common.close)
        self.analysis = self.folder / "analysis.db"

    def analyse(self, **options):
        return run_analysis(self.common.path, self.analysis, **options)

    def rows(self, sql, *args):
        db = sqlite3.connect(self.analysis)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def record_ids(self):
        return dict(self.rows("SELECT source_record_id, record_id FROM norm_record"))

    def members(self):
        """source_record_id -> session_id (None outside a session)."""
        return dict(self.rows("SELECT source_record_id, session_id FROM norm_record"))

    def state(self, run, name, platform, utc_s, in_air, *, input_ref=INPUT_A, file_ref=FILE_1, key=None):
        """A state record: its time, and behavior.on_ground 0 in the air or 1 on the ground."""
        c = self.common
        c.sample(run, c.record(run, name, platform, input_ref=input_ref, file_ref=file_ref), utc_s, role="State", key=key)
        c.behavior(run, name, on_ground=0 if in_air else 1)

    def flight(self, run, platform, names, times, *, input_ref, key=None, file_ref=FILE_1):
        """A flight of four state records: on the ground, in the air, in the air, on the ground."""
        for name, utc_s, in_air in zip(names, times, (False, True, True, False)):
            self.state(run, name, platform, utc_s, in_air, input_ref=input_ref, file_ref=file_ref, key=key)


def grounds(text):
    """A link's matched or mismatched grounds without the record lists kept for the trace (issue #109)."""
    value = json.loads(text)
    value.pop("aircraft_serial_records", None)
    if isinstance(value.get("position"), dict):
        value["position"] = {k: v for k, v in value["position"].items() if k != "records"}
    return value


def wal_mode(common):
    """Put the fixture's COMMON DB in WAL mode with every later commit kept in its -wal."""
    assert common.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    common.db.execute("PRAGMA wal_autocheckpoint=0").fetchall()


class AnalysisRunTest(EngineCase):
    def test_a_commit_only_in_the_wal_is_read_and_hashed_and_both_files_are_left_alone(self):
        # issue #93: the input hash covered the DB file alone
        c = self.common
        wal_mode(c)
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        wal = c.path.with_name(c.path.name + "-wal")
        files = (c.path.read_bytes(), wal.read_bytes())
        self.assertGreater(len(files[1]), 0)
        self.assertEqual(self.analyse().records, 1)
        self.assertEqual((c.path.read_bytes(), wal.read_bytes()), files)       # no checkpoint, no write
        (recorded,) = self.rows("SELECT common_db_sha256 FROM analysis_run")[0]
        self.assertNotEqual(recorded, hashlib.sha256(files[0]).hexdigest())
        c.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()       # the same state, now in the file
        self.assertEqual(recorded, hashlib.sha256(c.path.read_bytes()).hexdigest())

    def test_a_commit_during_the_run_is_not_read(self):
        c = self.common
        wal_mode(c)
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        start = self.folder / "start"                   # the DB file and -wal as the run starts
        start.mkdir()
        for name in (c.path.name, c.path.name + "-wal"):
            (start / name).write_bytes((c.path.parent / name).read_bytes())
        from cerberus_engine.analysis import acquisition
        original = acquisition.acquisition

        def commit_meanwhile(*args):
            c.sample(run, c.record(run, "r2", "ios"), 11.0)
            return original(*args)

        with mock.patch.object(acquisition, "acquisition", commit_meanwhile):
            self.assertEqual(self.analyse().records, 1)
        self.assertEqual(list(self.record_ids()), ["r1"])
        self.assertEqual(c.db.execute("SELECT count(*) FROM source_record").fetchone()[0], 2)
        copy = sqlite3.connect(start / c.path.name)
        copy.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        copy.close()
        (recorded,) = self.rows("SELECT common_db_sha256 FROM analysis_run")[0]
        self.assertEqual(recorded, hashlib.sha256((start / c.path.name).read_bytes()).hexdigest())

    def test_in_rollback_mode_a_load_during_the_run_is_not_blocked_and_the_run_stops(self):
        # issue #106: the read transaction kept for the whole run blocked every load into the same COMMON DB
        c = self.common
        self.assertEqual(c.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        c.db.execute("PRAGMA busy_timeout = 0").fetchall()     # a blocked commit fails at once
        from cerberus_engine.analysis import acquisition
        original = acquisition.acquisition

        def commit_meanwhile(*args):
            c.sample(run, c.record(run, "r2", "ios"), 11.0)
            return original(*args)

        with mock.patch.object(acquisition, "acquisition", commit_meanwhile), self.assertRaises(AnalysisError) as raised:
            self.analyse()
        self.assertEqual(raised.exception.code, "INPUT_READ_FAILED")
        self.assertEqual(c.db.execute("SELECT count(*) FROM source_record").fetchone()[0], 2)   # the load went on
        self.assertEqual(self.rows("SELECT status FROM analysis_run"), [("failed",)])
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record"), [(0,)])
        self.assertEqual(self.analyse().records, 2)                     # again, once the load is done

    def test_run_writes_the_run_row_and_one_record_row_per_source_record(self):
        c = self.common
        aircraft = c.run("run-aircraft", parse_run=1)
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2, started="2026-01-01T00:10:00Z")
        c.sample(aircraft, c.record(aircraft, "a1", "aircraft"), 1000.5)
        c.sample(aircraft, c.record(aircraft, "a2", "aircraft"), None)          # a sample without a UTC time
        c.media(aircraft, c.record(aircraft, "a3", "aircraft"), 2000.0, 2030.0)  # a media record
        c.record(aircraft, "a4", None)                                           # platform not confirmed, no rows
        c.sample(phone, c.record(phone, "p1", "android", input_ref=INPUT_B), 3000.25)

        summary = self.analyse()

        self.assertEqual((summary.status, summary.common_runs, summary.records, summary.time_confirmed), ("done", 2, 5, 3))
        run = self.rows("SELECT status, finished_utc_s IS NOT NULL, scope, acquisition, engine_version, rule_versions, "
                        "length(common_db_sha256), previous_analysis_run_id FROM analysis_run")
        self.assertEqual(len(run), 1)
        status, finished, scope, acquisition, version, rules, sha_length, previous = run[0]
        self.assertEqual((status, finished, version, sha_length, previous), ("done", 1, "0.11.0", 64, None))
        self.assertEqual(json.loads(scope), {"inputs": [INPUT_A.hex(), INPUT_B.hex()],
                                             "common_runs": ["run-aircraft", "run-android"]})
        self.assertEqual(set(json.loads(rules)), {"acquisition", "record_time", "position", "session", "session_link",
                                                  "identity", "track", "event", "action", "flow", "observation",
                                                  "observation_contract", "assessment", "rule:mode.reentry",
                                                  "rule:control.input_while_mode_left", "rule:tracking.target_lost",
                                                  "rule:record_end.without_landing",
                                                  "rule:record_end.flight_phase", "rule:impact"})
        group = json.loads(acquisition)[PLUGIN]
        self.assertEqual((group["condition"], group["sources"], group["records"], group["platform_unconfirmed"]),
                         ("both", {"aircraft": True, "android": True, "ios": False},
                          {"aircraft": 3, "android": 1, "ios": 0}, 1))
        records = self.rows("SELECT source_record_id, source_type, source_order, utc_s, end_utc_s, time_status, basis_id "
                            "FROM norm_record ORDER BY record_id")
        self.assertEqual(records, [
            ("a1", "aircraft", 0, 1000.5, None, "confirmed", None),
            ("a2", "aircraft", 1, None, None, "unconfirmed", None),
            ("a3", "aircraft", 2, 2000.0, 2030.0, "confirmed", None),
            ("a4", None, 3, None, None, "unconfirmed", None),
            ("p1", "android", 0, 3000.25, None, "confirmed", None),
        ])
        for table in ("time_basis", "flight_session", "session_link", "identity"):  # no on_ground, keys or identifiers
            self.assertEqual(self.rows(f"SELECT count(*) FROM {table}"), [(0,)], table)
        self.assertEqual((summary.sessions, summary.links, summary.identities, summary.track_points), ({}, {}, {}, 0))

    def test_only_runs_with_rows_are_read_and_of_two_loads_the_later_one(self):
        c = self.common
        old = c.run("run-old", parse_run=1, started="2026-01-01T00:00:00Z")
        new = c.run("run-new", parse_run=1, started="2026-01-02T00:00:00Z")
        c.run("run-failed", parse_run=2, status="FAILED")
        c.sample(old, c.record(old, "old-1", "ios"), 10.0)
        c.sample(new, c.record(new, "new-1", "ios"), 20.0)

        summary = self.analyse()

        self.assertEqual(self.rows("SELECT source_record_id, utc_s FROM norm_record"), [("new-1", 20.0)])
        self.assertEqual(summary.acquisition[PLUGIN]["condition"], "device_only")
        named = self.analyse(common_run_ids=["run-old"], previous_run_id=summary.analysis_run_id)
        self.assertEqual(self.rows("SELECT source_record_id FROM norm_record WHERE analysis_run_id = ?",
                                   named.analysis_run_id), [("old-1",)])
        self.assertEqual(self.rows("SELECT previous_analysis_run_id FROM analysis_run WHERE analysis_run_id = ?",
                                   named.analysis_run_id), [(summary.analysis_run_id,)])
        with self.assertRaises(AnalysisError) as raised:
            self.analyse(common_run_ids=["run-failed"])
        self.assertEqual(raised.exception.code, "INPUT_NOT_FOUND")

    def test_a_record_with_several_times_gets_none(self):
        c = self.common
        run = c.run("run-ios", parse_run=1)
        record = c.record(run, "list", "ios")
        c.media(run, record, None, 100.0, occurrence=0)
        c.media(run, record, None, 200.0, occurrence=1)
        same = c.record(run, "same", "ios")
        c.media(run, same, 50.0, 60.0, occurrence=0)
        c.media(run, same, 50.0, 60.0, occurrence=1)

        summary = self.analyse()

        self.assertEqual(summary.time_ambiguous, 1)
        self.assertEqual(self.rows("SELECT source_record_id, utc_s, end_utc_s, time_status FROM norm_record ORDER BY 1"),
                         [("list", None, None, "unconfirmed"), ("same", 50.0, 60.0, "confirmed")])

    def test_behavior_and_control_rows_give_a_record_its_time(self):
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android", kind="log_entry")  # noqa: E731
        c.sample(run, new("g1"), 100.0, key="K", lat=37.0, lon=127.0)          # the session: 100 to 110
        c.sample(run, new("g2"), 110.0, key="K", lat=37.0, lon=127.0)
        c.behavior(run, new("state"), utc_s=104.0, flight_state="飞行中")      # a time on a behavior row only
        c.control(run, new("command"), 105.5, command="takeoff")               # a time on a control row only
        same = new("same")
        c.sample(run, same, 106.0)
        c.control(run, same, 106.0)                                             # the same time twice is one time
        two = new("two")
        c.sample(run, two, 107.0)
        c.behavior(run, two, utc_s=108.0)                                       # two times: none
        late = new("late")
        c.control(run, late, 200.0)
        c.media(run, late, 150.0, 190.0)                                        # its own time goes before media
        c.control(run, new("untimed"), command="land")                         # a control row without a time

        summary = self.analyse()

        session = self.rows("SELECT session_id FROM flight_session")[0][0]
        self.assertEqual(self.rows("SELECT source_record_id, utc_s, end_utc_s, time_status, session_id FROM norm_record "
                                   "WHERE source_record_id NOT LIKE 'g_' ORDER BY record_id"), [
            ("state", 104.0, None, "confirmed", session),
            ("command", 105.5, None, "confirmed", session),
            ("same", 106.0, None, "confirmed", session),
            ("two", None, None, "unconfirmed", None),
            ("late", 200.0, None, "confirmed", None),
            ("untimed", None, None, "unconfirmed", None),
        ])
        self.assertEqual((summary.time_confirmed, summary.time_ambiguous), (6, 1))
        self.assertEqual(json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])["record_time"], "0.4.0")

    def test_a_behavior_or_control_key_puts_a_record_in_its_session(self):
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name: c.record(run, name, "aircraft")  # noqa: E731
        c.behavior(run, new("b1"), utc_s=10.0, key="K")
        c.control(run, new("c1"), 20.0, key="K")
        self.analyse()
        self.assertEqual(self.rows("SELECT start_utc_s, end_utc_s, group_key FROM flight_session"), [(10.0, 20.0, "K")])
        self.assertEqual(self.rows("SELECT count(DISTINCT session_id), count(session_id) FROM norm_record"), [(1, 2)])

    def test_failed_run_keeps_its_row_and_no_records(self):
        c = self.common
        run = c.run("run-aircraft", parse_run=1)
        c.record(run, "a1", "aircraft")
        self.analyse()
        db = sqlite3.connect(self.analysis)     # a later run trips over a broken record table
        db.execute("ALTER TABLE norm_record RENAME TO norm_record_gone")
        db.commit()
        db.close()
        with self.assertRaises(sqlite3.Error):
            self.analyse()
        self.assertEqual(self.rows("SELECT status, finished_utc_s IS NOT NULL, acquisition FROM analysis_run "
                                   "ORDER BY analysis_run_id"), [("done", 1, self.rows(
                                       "SELECT acquisition FROM analysis_run WHERE analysis_run_id = 1")[0][0]),
                                                                 ("failed", 1, None)])

    def test_unsupported_databases_are_refused(self):
        with self.assertRaises(AnalysisError) as raised:
            run_analysis(self.folder / "missing.db", self.analysis)
        self.assertEqual(raised.exception.code, "INPUT_NOT_FOUND")
        other = self.folder / "other.db"
        sqlite3.connect(other).close()
        with self.assertRaises(AnalysisError) as raised:
            run_analysis(other, self.analysis)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_VERSION")
        newer = self.folder / "newer.db"
        db = sqlite3.connect(newer)
        db.execute("PRAGMA user_version = 99")
        db.close()
        self.common.run("run-aircraft", parse_run=1)
        with self.assertRaises(AnalysisError) as raised:
            run_analysis(self.common.path, newer)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_VERSION")

    def test_an_analysis_db_of_schema_2_is_upgraded_and_keeps_its_rows(self):
        db = sqlite3.connect(self.analysis, isolation_level=None)
        for script in sorted((REPO / "database/analysis/migrations").glob("000[12]_*.sql")):
            db.executescript(script.read_text(encoding="utf-8"))
        db.execute("INSERT INTO analysis_run (started_utc_s, status, scope, engine_version, rule_versions, "
                   "common_db_sha256) VALUES (1.0, 'done', '{}', '0.3.0', '{}', ?)", ("b" * 64,))
        db.execute("INSERT INTO norm_record (analysis_run_id, source_record_id, utc_s, time_status) "
                   "VALUES (1, 'old', 5.0, 'confirmed')")
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        db.close()
        run = self.common.run("run-aircraft")
        self.common.sample(run, self.common.record(run, "b1", "aircraft"), elapsed=("boot_elapsed_s", 3.0))

        second = self.analyse(previous_run_id=1)

        self.assertEqual(self.rows("PRAGMA user_version"), [(9,)])
        self.assertEqual(self.rows("SELECT analysis_run_id, source_record_id, utc_s, rel_s, rel_clock FROM norm_record "
                                   "ORDER BY record_id"),
                         [(1, "old", 5.0, None, None),
                          (second.analysis_run_id, "b1", None, 3.0,
                           f"{INPUT_A.hex()}|file|{FILE_1.hex()}|relative|boot_elapsed_s#0")])

    def test_the_first_error_is_raised_when_sqlite_rolled_back_by_itself(self):
        # issue #86: after SQLite rolled back on a full disk, a second ROLLBACK hid the first error
        run = self.common.run("run-aircraft")
        self.common.sample(run, self.common.record(run, "a1", "aircraft"), 10.0)

        def full(db, *rest):
            db.execute("ROLLBACK")              # what SQLite does by itself on SQLITE_FULL
            raise sqlite3.OperationalError("database or disk is full")

        with mock.patch("cerberus_engine.analysis.runner.add_events_and_actions", side_effect=full):
            with self.assertRaisesRegex(sqlite3.OperationalError, "database or disk is full"):
                self.analyse()
        self.assertEqual(self.rows("SELECT status FROM analysis_run"), [("failed",)])
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record"), [(0,)])

        def no_status(db, run_id, status):
            raise sqlite3.OperationalError("database or disk is full (status)")

        with mock.patch("cerberus_engine.analysis.runner.add_events_and_actions", side_effect=full), \
                mock.patch("cerberus_engine.analysis.runner.finish_run", side_effect=no_status):
            with self.assertRaisesRegex(sqlite3.OperationalError, r"^database or disk is full$") as raised:
                self.analyse()
        self.assertIn("could not be marked failed", raised.exception.__notes__[0])

    def test_a_later_run_does_not_touch_the_rows_of_an_earlier_one(self):
        c = self.common
        run = c.run("run-aircraft")
        c.sample(run, c.record(run, "a1", "aircraft"), 10.0, lat=37.0, lon=127.0, key="K")
        first = self.analyse()
        snapshot = ("SELECT 'record', record_id, session_id, segment_no, utc_s, lat FROM norm_record WHERE analysis_run_id = ?1 "
                    "UNION ALL SELECT 'session', session_id, takeoff_record_id, NULL, start_utc_s, lon_scale "
                    "FROM flight_session WHERE analysis_run_id = ?1")
        before = self.rows(snapshot, first.analysis_run_id)
        second = self.analyse(previous_run_id=first.analysis_run_id)
        self.assertEqual(len(before), 2)
        self.assertEqual(self.rows(snapshot, first.analysis_run_id), before)
        self.assertEqual(self.rows("SELECT analysis_run_id, count(*) FROM flight_session GROUP BY 1"),
                         [(first.analysis_run_id, 1), (second.analysis_run_id, 1)])


class PositionTest(EngineCase):
    def test_rows_with_a_time_alone_do_not_outweigh_the_navigation_fix(self):
        # issue #83: a clock role written in more records than the navigation role took the fix away
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name: c.record(run, name, "aircraft")  # noqa: E731
        c.sample(run, new("nav"), 100.0, role="navigation", lat=37.0, lon=127.0)
        c.sample(run, "nav", 100.0, 1, role="clock")
        for n in range(5):
            c.sample(run, new(f"clock{n}"), 101.0 + n, role="clock")
        for n in range(2):                  # a second position role in more records still decides, as before
            c.sample(run, new(f"b{n}"), 110.0 + n, role="B", lat=36.0, lon=127.0)
        c.sample(run, new("m"), 120.0, role="navigation", lat=37.5, lon=127.0)
        c.sample(run, "m", 120.0, 1, role="B", lat=38.0, lon=127.0)
        self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, lat, pos_status FROM norm_record "
                                   "WHERE source_record_id IN ('nav', 'm') ORDER BY 1"),
                         [("m", 38.0, "valid"), ("nav", 37.0, "valid")])

    def test_one_gnss_fix_beside_local_coordinates_of_unknown_axes_is_kept(self):
        # issue #84: a GNSS fix and SOURCE_LOCAL x/y in rows of one role made the whole record ambiguous
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android")  # noqa: E731
        both = {"gnss+local": ("GNSS_NATIVE", 37.0, "SOURCE_LOCAL"), "two-gnss": ("GNSS_NATIVE", 37.0, None),
                "gnss+neu": ("GNSS_NATIVE", 37.0, "NEU")}
        for name, (frame, lat, second) in both.items():
            c.sample(run, new(name), 100.0, role="Gps", lat=lat, lon=127.0, frame=frame)
            if second is None:
                c.sample(run, name, 100.0, 1, role="Gps", lat=37.1, lon=127.0, frame=frame)
            else:
                c.sample(run, name, 100.0, 1, role="Gps", x=3.0, y=4.0, frame=second)
        summary = self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, pos_kind, lat, x_m, pos_status FROM norm_record ORDER BY 1"),
                         [("gnss+local", "gnss", 37.0, None, "valid"), ("gnss+neu", None, None, None, None),
                          ("two-gnss", None, None, None, None)])
        self.assertEqual(summary.position_ambiguous, 2)

    def test_the_height_of_a_record_is_chosen_apart_from_its_horizontal_position(self):
        # issue #156: a GNSS row and a row of local coordinates with a height, of one role, in one record. The
        # fix was taken and the height of the other row was dropped with its coordinates
        c = self.common
        run = c.run("run-ios")
        new = lambda name: c.record(run, name, "ios")  # noqa: E731

        def fix(name, utc_s, role="Rt", **more):
            c.sample(run, new(name), utc_s, role=role, lat=37.0, lon=127.0, frame="GNSS_NATIVE", **more)

        def local(name, occurrence, height, role="Rt", ref="takeoff_relative", **more):
            c.sample(run, name, None, occurrence, role=role, x=3.0, y=4.0, frame="SOURCE_LOCAL", height=height,
                     height_ref=ref, **more)

        fix("split", 100.0)
        local("split", 1, 7.0)
        c.sample(run, "split", 100.0, 2, role="Rt")             # a row with the time alone
        fix("own", 101.0, height=1.0, height_ref="takeoff_relative")
        local("own", 1, 9.0)                                    # the fix states its own height
        fix("bases", 102.0)
        local("bases", 1, 7.0)
        local("bases", 2, 7.0, origin="second")                 # one value on two height bases
        fix("values", 103.0)
        local("values", 1, 7.0)
        c.sample(run, "values", None, 2, role="Rt", height=8.0, height_ref="takeoff_relative")   # two values
        fix("unknown", 104.0)
        local("unknown", 1, 5.0, ref="weird")                   # taken as it is: the reference stays unknown
        fix("alone", 105.0)
        c.sample(run, "alone", None, 1, role="Rt", height=6.0, height_ref="msl")    # a height alone is no second fix
        fix("role", 106.0, role="P")
        local("role", 1, 7.0, role="Q")                         # P and Q are in as many records: the height is Q's
        fix("neu", 107.0)
        c.sample(run, "neu", None, 1, role="Rt", x=3.0, y=4.0, frame="NEU", height=7.0, height_ref="takeoff_relative")

        summary = self.analyse()

        takeoff = "run-ios.height.takeoff"
        self.assertEqual(self.rows("SELECT source_record_id, pos_kind, lat, x_m, alt_m, height_ref, height_basis_ref, "
                                   "alt_record_id FROM norm_record ORDER BY record_id"), [
            ("split", "gnss", 37.0, None, 7.0, "relative", takeoff, None),
            ("own", "gnss", 37.0, None, 1.0, "relative", takeoff, None),
            ("bases", "gnss", 37.0, None, None, None, None, None),
            ("values", "gnss", 37.0, None, None, None, None, None),
            ("unknown", "gnss", 37.0, None, 5.0, "unknown", takeoff, None),
            ("alone", "gnss", 37.0, None, 6.0, "msl", takeoff, None),
            ("role", "gnss", 37.0, None, None, None, None, None),
            ("neu", None, None, None, None, None, None, None)])      # two usable positions still disagree
        self.assertEqual(summary.position_ambiguous, 1)
        self.assertEqual(summary.height_rows, {"other_row": 3, "several_heights": 2, "other_role": 1})

        from cerberus_engine.analysis.trace import Tracer
        ids = self.record_ids()
        with Tracer(self.analysis, c.path, []) as tracer:       # the trace names the row of each of the two
            gives = lambda name: [(row["occurrence"], row.get("gives"))  # noqa: E731
                                  for row in tracer.trace(ids[name])["common"]["rows"]]
            self.assertEqual(gives("split"), [(0, ["position"]), (1, ["height"]), (2, None)])
            self.assertEqual(gives("own"), [(0, ["position", "height"]), (1, None)])
            self.assertEqual(gives("bases"), [(0, ["position"]), (1, None), (2, None)])

    def test_position_kind_status_and_height_reference(self):
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android")  # noqa: E731
        c.sample(run, new("gnss"), 100.0, lat=37.5, lon=127.25, height=10.0, height_ref="takeoff_relative")
        c.sample(run, new("zero"), 101.0, lat=0.0, lon=0.0)
        c.sample(run, new("status-text"), 102.0, lat=37.5, lon=127.25, status="no fix")    # a maker's text is not read
        c.sample(run, new("local"), 104.0, x=3.0, y=4.0)
        c.sample(run, new("local-axis"), 105.0, x=1.0, frame="WGS84")
        c.sample(run, new("height-only"), 106.0, height=5.0, height_ref="weird")
        c.sample(run, new("height-no-ref"), 107.0, height=6.0)
        c.sample(run, new("msl"), 108.0, lat=37.5, lon=127.25, height=120.0, height_ref="msl")
        same = new("same-place")                                                 # two rows differing only in status
        c.sample(run, same, 108.5, 0, lat=37.5, lon=127.25, status="fix")
        c.sample(run, same, 108.5, 1, lat=37.5, lon=127.25, status="no fix")
        two = new("two")
        c.sample(run, two, 109.0, 0, lat=37.5, lon=127.25)
        c.sample(run, two, 109.0, 1, lat=38.5, lon=127.25)
        c.sample(run, new("none"), 110.0)

        summary = self.analyse()

        rows = self.rows("SELECT source_record_id, pos_kind, lat, lon, x_m, y_m, alt_m, height_ref, pos_status, "
                         "pos_basis_ref, height_basis_ref FROM norm_record ORDER BY record_id")
        wgs, neu, height = "run-android.position.WGS84", "run-android.position.NEU", "run-android.height.takeoff"
        self.assertEqual(rows, [
            ("gnss", "gnss", 37.5, 127.25, None, None, 10.0, "relative", "valid", wgs, height),
            ("zero", "gnss", 0.0, 0.0, None, None, None, None, "zero_coord", wgs, None),
            ("status-text", "gnss", 37.5, 127.25, None, None, None, None, "valid", wgs, None),
            ("local", "vio", None, None, 3.0, 4.0, None, None, "valid", neu, None),
            ("local-axis", "vio", None, None, 1.0, None, None, None, "axis_unknown", wgs, None),
            ("height-only", None, None, None, None, None, 5.0, "unknown", None, None, height),
            ("height-no-ref", None, None, None, None, None, 6.0, "unknown", None, None, height),
            ("msl", "gnss", 37.5, 127.25, None, None, 120.0, "msl", "valid", wgs, height),
            ("same-place", "gnss", 37.5, 127.25, None, None, None, None, "valid", wgs, None),
            ("two", None, None, None, None, None, None, None, None, None, None),
            ("none", None, None, None, None, None, None, None, None, None, None),
        ])
        self.assertEqual(summary.positions, {"valid": 5, "zero_coord": 1, "axis_unknown": 1})
        self.assertEqual(summary.position_ambiguous, 1)

    def test_native_frames_of_common_v5(self):
        c = self.common
        run = c.run("run-aircraft")
        c.sample(run, c.record(run, "native", "aircraft"), 1.0, lat=37.5, lon=127.25, frame="GNSS_NATIVE")
        c.sample(run, c.record(run, "source-axes", "aircraft"), 2.0, x=1.0, y=2.0, frame="SOURCE_LOCAL")
        self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, pos_kind, pos_status, pos_basis_ref FROM norm_record ORDER BY 1"), [
            ("native", "gnss", "valid", "run-aircraft.position.GNSS_NATIVE"),
            ("source-axes", "vio", "axis_unknown", "run-aircraft.position.SOURCE_LOCAL"),
        ])

    def test_a_frame_with_a_home_point_or_a_second_fix_keeps_its_navigation_fix(self):
        # FIMI X8 SE: a BOX frame holds the navigation fix (state_sample) and, in rows of their own, the home point
        # or a second fix of the control frame. Those two roles of a common meaning (spec 11.7) give no position;
        # other roles are told apart by how many records hold them, not by name.
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name: c.record(run, name, "aircraft")  # noqa: E731
        fix = lambda name, utc_s, lat, occurrence=0, **more: c.sample(  # noqa: E731
            run, name, utc_s, occurrence, role="state_sample", lat=lat, lon=None if lat is None else 127.0, **more)
        for n in range(4):
            fix(new(f"f{n}"), 100.0 + n, 37.0 + n * 0.001, height=10.0 + n, height_ref="takeoff_relative")
        c.sample(run, "f1", 101.0, 1, role="home_point", lat=36.9, lon=126.9)
        c.sample(run, "f2", 102.0, 1, role="secondary_control_frame_position", lat=37.5, lon=127.5)
        c.sample(run, "f3", 103.0, 1, role="home_point", lat=36.9, lon=126.9, height=0.0, height_ref="takeoff_relative")
        c.sample(run, new("home"), 104.0, role="home_point", lat=36.9, lon=126.9)     # a home point alone
        no_fix = new("no-fix")                              # the frame has a height but no fix: no fix of another role
        fix(no_fix, 104.5, None, height=12.0, height_ref="takeoff_relative")
        c.sample(run, no_fix, 104.5, 1, role="home_point", lat=36.9, lon=126.9)
        time_only = new("time-only")                        # the frame holds a time only: no position at all
        c.sample(run, time_only, 104.7, role="state_sample")
        c.sample(run, time_only, 104.7, 1, role="home_point", lat=36.9, lon=126.9)
        no_fix_2 = new("no-fix-2")                          # the same with a fix of another role of no common meaning
        fix(no_fix_2, 104.8, None, height=13.0, height_ref="takeoff_relative")
        c.sample(run, no_fix_2, 104.8, 1, role="Z", lat=36.8, lon=126.8)
        time_only_2 = new("time-only-2")
        c.sample(run, time_only_2, 104.9, role="state_sample")
        c.sample(run, time_only_2, 104.9, 1, role="Z", lat=36.8, lon=126.8)
        clash = new("clash")                                # two navigation fixes that differ
        fix(clash, 105.0, 37.1)
        fix(clash, 105.0, 37.2, 1)
        tie = new("tie")                                    # two roles written in as many records: none is chosen
        c.sample(run, tie, 106.0, 0, role="A", lat=37.3, lon=127.0)
        c.sample(run, tie, 106.0, 1, role="B", lat=37.4, lon=127.0)
        for n in range(2):
            c.sample(run, new(f"v{n}"), 107.0 + n, role="vio", x=float(n), y=0.0)
        local = new("local")                                # the role decides, not the kind of position
        c.sample(run, local, 109.0, 0, role="vio", x=5.0, y=5.0)
        c.sample(run, local, 109.0, 1, role="C", lat=37.6, lon=127.0)
        for n in range(2):                                  # rows without a role count as a role of their own
            c.sample(run, new(f"n{n}"), 110.0 + n, lat=38.0, lon=128.0)
        plain = new("plain")
        c.sample(run, plain, 112.0, 0, role="D", lat=38.5, lon=128.5)
        c.sample(run, plain, 112.0, 1, lat=38.0, lon=128.0)

        summary = self.analyse()

        self.assertEqual(self.rows("SELECT source_record_id, pos_kind, lat, lon, x_m, alt_m, pos_status FROM norm_record "
                                   "ORDER BY record_id"), [
            ("f0", "gnss", 37.0, 127.0, None, 10.0, "valid"),
            ("f1", "gnss", 37.001, 127.0, None, 11.0, "valid"),
            ("f2", "gnss", 37.002, 127.0, None, 12.0, "valid"),
            ("f3", "gnss", 37.003, 127.0, None, 13.0, "valid"),
            ("home", None, None, None, None, None, None),
            ("no-fix", None, None, None, None, 12.0, None),
            ("time-only", None, None, None, None, None, None),
            ("no-fix-2", None, None, None, None, 13.0, None),
            ("time-only-2", None, None, None, None, None, None),
            ("clash", None, None, None, None, None, None),
            ("tie", None, None, None, None, None, None),
            ("v0", "vio", None, None, 0.0, None, "valid"),
            ("v1", "vio", None, None, 1.0, None, "valid"),
            ("local", "vio", None, None, 5.0, None, "valid"),
            ("n0", "gnss", 38.0, 128.0, None, None, "valid"),
            ("n1", "gnss", 38.0, 128.0, None, None, "valid"),
            ("plain", "gnss", 38.0, 128.0, None, None, "valid"),
        ])
        self.assertEqual(summary.position_ambiguous, 2)

    def test_the_track_keeps_to_the_navigation_fixes_of_frames_with_a_home_point(self):
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name: c.record(run, name, "aircraft")  # noqa: E731
        for n in range(6):                                  # f1 and f3 hold the home point too, f3 in its first row
            first = 1 if n == 3 else 0
            c.sample(run, new(f"f{n}"), 100.0 + n, first, role="state_sample", key="K", lat=37.0 + n * 0.0001,
                     lon=127.0)
            if n in (1, 3):
                c.sample(run, f"f{n}", 100.0 + n, 1 - first, role="home_point", key="K", lat=36.0, lon=126.0)
        c.sample(run, new("home"), 102.5, role="home_point", key="K", lat=36.0, lon=126.0)  # alone: no break
        c.sample(run, new("other"), 101.5, role="state_sample", key="K")    # a frame of another kind, a time only
        lost = new("lost")                                  # a frame with a height and no fix: the line breaks there
        c.sample(run, lost, 104.5, role="state_sample", key="K", height=12.0, height_ref="takeoff_relative")
        c.sample(run, lost, 104.5, 1, role="home_point", key="K", lat=36.0, lon=126.0)

        self.analyse()

        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s"), [
            ("f0", 0, None), ("f1", 0, None), ("f2", 0, None), ("f3", 0, None), ("f4", 0, None),
            ("f5", 1, "missing"),
        ])
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual((bounds["observation_role"], [round(lat, 6) for lat in bounds["lat"]], bounds["other_streams"]),
                         ("state_sample", [37.0, 37.0005], []))      # the home point is no stream of the aircraft

    def test_home_and_second_positions_are_not_the_position_of_the_aircraft(self):
        # #65: the home point and the second fix give no position, however often they are written (spec 11.7)
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name, file_ref=FILE_1: c.record(run, name, "aircraft", file_ref=file_ref)  # noqa: E731
        for n, role in enumerate(("home_point", "secondary_control_frame_position", "home_point")):
            c.sample(run, new(f"aux{n}"), 100.0 + n, role=role, key="A", lat=36.0 + n * 0.001, lon=126.0)
        for n in range(2):          # the navigation fix and the home point in two frames: as many records each
            c.sample(run, new(f"pair{n}", FILE_2), 200.0 + n, role="state_sample", key="B", lat=37.0 + n * 0.001,
                     lon=127.0)
            c.sample(run, f"pair{n}", 200.0 + n, 1, role="home_point", key="B", lat=36.5, lon=126.5)
        c.sample(run, new("mixed", FILE_3), 300.0, role="state_sample", lat=37.5, lon=127.5)
        c.sample(run, "mixed", 300.0, 1, role="secondary_control_frame_position", lat=37.6, lon=127.6)
        for n in range(3):          # the second fix alone, in more records than the navigation fix
            c.sample(run, new(f"second{n}", FILE_3), 301.0 + n, role="secondary_control_frame_position", lat=37.6,
                     lon=127.6)

        summary = self.analyse()

        rows = {r[0]: r[1:] for r in self.rows("SELECT source_record_id, pos_kind, lat, lon FROM norm_record")}
        none = (None, None, None)
        self.assertEqual({name: rows[name] for name in ("aux0", "aux1", "aux2", "second0", "second1", "second2")},
                         dict.fromkeys(("aux0", "aux1", "aux2", "second0", "second1", "second2"), none))
        self.assertEqual((rows["pair0"], rows["pair1"], rows["mixed"]),
                         (("gnss", 37.0, 127.0), ("gnss", 37.001, 127.0), ("gnss", 37.5, 127.5)))
        self.assertEqual(summary.position_ambiguous, 0)
        self.assertEqual(self.rows("SELECT group_key, track_pos_kind FROM flight_session ORDER BY group_key"),
                         [("A", None), ("B", "gnss")])                # a session of home and second fixes: no track
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE segment_no IS NOT NULL"), [(2,)])

    def test_a_common_db_of_schema_4_is_refused(self):
        old = CommonFixture(self.folder, schema_version=4)
        self.addCleanup(old.close)
        run = old.run("run-ios")
        old.sample(run, old.record(run, "i1", "ios"), 5.0, lat=37.5, lon=127.25, key="K")
        with self.assertRaises(AnalysisError) as raised:
            run_analysis(old.path, self.analysis)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_VERSION")
        self.assertFalse(self.analysis.exists())                # refused before the analysis DB is opened


class SessionTest(EngineCase):
    def test_no_landing_is_drawn_across_a_reset_of_the_boot_clock(self):
        # issue #96: the aircraft rebooted in the air and its log goes on on the ground
        c = self.common
        run = c.run("run-aircraft")
        for name, utc_s, in_air, boot, clock in (("a0", 100.0, False, 50.0, "BOOTA"), ("a1", 110.0, True, 60.0, "BOOTA"),
                                                 ("a2", 120.0, True, 70.0, "BOOTA"), ("a3", 130.0, False, 5.0, "BOOTA"),
                                                 ("b0", 200.0, False, 50.0, "BOOTA"), ("b1", 210.0, True, 60.0, "BOOTA"),
                                                 ("b2", 220.0, False, 5.0, "BOOTB")):
            file_ref = FILE_1 if name[0] == "a" else FILE_2
            self.state(run, name, "aircraft", utc_s, in_air, file_ref=file_ref)
            c.sample(run, name, None, occurrence=1, elapsed=("boot_elapsed_s", boot), clock=clock)

        self.analyse()

        ids = self.record_ids()
        names = {record_id: name for name, record_id in ids.items()}
        boundaries = [[(b["kind"], names[b["record_id"]], names.get(b.get("reset_record_id"))) for b in json.loads(text)]
                      for (text,) in self.rows("SELECT boundary FROM flight_session ORDER BY start_utc_s")]
        self.assertEqual(boundaries, [
            [("takeoff", "a1", None), ("last_observed", "a2", "a3")],     # the seconds of one clock went back
            [("takeoff", "b1", None), ("landing", "b2", None)],           # another clock: no reset is read
        ])
        from cerberus_engine.analysis.trace import Tracer
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertIn(("last_observed_reset", ids["a3"]), tracer.records_of("flight_session", 1))
        # issue #101: the state event after the reset has no state before it; on another clock it has
        prev = dict(self.rows("SELECT record_id, prev_record_id FROM event WHERE state_item = 'on_ground'"))
        self.assertEqual((prev[ids["a3"]], prev[ids["b2"]]), (None, ids["b1"]))

    def test_a_reset_of_another_clock_between_two_states_does_not_part_them(self):
        # issue #115: the clock of the state records goes on while another counter of the file restarts between
        # them. COMMON does not say that the states belong to the boot of that counter, so nothing is parted.
        c = self.common
        run = c.run("run-ios")
        def state(name, utc_s, in_air, seconds):
            self.state(run, name, "ios", utc_s, in_air)
            c.sample(run, name, None, occurrence=1, elapsed=("log_elapsed_s", seconds), clock="BOOTA")
        def packet(name, utc_s, seconds):
            c.sample(run, c.record(run, name, "ios"), utc_s)
            c.sample(run, name, None, occurrence=1, elapsed=("boot_elapsed_s", seconds), clock="BOOTB")
        state("a0", 100.0, False, 10.0)
        state("a1", 110.0, True, 20.0)
        packet("k0", 115.0, 555.9)
        packet("k1", 120.0, 15.7)                                             # the other counter restarts
        state("a2", 130.0, False, 40.0)

        self.analyse()

        ids = self.record_ids()
        names = {record_id: name for name, record_id in ids.items()}
        (text,) = self.rows("SELECT boundary FROM flight_session")[0]
        self.assertEqual([(b["kind"], names[b["record_id"]]) for b in json.loads(text)],
                         [("takeoff", "a1"), ("landing", "a2")])
        prev = dict(self.rows("SELECT record_id, prev_record_id FROM event WHERE state_item = 'on_ground'"))
        self.assertEqual(prev[ids["a2"]], ids["a1"])

    def test_a_time_is_placed_in_the_one_session_that_holds_it_and_in_none_when_several_do(self):
        # issue #97: a later, shorter session that had ended hid the longer session around it. The flight's span has
        # a gap: G1 joins it through G0, whose records have no time and lie in the flight's file between its states
        c = self.common
        run = c.run("run-android")
        key_row = lambda name, utc_s, key, file_ref=FILE_1: c.sample(  # noqa: E731
            run, c.record(run, name, "android", file_ref=file_ref), utc_s, key=key)
        self.state(run, "s0", "android", 0.0, False)
        self.state(run, "s1", "android", 0.5, True)
        key_row("g0a", None, "G0")
        self.state(run, "s2", "android", 0.7, True)
        self.state(run, "s3", "android", 1.0, False)
        key_row("k1", 9.0, "G1")
        key_row("g0b", None, "G0")
        key_row("k2", 10.0, "G1")
        key_row("m1", 5.0, "G2", FILE_3)                                # a session inside the flight's span
        key_row("m2", 6.0, "G2", FILE_3)
        for name, utc_s in (("x55", 5.5), ("x6", 6.0), ("x7", 7.0), ("x10", 10.0), ("x11", 11.0)):
            c.sample(run, c.record(run, name, "android", file_ref=FILE_4), utc_s)

        summary = self.analyse()

        sessions = dict(self.rows("SELECT session_id, start_utc_s FROM flight_session"))
        members = {name: sessions.get(session) for name, session in self.members().items() if name[0] == "x"}
        self.assertEqual(members, {"x55": None, "x6": None, "x7": 0.5, "x10": 0.5, "x11": None})   # 0.5: the flight
        self.assertEqual(summary.session_ambiguous, 2)                  # 5.5 and 6.0 lie in both sessions

    def test_a_key_group_that_overlaps_a_key_group_of_a_flight_is_part_of_the_flight(self):
        # issue #101: it overlapped no state record of the flight and became a session inside it
        c = self.common
        run = c.run("run-android")
        self.flight(run, "android", ("s0", "s1", "s2", "s3"), (0.0, 0.5, 0.7, 1.0), input_ref=INPUT_A)
        for name, utc_s, key, file_ref in (("k1", 0.8, "G1", FILE_2), ("k2", 10.0, "G1", FILE_2),     # joins the flight
                                           ("m1", 5.0, "G2", FILE_3), ("m2", 6.0, "G2", FILE_3)):     # overlaps G1
            c.sample(run, c.record(run, name, "android", file_ref=file_ref), utc_s, key=key)
        c.sample(run, c.record(run, "x55", "android", file_ref=FILE_4), 5.5)

        summary = self.analyse()

        self.assertEqual(self.rows("SELECT start_utc_s, end_utc_s FROM flight_session"), [(0.5, 10.0)])
        members = self.members()
        self.assertEqual({members[name] for name in ("k1", "k2", "m1", "m2", "x55")}, {1})
        self.assertEqual(summary.session_ambiguous, 0)

    def test_flights_from_on_ground_records_and_a_session_key(self):
        c = self.common
        run = c.run("run-android")
        log = lambda name, utc_s=None, **more: c.sample(run, c.record(run, name, "android"), utc_s, **more)  # noqa: E731
        self.state(run, "s0", "android", 100.0, False)
        self.state(run, "s1", "android", 101.0, False)
        self.state(run, "s2", "android", 102.0, True)
        self.state(run, "s3", "android", 103.0, True)
        self.state(run, "s4", "android", 104.0, False)
        log("e1", 104.5)
        log("e2", 108.0)
        c.record(run, "e3", "android")                                  # no rows, no time
        self.state(run, "s5", "android", 110.0, False)
        self.state(run, "s6", "android", 120.0, True)
        self.state(run, "s7", "android", 121.0, True)                   # the log ends in the air
        frame = lambda name, utc_s=None: c.sample(run, c.record(run, name, "android", file_ref=FILE_2), utc_s, key="F1")  # noqa: E731
        frame("h0")                                                     # keyed, no time
        frame("f0", 99.5)
        frame("f1", 103.5)
        frame("f2", 105.0)
        c.behavior(run, "e1", flight_state="飞行中", motor_state="7")   # a maker's text and code are not read

        summary = self.analyse()

        ids = self.record_ids()
        sessions = self.rows("SELECT session_id, source_type, acquisition, group_key, model, start_utc_s, end_utc_s, "
                             "duration_s, start_raw, end_raw, time_status, boundary FROM flight_session ORDER BY start_utc_s")
        self.assertEqual([row[1:11] for row in sessions], [   # the first runs from its key group, not from its takeoff
            ("android", "device_only", "F1", None, 99.5, 105.0, 5.5, None, None, "confirmed"),
            ("android", "device_only", None, None, 120.0, 121.0, 1.0, None, None, "confirmed"),
        ])
        first, second = sessions[0][0], sessions[1][0]
        self.assertEqual(json.loads(sessions[0][11]), [
            {"kind": "key_start", "utc_s": 99.5, "record_id": ids["f0"]},
            {"kind": "takeoff", "utc_s": 102.0, "record_id": ids["s2"], "prev_record_id": ids["s1"], "prev_utc_s": 101.0},
            {"kind": "landing", "utc_s": 104.0, "record_id": ids["s4"], "prev_record_id": ids["s3"], "prev_utc_s": 103.0},
            {"kind": "key_end", "utc_s": 105.0, "record_id": ids["f2"]},
        ])
        self.assertEqual(json.loads(sessions[1][11]), [
            {"kind": "takeoff", "utc_s": 120.0, "record_id": ids["s6"], "prev_record_id": ids["s5"], "prev_utc_s": 110.0},
            {"kind": "last_observed", "utc_s": 121.0, "record_id": ids["s7"], "state": "on_ground"},
        ])
        self.assertEqual(self.members(), {
            "s0": first, "s1": first, "s2": first, "s3": first, "s4": first, "e1": first, "h0": first, "f0": first,
            "f1": first, "f2": first, "e2": None, "e3": None, "s5": None, "s6": second, "s7": second,
        })
        self.assertEqual(summary.sessions, {"android": 2})

    def test_a_file_that_opens_in_the_air_has_no_takeoff_and_a_flight_does_not_run_into_the_next_file(self):
        c = self.common
        run = c.run("run-android")
        self.state(run, "s1", "android", 300.0, True)
        c.sample(run, c.record(run, "both", "android"), 305.0)
        c.behavior(run, "both", occurrence=0, on_ground=0)              # two rows that disagree: not read
        c.behavior(run, "both", occurrence=1, on_ground=1)
        self.state(run, "s2", "android", 310.0, False)
        self.state(run, "t1", "android", 400.0, True, file_ref=FILE_2)  # this file ends in the air
        self.state(run, "u1", "android", 500.0, False, file_ref=FILE_3)  # the next file starts on the ground

        self.analyse()

        ids = self.record_ids()
        sessions = self.rows("SELECT start_utc_s, end_utc_s, boundary FROM flight_session ORDER BY 1")
        self.assertEqual([row[:2] for row in sessions], [(300.0, 310.0), (400.0, 400.0)])
        self.assertEqual(json.loads(sessions[0][2]), [
            {"kind": "first_observed", "utc_s": 300.0, "record_id": ids["s1"], "state": "on_ground"},
            {"kind": "landing", "utc_s": 310.0, "record_id": ids["s2"], "prev_record_id": ids["s1"], "prev_utc_s": 300.0},
        ])
        self.assertEqual([b["kind"] for b in json.loads(sessions[1][2])], ["first_observed", "last_observed"])
        self.assertIsNone(self.members()["u1"])

    def test_a_key_group_with_two_flights_is_split_by_them(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, utc_s, in_air in (("g1", 10.0, False), ("f1", 20.0, True), ("f2", 30.0, True), ("g2", 40.0, False),
                                    ("g3", 45.0, False), ("f3", 50.0, True), ("g4", 60.0, False)):
            self.state(run, name, "aircraft", utc_s, in_air, key="flight0143")

        self.analyse()

        sessions = self.rows("SELECT session_id, start_utc_s, end_utc_s, acquisition, group_key FROM flight_session ORDER BY 2")
        self.assertEqual([row[1:] for row in sessions], [(20.0, 40.0, "aircraft_only", "flight0143"),
                                                         (50.0, 60.0, "aircraft_only", "flight0143")])
        first, second = sessions[0][0], sessions[1][0]
        self.assertEqual(self.members(), {"g1": None, "f1": first, "f2": first, "g2": first, "g3": None, "f3": second,
                                          "g4": second})

    def test_sessions_from_session_keys_without_on_ground_records(self):
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name, file_ref=FILE_1: c.record(run, name, "aircraft", file_ref=file_ref)  # noqa: E731
        c.sample(run, new("v1"), 100.0, key="V1", elapsed=("log_elapsed_s", 0.0))
        c.sample(run, new("v3"), 105.0, key="V1b")                              # another key over the same time
        c.sample(run, new("v2"), 110.0, key="V1", elapsed=("log_elapsed_s", 10.0))
        c.aircraft(run, "v1", model="ATOM 2")
        c.sample(run, new("k1", FILE_2), 200.0, key="flight0143")
        c.sample(run, new("k2", FILE_3), 210.0, key="flight0143")
        c.sample(run, new("k3", FILE_3), key="flight0143")                      # no time
        c.sample(run, new("b1", FILE_4), key="B", elapsed=("boot_elapsed_s", 5.0))
        c.sample(run, new("b2", FILE_4), key="B", elapsed=("boot_elapsed_s", 9.0))
        c.sample(run, new("x1", FILE_2), 150.0)                                 # between the sessions, no key
        c.sample(run, new("x2", FILE_4), elapsed=("boot_elapsed_s", 7.0))       # same file as B, no key, no time

        self.analyse()

        ids = self.record_ids()
        sessions = self.rows("SELECT session_id, group_key, model, start_utc_s, end_utc_s, duration_s, start_raw, end_raw, "
                             "time_status, acquisition, boundary FROM flight_session ORDER BY start_utc_s IS NULL, start_utc_s")
        self.assertEqual([row[1:10] for row in sessions], [
            (None, "ATOM 2", 100.0, 110.0, 10.0, "log_elapsed_s=0.0", "log_elapsed_s=10.0", "confirmed", "aircraft_only"),
            ("flight0143", "ATOM 2", 200.0, 210.0, 10.0, None, None, "confirmed", "aircraft_only"),
            ("B", "ATOM 2", None, None, 4.0, "boot_elapsed_s=5.0", "boot_elapsed_s=9.0", "unconfirmed", "aircraft_only"),
        ])
        self.assertEqual([[b["kind"] for b in json.loads(row[10])] for row in sessions],
                         [["key_start", "key_start", "key_end", "key_end"], ["key_start", "key_end"],
                          ["key_start", "key_end"]])
        clock = self.rows("SELECT rel_clock FROM flight_session WHERE group_key = 'B'")[0][0]
        self.assertEqual(json.loads(sessions[2][10]),
                         [{"kind": "key_start", "utc_s": None, "record_id": ids["b1"], "rel_s": 5.0, "rel_clock": clock},
                          {"kind": "key_end", "utc_s": None, "record_id": ids["b2"], "rel_s": 9.0, "rel_clock": clock}])
        video, keyed, boot = (row[0] for row in sessions)
        # x2 counts 7.0 after b2's 9.0 in source order: the clock was reset, so its 7.0 is not inside B's 5.0 to 9.0
        self.assertEqual(self.members(), {"v1": video, "v2": video, "v3": video, "k1": keyed, "k2": keyed, "k3": keyed,
                                          "b1": boot, "b2": boot, "x1": None, "x2": None})
        self.assertEqual(self.rows("SELECT rel_clock FROM norm_record WHERE source_record_id = 'x2'"),
                         [(f"{clock[:-2]}#{FILE_4.hex()}:1",)])

    def test_sessions_of_two_inputs_are_not_merged(self):
        c = self.common
        one = c.run("run-one")
        two = c.run("run-two", input_ref=INPUT_B, parse_run=2)
        c.sample(one, c.record(one, "a1", "android"), 100.0, key="K")
        c.sample(two, c.record(two, "b1", "android", input_ref=INPUT_B), 100.0, key="K")
        self.analyse()
        self.assertEqual(self.rows("SELECT count(*), count(DISTINCT session_id) FROM norm_record"), [(2, 2)])

    def test_a_flight_without_utc_is_kept_with_its_elapsed_times(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, boot_s, in_air in (("b0", 1.0, False), ("b1", 2.0, True), ("b2", 3.0, True), ("b3", 4.0, False),
                                     ("b4", 5.0, False), ("b5", 6.0, True), ("b6", 7.0, False)):
            c.sample(run, c.record(run, name, "aircraft"), elapsed=("boot_elapsed_s", boot_s))
            c.behavior(run, name, on_ground=0 if in_air else 1)

        self.analyse()

        sessions = self.rows("SELECT session_id, start_utc_s, end_utc_s, duration_s, start_raw, end_raw, time_status, "
                             "rel_start_s, rel_end_s, rel_clock FROM flight_session ORDER BY start_raw")
        # no UTC is made; the span and the duration are seconds on the one clock stretch of the file
        self.assertEqual([row[1:9] for row in sessions],
                         [(None, None, 2.0, "boot_elapsed_s=2.0", "boot_elapsed_s=4.0", "unconfirmed", 2.0, 4.0),
                          (None, None, 1.0, "boot_elapsed_s=6.0", "boot_elapsed_s=7.0", "unconfirmed", 6.0, 7.0)])
        clock = sessions[0][9]
        self.assertTrue(clock.startswith(INPUT_A.hex()) and clock.endswith("|boot_elapsed_s#0"), clock)
        self.assertEqual(sessions[1][9], clock)
        first, second = sessions[0][0], sessions[1][0]
        self.assertEqual(self.members(), {"b0": None, "b1": first, "b2": first, "b3": first, "b4": None, "b5": second,
                                          "b6": second})
        self.assertEqual(self.rows("SELECT count(*), count(rel_s), count(utc_s), min(rel_s), max(rel_s), "
                                   "count(DISTINCT rel_clock) FROM norm_record"), [(7, 7, 0, 1.0, 7.0, 1)])


class LinkTest(EngineCase):
    def test_two_sessions_whose_spans_only_touch_are_no_pair(self):
        # issue #101: 0 s shared made them a candidate, and so a rival of the session's true pair
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (100.0, 101.0, 109.0, 110.0), input_ref=INPUT_A)
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (109.0, 110.0, 115.0, 116.0), input_ref=INPUT_B)

        summary = self.analyse()

        self.assertEqual(self.rows("SELECT start_utc_s, end_utc_s FROM flight_session ORDER BY 1"),
                         [(101.0, 110.0), (110.0, 116.0)])
        self.assertEqual((summary.links, self.rows("SELECT count(*) FROM session_link")), ({}, [(0,)]))

    def test_same_key_and_boundaries_link_two_sessions_and_give_the_offset(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0),
                    input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1098.5, 1108.5),
                    input_ref=INPUT_B, key="K1")
        c.aircraft(aircraft, c.record(aircraft, "config", "aircraft", file_ref=FILE_2), serial="SN-0001-ABCD")
        c.aircraft(phone, "p1", serial="SN-0001-ABCD")
        self.flight(phone, "android", ("q0", "q1", "q2", "q3"), (9000.0, 9010.0, 9100.0, 9110.0),
                    input_ref=INPUT_B, file_ref=FILE_3)                          # another flight, hours later, no key

        summary = self.analyse()

        ids = self.record_ids()
        sessions = dict(self.rows("SELECT source_type, session_id FROM flight_session WHERE group_key = 'K1'"))
        self.assertEqual(self.rows("SELECT source_type, acquisition, group_key FROM flight_session ORDER BY start_utc_s"),
                         [("android", "both", "K1"), ("aircraft", "both", "K1"), ("android", "device_only", None)])
        links = self.rows("SELECT aircraft_session_id, device_session_id, state, candidate_count, offset_s, "
                          "offset_records, matched, mismatched FROM session_link")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][:5], (sessions["aircraft"], sessions["android"], "linked", 1, 1.75))
        self.assertEqual(json.loads(links[0][5]), [[ids["a1"], ids["p1"]], [ids["a3"], ids["p3"]]])
        self.assertEqual(grounds(links[0][6]), {
            "aircraft_serial": [mask("aircraft", "SN-0001-ABCD")], "group_key": "K1",
            "time_range": {"overlap_s": 108.5},
            "boundary_order": {"diff_s": {"takeoff": 2.0, "landing": 1.5}, "spread_s": 0.5},
        })
        self.assertEqual(json.loads(links[0][7]), {})
        self.assertEqual(summary.links, {"linked": 1})

    def test_overlapping_times_alone_leave_a_pair_pending_and_another_serial_unlinks_it(self):
        c = self.common
        video = c.run("run-aircraft")                                           # no serial number, no boundaries
        other = c.run("run-other", input_ref=INPUT_C, parse_run=3)              # another aircraft
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        far = c.run("run-ios", input_ref=INPUT_D, parse_run=4)
        c.sample(video, c.record(video, "v1", "aircraft"), 2000.0, lat=37.0, lon=127.0, key="V")
        c.sample(video, c.record(video, "v2", "aircraft"), 2050.0, lat=37.0001, lon=127.0, key="V")
        c.sample(video, c.record(video, "v3", "aircraft"), 2100.0, lat=37.0002, lon=127.0, key="V")
        c.sample(other, c.record(other, "o1", "aircraft", input_ref=INPUT_C), 2001.0, key="O")
        c.sample(other, c.record(other, "o2", "aircraft", input_ref=INPUT_C), 2100.0, key="O")
        c.aircraft(other, "o1", serial="OTHER-AIRCRAFT")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (2000.0, 2008.0, 2098.0, 2108.0), input_ref=INPUT_B)
        c.aircraft(phone, "p1", serial="SN-0001-ABCD")
        c.sample(phone, c.record(phone, "g1", "android", input_ref=INPUT_B), 2050.5, lat=37.0001, lon=127.0, role="Gps")
        self.flight(far, "ios", ("i0", "i1", "i2", "i3"), (2000.0, 2010.0, 2090.0, 2095.0), input_ref=INPUT_D)
        c.sample(far, c.record(far, "g2", "ios", input_ref=INPUT_D), 2050.5, lat=37.01, lon=127.0, role="Gps")

        summary = self.analyse()

        sessions = {(source, start): session for session, source, start in self.rows(
            "SELECT session_id, source_type, start_utc_s FROM flight_session")}
        video_session, other_session = sessions[("aircraft", 2000.0)], sessions[("aircraft", 2001.0)]
        android, ios = sessions[("android", 2008.0)], sessions[("ios", 2010.0)]
        links = {(a, d): (state_, count, offset, grounds(matched), grounds(mismatched))
                 for a, d, state_, count, offset, matched, mismatched in self.rows(
                     "SELECT aircraft_session_id, device_session_id, state, candidate_count, offset_s, matched, mismatched "
                     "FROM session_link")}
        self.assertEqual(links[(video_session, android)], (
            "pending", 1, None, {"time_range": {"overlap_s": 92.0}, "position": {"pairs": 1, "median_m": 0.0}}, {}))
        state_, count, offset, matched, mismatched = links[(video_session, ios)]
        self.assertEqual((state_, count, offset, matched), ("pending", 2, None, {"time_range": {"overlap_s": 85.0}}))
        self.assertEqual(mismatched["position"]["pairs"], 1)
        self.assertGreater(mismatched["position"]["median_m"], 1000)
        state_, count, offset, matched, mismatched = links[(other_session, android)]
        self.assertEqual((state_, count, offset), ("unlinked", 1, None))
        self.assertEqual(mismatched["aircraft_serial"], {"aircraft": [mask("aircraft", "OTHER-AIRCRAFT")],
                                                         "device": [mask("aircraft", "SN-0001-ABCD")]})
        self.assertEqual(links[(other_session, ios)][0], "pending")         # the iOS session names no serial number
        self.assertEqual(summary.links, {"pending": 3, "unlinked": 1})
        self.assertEqual(self.rows("SELECT DISTINCT acquisition FROM flight_session ORDER BY 1"),
                         [("aircraft_only",), ("device_only",)])

    def test_two_candidates_or_disagreeing_boundaries_are_not_linked(self):
        c = self.common
        one = c.run("run-one")
        two = c.run("run-two", input_ref=INPUT_C, parse_run=3)
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        late = c.run("run-ios", input_ref=INPUT_D, parse_run=4)
        self.flight(one, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0), input_ref=INPUT_A, key="K1")
        self.flight(two, "aircraft", ("b0", "b1", "b2", "b3"), (1000.0, 1010.0, 1100.0, 1110.0), input_ref=INPUT_C, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1098.0, 1108.0), input_ref=INPUT_B, key="K1")
        self.flight(late, "ios", ("i0", "i1", "i2", "i3"), (998.0, 1008.0, 1078.0, 1088.0), input_ref=INPUT_D, key="K2")

        self.analyse()

        links = self.rows("SELECT d.source_type, l.state, l.candidate_count, l.offset_s, l.matched, l.mismatched "
                          "FROM session_link l JOIN flight_session d ON d.session_id = l.device_session_id ORDER BY 1")
        self.assertEqual([row[:4] for row in links], [("android", "pending", 2, None), ("android", "pending", 2, None),
                                                      ("ios", "pending", 2, None), ("ios", "pending", 2, None)])
        self.assertIn("boundary_order", json.loads(links[0][4]))
        self.assertEqual(json.loads(links[2][5])["boundary_order"],
                         {"diff_s": {"takeoff": 2.0, "landing": 22.0}, "spread_s": 20.0})
        self.assertNotIn("group_key", json.loads(links[2][4]))

    def test_sessions_without_on_ground_records_link_by_key_and_time(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        c.sample(aircraft, c.record(aircraft, "a1", "aircraft"), 1000.0, key="K1")
        c.sample(aircraft, c.record(aircraft, "a2", "aircraft"), 1100.0, key="K1")
        c.aircraft(aircraft, "a1", serial="SN-0001-ABCD")
        c.sample(phone, c.record(phone, "p1", "android", input_ref=INPUT_B), 1005.0, key="K1")
        c.sample(phone, c.record(phone, "p2", "android", input_ref=INPUT_B), 1095.0, key="K1")
        c.aircraft(phone, "p1", serial="SN-0001-ABCD")

        summary = self.analyse()

        self.assertEqual(self.rows("SELECT source_type, acquisition, start_utc_s, end_utc_s, boundary FROM flight_session "
                                   "ORDER BY 1"), [
            ("aircraft", "both", 1000.0, 1100.0, json.dumps([
                {"kind": "key_start", "record_id": self.record_ids()["a1"], "utc_s": 1000.0},
                {"kind": "key_end", "record_id": self.record_ids()["a2"], "utc_s": 1100.0}],
                sort_keys=True, separators=(",", ":"))),
            ("android", "both", 1005.0, 1095.0, json.dumps([
                {"kind": "key_start", "record_id": self.record_ids()["p1"], "utc_s": 1005.0},
                {"kind": "key_end", "record_id": self.record_ids()["p2"], "utc_s": 1095.0}],
                sort_keys=True, separators=(",", ":"))),
        ])
        links = self.rows("SELECT state, candidate_count, offset_s, offset_records, matched, mismatched FROM session_link")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][:4], ("linked", 1, None, None))               # no boundary on both sides: no offset
        self.assertEqual(grounds(links[0][4]), {"aircraft_serial": [mask("aircraft", "SN-0001-ABCD")],
                                                   "group_key": "K1", "time_range": {"overlap_s": 90.0}})
        self.assertEqual(json.loads(links[0][5]), {})
        self.assertEqual(summary.links, {"linked": 1})

    def test_on_ground_on_one_side_or_for_one_boundary_does_not_hold_a_link_back(self):
        c = self.common
        video = c.run("run-aircraft")                                           # the aircraft has no on_ground
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        c.sample(video, c.record(video, "v1", "aircraft"), 1000.0, key="K1")
        c.sample(video, c.record(video, "v2", "aircraft"), 1100.0, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1098.0, 1108.0), input_ref=INPUT_B, key="K1")
        cut = c.run("run-cut", input_ref=INPUT_C, parse_run=3, plugin="other_plugin")     # its log ends in the air
        tablet = c.run("run-ios", input_ref=INPUT_D, parse_run=4, plugin="other_plugin")
        for name, utc_s, in_air in (("a0", 1000.0, False), ("a1", 1010.0, True), ("a2", 1100.0, True)):
            self.state(cut, name, "aircraft", utc_s, in_air, input_ref=INPUT_C, key="K1")
        self.flight(tablet, "ios", ("i0", "i1", "i2", "i3"), (998.0, 1008.0, 1098.0, 1108.0), input_ref=INPUT_D, key="K1")

        self.analyse()

        ids = self.record_ids()
        links = {source: (state_, count, offset, records and json.loads(records), json.loads(matched), json.loads(mismatched))
                 for source, state_, count, offset, records, matched, mismatched in self.rows(
                     "SELECT d.source_type, l.state, l.candidate_count, l.offset_s, l.offset_records, l.matched, l.mismatched "
                     "FROM session_link l JOIN flight_session d ON d.session_id = l.device_session_id")}
        self.assertEqual(links["android"], ("linked", 1, None, None, {
            "group_key": "K1", "time_range": {"overlap_s": 100.0}}, {}))
        self.assertEqual(links["ios"], ("linked", 1, 2.0, [[ids["a1"], ids["i1"]]], {
            "group_key": "K1", "time_range": {"overlap_s": 100.0},
            "boundary_order": {"diff_s": {"takeoff": 2.0}, "spread_s": 0.0, "partial": True}}, {}))
        self.assertEqual(len(links), 2)                                         # sessions of two plugins are not paired

    def track(self, run, platform, prefix, times, *, input_ref, key, lat=37.0):
        """GNSS records of one key group, one every listed second, moving north."""
        c = self.common
        for n, utc_s in enumerate(times):
            c.sample(run, c.record(run, f"{prefix}{n}", platform, input_ref=input_ref), utc_s, key=key,
                     lat=lat + n * 0.00001, lon=127.0, role="Gps")

    def test_records_of_another_plugin_in_the_same_input_are_another_source_whichever_is_read_first(self):
        # issue #145: an iOS input holds the flight log of one plugin and the media of another (one extraction).
        # The session took the plugin of the record read first, so with the media first the iOS flight was no
        # candidate for the aircraft of its own plugin.
        def analyse(folder: Path, media_started: str) -> tuple:
            folder.mkdir()
            c = CommonFixture(folder)
            video = c.run("run-aircraft")
            phone = c.run("run-ios", input_ref=INPUT_B, parse_run=2)
            media = c.run("run-ios-media", input_ref=INPUT_B, parse_run=3, plugin="dji_fly.app", started=media_started)
            self.common = c
            self.track(video, "aircraft", "v", [1000.0 + n for n in range(12)], input_ref=INPUT_A, key="FLY001")
            self.track(phone, "ios", "p", [1000.4 + n for n in range(12)], input_ref=INPUT_B, key="flight-9.txt")
            c.record(media, "m0", "ios", input_ref=INPUT_B)
            c.media(media, "m0", 1005.0, 1006.0, media_id="IMG_1", media_type="photo")
            c.db.close()
            summary = run_analysis(c.path, folder / "analysis.db")
            db = sqlite3.connect(folder / "analysis.db")
            try:
                links = db.execute("SELECT state, matched FROM session_link").fetchall()
                media_session = db.execute("SELECT session_id FROM norm_record WHERE source_record_id = 'm0'").fetchall()
                captures = db.execute("SELECT count(*) FROM event WHERE event_type = 'capture'").fetchall()
            finally:
                db.close()
            return (summary.sessions, [(state, sorted(grounds(matched))) for state, matched in links], media_session,
                    captures, summary.actions)

        first = analyse(self.folder / "media-first", "2025-12-31T00:00:00Z")
        later = analyse(self.folder / "media-later", "2026-01-02T00:00:00Z")
        self.assertEqual(first, later)
        sessions, links, media_session, captures, actions = first
        self.assertEqual(sessions, {"aircraft": 1, "ios": 1})
        self.assertEqual(links, [("linked", ["position", "time_range", "track_shift"])])
        # the media record stays, as an event of its own source; it is put in no session of the flight log plugin
        self.assertEqual((media_session, captures, actions), ([(None,)], [(1,)], {}))

    def test_positions_that_agree_link_a_single_pair_whose_keys_differ(self):
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.track(video, "aircraft", "v", [1000.0 + n for n in range(12)], input_ref=INPUT_A, key="PTSC_0001.SRT")
        self.track(phone, "android", "p", [1000.4 + n for n in range(12)], input_ref=INPUT_B, key="flight-17.txt")

        summary = self.analyse()

        links = self.rows("SELECT state, candidate_count, offset_s, matched, mismatched FROM session_link")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][:3], ("linked", 1, -0.4))     # the device fixes lie 0.4 s after the aircraft ones
        matched = grounds(links[0][3])
        self.assertEqual((matched["time_range"], matched["position"]),
                         ({"overlap_s": 10.6}, {"pairs": 12, "median_m": 0.0}))
        self.assertEqual((matched["track_shift"]["shift_s"], matched["track_shift"]["median_m"]), (-0.4, 0.0))
        self.assertEqual(json.loads(links[0][4]), {})
        self.assertEqual(self.rows("SELECT DISTINCT acquisition FROM flight_session"), [("both",)])
        self.assertEqual((summary.links, summary.offsets), ({"linked": 1}, 1))

    def test_the_trace_of_a_link_reaches_its_position_pairs_and_serial_records(self):
        # issue #109: a link on serial numbers and positions kept no record of either, and its trace was empty
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.track(video, "aircraft", "v", [1000.0 + n for n in range(12)], input_ref=INPUT_A, key="PTSC_0001.SRT")
        self.track(phone, "android", "p", [1000.4 + n for n in range(12)], input_ref=INPUT_B, key="flight-17.txt")
        c.aircraft(video, c.record(video, "cfg", "aircraft", file_ref=FILE_2), serial="SN-0001-ABCD")   # outside the session
        c.aircraft(phone, "p3", serial="SN-0001-ABCD")
        computed = []
        original = links._position

        def capture(*args):
            result = original(*args)
            if result is not None:
                computed.extend(result["records"])
            return result

        with mock.patch.object(links, "_position", capture):
            self.analyse()
        ids = self.record_ids()
        link_id, state = self.rows("SELECT link_id, state FROM session_link")[0]
        self.assertEqual((state, len(computed)), ("linked", 12))
        with Tracer(self.analysis, c.path, []) as tracer:
            traced = tracer.trace_row("session_link", link_id)
        roles = [(r["role"], r["analysis"]["record_id"]) for r in traced["records"]]
        self.assertEqual([r for r in roles if r[0].startswith("position_")],
                         [(role, record_id) for pair in computed
                          for role, record_id in zip(("position_aircraft", "position_device"), pair)])
        self.assertEqual([r for r in roles if r[0].endswith("_serial")],
                         [("aircraft_serial", ids["cfg"]), ("device_serial", ids["p3"])])
        self.assertTrue(all(r["common"] is not None for r in traced["records"]) and "missing" not in traced)

        db = sqlite3.connect(self.analysis)         # a link written before #109: nothing is made up
        with db:
            db.execute("""UPDATE session_link SET matched = json_remove(matched, '$.position.records',
                                                                          '$.aircraft_serial_records')""")
        db.close()
        with Tracer(self.analysis, c.path, []) as tracer:
            traced = tracer.trace_row("session_link", link_id)
        self.assertFalse([r for r in traced["records"] if r["role"].startswith("position_") or r["role"].endswith("_serial")])
        self.assertEqual(traced["missing"], [{"ground": "position", "reason": "records_not_stored"},
                                             {"ground": "aircraft_serial", "reason": "records_not_stored"}])

    def test_too_few_position_pairs_leave_differing_keys_pending_and_one_video_links_both_flights(self):
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.track(video, "aircraft", "v", [1000.0 + n for n in range(9)], input_ref=INPUT_A, key="V")     # 9 pairs
        self.track(phone, "android", "p", [1000.4 + n for n in range(9)], input_ref=INPUT_B, key="P")
        long_video = c.run("run-long", input_ref=INPUT_C, parse_run=3, plugin="other_plugin")              # one video, two flights
        tablet = c.run("run-ios", input_ref=INPUT_D, parse_run=4, plugin="other_plugin")
        self.track(long_video, "aircraft", "w", [2000.0 + n for n in range(40)], input_ref=INPUT_C, key="W")
        self.track(tablet, "ios", "i", [2000.4 + n for n in range(12)], input_ref=INPUT_D, key="I1")
        self.track(tablet, "ios", "j", [2020.4 + n for n in range(12)], input_ref=INPUT_D, key="I2", lat=37.0002)

        self.analyse()

        links = self.rows("SELECT d.source_type, l.state, l.candidate_count, json_extract(l.matched, '$.position.pairs'), "
                          "l.mismatched FROM session_link l JOIN flight_session d ON d.session_id = l.device_session_id "
                          "ORDER BY 1, d.start_utc_s")
        # the two flights the one video spans lie apart in time: the video is linked to each
        self.assertEqual(links, [("android", "pending", 1, 9, "{}"), ("ios", "linked", 1, 12, "{}"),
                                 ("ios", "linked", 1, 12, "{}")])
        self.assertEqual(self.rows("SELECT DISTINCT acquisition FROM flight_session ORDER BY 1"),
                         [("aircraft_only",), ("both",), ("device_only",)])

    def test_two_aircraft_sessions_that_overlap_leave_the_device_session_pending(self):
        c = self.common
        video = c.run("run-aircraft")
        tablet = c.run("run-ios", input_ref=INPUT_B, parse_run=2)
        other = c.run("run-aircraft-2", input_ref=INPUT_C, parse_run=3)
        self.track(video, "aircraft", "w", [2000.0 + n for n in range(40)], input_ref=INPUT_A, key="W")
        self.track(other, "aircraft", "x", [2005.0 + n for n in range(16)], input_ref=INPUT_C, key="X",
                   lat=37.00005)
        self.track(tablet, "ios", "i", [2000.4 + n for n in range(20)], input_ref=INPUT_B, key="I1")
        self.analyse()
        links = self.rows("SELECT a.start_utc_s, l.state FROM session_link l "
                          "JOIN flight_session a ON a.session_id = l.aircraft_session_id ORDER BY 1")
        # both agree with the tablet flight, and each holds part of the time of the other
        self.assertEqual(links, [(2000.0, "pending"), (2005.0, "pending")])

    def test_a_piece_of_a_flight_takes_its_offset_from_the_tracks(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (999.0, 1001.0, 1015.0, 1017.0), input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (997.0, 999.0, 1013.0, 1015.0), input_ref=INPUT_B, key="K1")
        self.moving(aircraft, "aircraft", "v", 1000.0, 30, input_ref=INPUT_A, key="K1")
        self.moving(phone, "android", "g", 998.8, 30, input_ref=INPUT_B, key="K1")    # the tracks say 1.2 s
        for name, utc_s in (("k0", 1020.0), ("k1", 1030.0)):          # another piece of the aircraft, after it
            c.sample(aircraft, c.record(aircraft, name, "aircraft", input_ref=INPUT_A), utc_s, key="K9")
        for name, utc_s in (("q0", 1025.0), ("q1", 1035.0)):          # the phone flight goes on over that piece
            c.sample(phone, c.record(phone, name, "android", input_ref=INPUT_B), utc_s, key="K1")
        self.analyse()
        state_, offset, matched = self.rows("SELECT l.state, l.offset_s, l.matched FROM session_link l "
                                            "JOIN flight_session a ON a.session_id = l.aircraft_session_id "
                                            "WHERE a.start_utc_s = 999.0")[0]
        # the boundaries say 2.0 s; a piece may hold a boundary of another flight, so the tracks give it
        self.assertEqual((state_, offset), ("linked", 1.2))
        self.assertIn("track_shift", json.loads(matched))

    def test_candidates_that_overlap_each_other_leave_their_links_pending(self):
        c = self.common
        video = c.run("run-aircraft")
        tablet = c.run("run-ios", input_ref=INPUT_B, parse_run=2)
        phone = c.run("run-android", input_ref=INPUT_C, parse_run=3)
        self.track(video, "aircraft", "w", [2000.0 + n for n in range(40)], input_ref=INPUT_A, key="W")
        self.track(tablet, "ios", "i", [2000.4 + n for n in range(12)], input_ref=INPUT_B, key="I1")
        self.track(tablet, "ios", "j", [2020.4 + n for n in range(12)], input_ref=INPUT_B, key="I2", lat=37.0002)
        self.track(phone, "android", "p", [2022.4 + n for n in range(12)], input_ref=INPUT_C, key="P",
                   lat=37.00022)
        self.analyse()
        links = self.rows("SELECT d.source_type, d.start_utc_s, l.state, l.candidate_count FROM session_link l "
                          "JOIN flight_session d ON d.session_id = l.device_session_id ORDER BY 2")
        # the phone and the second tablet flight overlap: which of them the video holds is not known
        self.assertEqual(links, [("ios", 2000.4, "linked", 1), ("ios", 2020.4, "pending", 1),
                                 ("android", 2022.4, "pending", 1)])
        # each pair names the candidates it was held against (issue #185): the first is apart from both others,
        # the other two overlap each other for 9 s and hold each other back
        ids = dict(self.rows("SELECT start_utc_s, session_id FROM flight_session WHERE source_type <> 'aircraft'"))
        grounds = {start: (json.loads(matched).get("candidates"), json.loads(mismatched).get("candidates"))
                   for start, matched, mismatched in self.rows(
                       "SELECT d.start_utc_s, l.matched, l.mismatched FROM session_link l "
                       "JOIN flight_session d ON d.session_id = l.device_session_id")}
        apart = lambda start, gap: {"session_id": ids[start], "shared": "aircraft", "reading": "apart",  # noqa: E731
                                    "timeline": "utc", "gap_s": gap}
        overlaps = lambda start: {"session_id": ids[start], "shared": "aircraft", "reading": "overlaps",  # noqa: E731
                                  "timeline": "utc", "overlap_s": 9.0}
        self.assertEqual(grounds, {2000.4: ([apart(2020.4, 9.0), apart(2022.4, 11.0)], None),
                                   2020.4: ([apart(2000.4, 9.0)], [overlaps(2022.4)]),
                                   2022.4: ([apart(2000.4, 11.0)], [overlaps(2020.4)])})

    def hover_then_fly(self, run, platform, prefix, start, *, input_ref, key, hover=40, fly=20):
        """GNSS records once a second: hover seconds at the place every flight starts from, then fly seconds north."""
        c = self.common
        for n in range(hover + fly):
            lat = 37.0 + max(0, n - hover + 1) * 0.00002
            c.sample(run, c.record(run, f"{prefix}{n}", platform, input_ref=input_ref), start + n, key=key, lat=lat,
                     lon=127.0, role="Gps")

    def test_a_candidate_whose_time_is_not_known_holds_no_link_back(self):
        # issue #185: two flights from one place, each with its phone in UTC, and a short phone record of 1.3 s at
        # that place on a clock of its own. Its time is known on no timeline of the aircraft, so it was not apart
        # from the true phone of either flight, and both pairs stayed pending
        c = self.common
        aircraft = c.run("run-aircraft")
        android = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        ios = c.run("run-ios", input_ref=INPUT_C, parse_run=3)
        self.hover_then_fly(aircraft, "aircraft", "a", 2000.0, input_ref=INPUT_A, key="A6")
        self.hover_then_fly(aircraft, "aircraft", "b", 3000.0, input_ref=INPUT_A, key="A7")
        self.hover_then_fly(android, "android", "p", 2000.4, input_ref=INPUT_B, key="D19")
        self.hover_then_fly(ios, "ios", "i", 3000.4, input_ref=INPUT_C, key="D17")
        for n in range(14):                     # seconds 0 to 1.3 on the phone's own clock, at the place
            c.record(ios, f"s{n}", "ios", input_ref=INPUT_C, file_ref=FILE_2)
            c.sample(ios, f"s{n}", None, role="Gps", lat=37.0, lon=127.0, key="D14",
                     elapsed=("boot_elapsed_s", round(0.1 * n, 1)))
        for n in range(14):                     # another record on a clock of its own that flies east from there
            c.record(ios, f"e{n}", "ios", input_ref=INPUT_C, file_ref=FILE_3)
            c.sample(ios, f"e{n}", None, role="Gps", lat=37.0, lon=127.0 + n * 0.00003, key="DX",
                     elapsed=("boot_elapsed_s", float(n)))

        summary = self.analyse()

        sessions = dict(self.rows("SELECT session_id, coalesce(group_key, '') FROM flight_session"))
        links_ = {(sessions[a], sessions[d]): (state, json.loads(matched), json.loads(mismatched), json.loads(relation or "null"))
                  for a, d, state, matched, mismatched, relation in self.rows(
                      "SELECT aircraft_session_id, device_session_id, state, matched, mismatched, time_relation "
                      "FROM session_link")}
        self.assertEqual({pair: value[0] for pair, value in links_.items()}, {
            ("A6", "D19"): "linked", ("A7", "D17"): "linked", ("A6", "D14"): "pending", ("A7", "D14"): "pending",
            ("A6", "DX"): "pending", ("A7", "DX"): "pending"})
        # the short record fits the hover at many shifts: its time is not known, and the linked pairs name it
        self.assertEqual(links_[("A6", "D14")][3]["track"]["reason"], "ambiguous")
        d14, dx = (next(session for session, key in sessions.items() if key == name) for name in ("D14", "DX"))
        for pair in (("A6", "D19"), ("A7", "D17")):
            _, matched, mismatched, _ = links_[pair]
            self.assertEqual(mismatched, {})
            self.assertEqual(matched["candidates"], [{
                "session_id": d14, "shared": "aircraft", "reading": "time_unknown", "time": "not_placed",
                "relation": {"device": {"status": "unconfirmed", "method": "samples"},
                             "track": {"status": "unconfirmed", "method": "track", "reason": "ambiguous"}}},
                {"session_id": dx, "shared": "aircraft", "reading": "another_flight", "track": "no_fit"}])
            self.assertLess(matched["position"]["median_m"], 2.0)
        # the short record's own pairs are held against nothing and name no candidate
        self.assertTrue(all("candidates" not in links_[pair][1] for pair in links_ if pair[1] in ("D14", "DX")))
        self.assertEqual(summary.links, {"linked": 2, "pending": 4})
        self.assertEqual(self.rows("SELECT DISTINCT acquisition FROM flight_session WHERE group_key IN ('A6', 'D19')"),
                         [("both",)])

    def test_an_aircraft_whose_track_holds_the_device_fixes_still_competes_without_a_time(self):
        # issue #185, the other side: a phone log records one aircraft. Here the phone stood still, and an aircraft
        # session on a clock of its own stood at the very same fixes, so its time is not settled but its track holds
        # the phone's fixes as well as the flight in UTC does (a shape seen in the FIMI COMMON)
        c = self.common
        aircraft = c.run("run-aircraft")
        idle = c.run("run-aircraft-2", input_ref=INPUT_C, parse_run=3)
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.hover_then_fly(aircraft, "aircraft", "a", 2000.0, input_ref=INPUT_A, key="A", hover=20)
        self.hover_then_fly(phone, "android", "p", 2000.4, input_ref=INPUT_B, key="P", hover=20, fly=0)
        for n in range(60):
            c.record(idle, f"s{n}", "aircraft", input_ref=INPUT_C)
            c.sample(idle, f"s{n}", None, role="Gps", lat=37.0, lon=127.0, key="IDLE",
                     elapsed=("boot_elapsed_s", float(n)))

        self.analyse()

        sessions = dict(self.rows("SELECT session_id, group_key FROM flight_session"))
        links_ = {sessions[a]: (state, json.loads(mismatched), json.loads(relation or "null"))
                  for a, state, mismatched, relation in self.rows(
                      "SELECT aircraft_session_id, state, mismatched, time_relation FROM session_link")}
        self.assertEqual({key: value[0] for key, value in links_.items()}, {"A": "pending", "IDLE": "pending"})
        self.assertEqual(links_["IDLE"][2]["track"]["reason"], "ambiguous")
        idle_id = next(session for session, key in sessions.items() if key == "IDLE")
        self.assertEqual(links_["A"][1]["candidates"], [
            {"session_id": idle_id, "shared": "device", "reading": "same_fixes", "track_median_m": 0.0}])

    def moving(self, run, platform, prefix, start, count, *, input_ref, key, step=0.00002):
        """GNSS records every 0.5 s along a line north. Record n of every call is at the same place."""
        c = self.common
        for n in range(count):
            c.sample(run, c.record(run, f"{prefix}{n}", platform, input_ref=input_ref), start + 0.5 * n, key=key,
                     lat=37.0 + n * step, lon=127.0, role="Gps")

    def test_the_offset_of_a_pair_without_boundaries_comes_from_its_tracks(self):
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.moving(video, "aircraft", "v", 1000.0, 40, input_ref=INPUT_A, key="PTSC_0001.SRT")
        self.moving(phone, "android", "p", 998.8, 40, input_ref=INPUT_B, key="flight-17.txt")   # 1.2 s behind

        summary = self.analyse()

        state_, offset, records, matched = self.rows("SELECT state, offset_s, offset_records, matched FROM session_link")[0]
        self.assertEqual((state_, offset), ("linked", 1.2))
        shift = json.loads(matched)["track_shift"]
        self.assertEqual((shift["shift_s"], shift["median_m"]), (1.2, 0.0))
        self.assertGreaterEqual(shift["rise_m"], 1.0)
        names = {record_id: name for name, record_id in self.record_ids().items()}
        pairs = [(names[a], names[d]) for a, d in json.loads(records)]
        self.assertEqual(len(pairs), shift["pairs"])
        self.assertGreaterEqual(len(pairs), 38)
        self.assertTrue(all(a[1:] == d[1:] for a, d in pairs), pairs[:3])      # v<n> with p<n>
        self.assertEqual(summary.offsets, 1)

    def test_boundaries_give_the_offset_before_tracks_and_a_still_track_gives_none(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (999.0, 1001.0, 1015.0, 1017.0), input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (997.0, 999.0, 1013.0, 1015.0), input_ref=INPUT_B, key="K1")
        self.moving(aircraft, "aircraft", "v", 1000.0, 30, input_ref=INPUT_A, key="K1")
        self.moving(phone, "android", "g", 998.8, 30, input_ref=INPUT_B, key="K1")    # the tracks say 1.2 s
        hover = c.run("run-hover", input_ref=INPUT_C, parse_run=3, plugin="other_plugin")
        tablet = c.run("run-ios", input_ref=INPUT_D, parse_run=4, plugin="other_plugin")
        self.moving(hover, "aircraft", "h", 1000.0, 30, input_ref=INPUT_C, key="K2", step=0.0)
        self.moving(tablet, "ios", "i", 998.8, 30, input_ref=INPUT_D, key="K2", step=0.0)

        summary = self.analyse()

        ids = self.record_ids()
        links = {source: (state_, offset, records and json.loads(records), json.loads(matched))
                 for source, state_, offset, records, matched in self.rows(
                     "SELECT d.source_type, l.state, l.offset_s, l.offset_records, l.matched "
                     "FROM session_link l JOIN flight_session d ON d.session_id = l.device_session_id")}
        state_, offset, records, matched = links["android"]
        self.assertEqual((state_, offset, records), ("linked", 2.0, [[ids["a1"], ids["p1"]], [ids["a3"], ids["p3"]]]))
        self.assertNotIn("track_shift", matched)
        state_, offset, records, matched = links["ios"]
        self.assertEqual((state_, offset, records), ("linked", None, None))
        self.assertNotIn("track_shift", matched)
        self.assertEqual(summary.offsets, 1)

    def test_times_that_overlap_without_a_common_key_stay_pending(self):
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        c.sample(video, c.record(video, "v1", "aircraft"), 1000.0, key="V")
        c.sample(video, c.record(video, "v2", "aircraft"), 1100.0, key="V")
        c.sample(phone, c.record(phone, "p1", "android", input_ref=INPUT_B), 1005.0, key="P")
        c.sample(phone, c.record(phone, "p2", "android", input_ref=INPUT_B), 1095.0, key="P")
        self.analyse()
        self.assertEqual(self.rows("SELECT state, candidate_count, offset_s, matched, mismatched FROM session_link"),
                         [("pending", 1, None, '{"time_range":{"overlap_s":90.0}}', "{}")])
        self.assertEqual(self.rows("SELECT DISTINCT acquisition FROM flight_session ORDER BY 1"),
                         [("aircraft_only",), ("device_only",)])

    def test_boundaries_that_disagree_keep_a_single_pair_with_the_same_key_pending(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0), input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1078.0, 1088.0), input_ref=INPUT_B, key="K1")
        self.analyse()
        links = self.rows("SELECT state, candidate_count, offset_s, offset_records, matched, mismatched FROM session_link")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][:4], ("pending", 1, None, None))
        self.assertEqual(json.loads(links[0][4]), {"group_key": "K1", "time_range": {"overlap_s": 88.0}})
        self.assertEqual(json.loads(links[0][5]), {"boundary_order": {"diff_s": {"takeoff": 2.0, "landing": 22.0},
                                                                      "spread_s": 20.0}})

    def test_equal_keys_whose_times_do_not_overlap_are_unlinked(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0), input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (5000.0, 5010.0, 5100.0, 5110.0), input_ref=INPUT_B, key="K1")
        self.analyse()
        links = self.rows("SELECT state, candidate_count, offset_s, matched, mismatched FROM session_link")
        self.assertEqual(len(links), 1)
        state_, count, offset, matched, mismatched = links[0]
        self.assertEqual((state_, count, offset), ("unlinked", 0, None))
        self.assertEqual(json.loads(matched)["group_key"], "K1")
        self.assertEqual(json.loads(mismatched)["time_range"], {"gap_s": 3890.0})


class IdentityTest(EngineCase):
    def test_identifiers_are_hashed_masked_and_written_once_per_record(self):
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android")  # noqa: E731
        c.aircraft(run, new("r1"), serial="SN1234567890", occurrence=0)
        c.aircraft(run, "r1", serial="SN1234567890", occurrence=1)          # the same value twice in one record
        c.aircraft(run, new("r1b"), serial="SN1234567890")
        c.app(run, new("r2"), email="pilot@example.com")
        c.device(run, new("r3"), "SM-N976B")
        c.app(run, new("r4"), app_id="com.example.app")
        c.aircraft(run, new("r6"), model="ATOM 2")                          # no serial number

        summary = self.analyse()

        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
        rows = self.rows("SELECT n.source_record_id, i.id_kind, i.id_hash, i.id_masked FROM identity i "
                         "JOIN norm_record n USING (record_id) ORDER BY n.record_id, i.id_kind")
        self.assertEqual(rows, [
            ("r1", "aircraft", sha("SN1234567890"), "SN12******90"),
            ("r1b", "aircraft", sha("SN1234567890"), "SN12******90"),
            ("r2", "account", sha("pilot@example.com"), "p****@example.com"),
            ("r3", "device", sha("SM-N976B"), "SM-N976B"),
            ("r4", "app", sha("com.example.app"), "com.example.app"),
        ])
        self.assertEqual(summary.identities, {"aircraft": 2, "account": 1, "device": 1, "app": 1})


class TrackTest(EngineCase):
    def test_the_summary_of_a_flight_reads_home_points_and_speeds_as_common_holds_them(self):
        # issue #115: what a flight's observations give, from COMMON values alone, each with its record
        c = self.common
        run = c.run("run-android")
        gps = lambda name, utc_s, lat: c.sample(run, c.record(run, name, "android"), utc_s,  # noqa: E731
                                                 role="Gps", lat=lat, lon=127.0)
        self.state(run, "s0", "android", 99.0, False)
        self.state(run, "s1", "android", 100.0, True)
        gps("g0", 100.5, 37.0)
        c.sample(run, "g0", 100.5, occurrence=1, role="home_point", lat=37.0, lon=127.0)
        gps("g1", 105.0, 37.001)
        gps("g2", 108.0, 37.003)
        gps("g2b", 108.0, 37.0031)                                            # the time of g2 again
        gps("g3", 109.0, 37.0035)
        c.sample(run, "g3", 109.0, occurrence=1, role="home_point", lat=37.0035, lon=127.0)   # a new home point
        self.state(run, "s2", "android", 110.0, True)
        self.state(run, "s3", "android", 111.0, False)
        for name, speed in (("s1", 3.0), ("s2", 7.5)):
            c.db.execute("UPDATE behavior SET horizontal_speed_m_s = ? WHERE source_record_id = ?", (speed, name))

        self.analyse()

        ids = self.record_ids()
        deg = math.pi * 6_371_000 / 180
        summary = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["summary"]
        self.assertEqual(summary, {
            "span": [100.5, 109.0], "fixes": 5, "repeated_times": 1, "copies": 0, "segments": 1,
            "path_m": round(0.0035 * deg, 1),                                 # g2b is counted once with g2
            "max_from_takeoff": {"m": round(0.0035 * deg, 1), "record_id": ids["g3"], "takeoff_record_id": ids["g0"]},
            "max_from_home": {"m": round(0.003 * deg, 1), "record_id": ids["g2"], "home_record_id": ids["g0"]},
            "max_horizontal_speed": {"m_s": 7.5, "record_id": ids["s2"]},
            "missing": {}, "not_in_common": ["battery"]})

    def test_track_segments_and_takeoff_and_landing_points(self):
        c = self.common
        run = c.run("run-android")
        log = lambda name: c.record(run, name, "android")  # noqa: E731
        gps = lambda name, utc_s, lat, **more: c.sample(run, log(name), utc_s, role="Gps", lat=lat,  # noqa: E731
                                                        lon=None if lat is None else 127.0, **more)
        c.sample(run, c.record(run, "f0", "android", file_ref=FILE_2), 98.0, key="F")     # the key widens the session
        c.sample(run, c.record(run, "f1", "android", file_ref=FILE_2), 131.0, key="F")
        self.state(run, "st0", "android", 99.0, False)
        gps("p0", 99.5, 37.0, height=0.0, height_ref="takeoff_relative")
        self.state(run, "st1", "android", 100.0, True)
        gps("p1", 101.0, 37.001, height=2.0, height_ref="takeoff_relative")
        gps("p2", 102.0, 37.002, height=4.0, height_ref="takeoff_relative")
        gps("p3", 103.0, None, height=5.0, height_ref="takeoff_relative")     # no position: the line breaks
        gps("p4", 104.0, 37.004, height=6.0, height_ref="takeoff_relative")
        c.sample(run, log("local"), 105.0, role="Vio", x=1.0, y=1.0)          # the track keeps to GNSS
        gps("p5", 112.0, 37.005, height=99.0, height_ref="weird")             # 8 s later; height of unknown reference
        gps("p6", 113.0, 37.006)
        gps("q", 115.0, 37.008)                                               # written before p-late
        gps("p-late", 114.5, 37.007)
        self.state(run, "st2", "android", 129.0, True)
        gps("p7", 129.5, 37.009, height=1.0, height_ref="takeoff_relative")
        self.state(run, "st3", "android", 130.0, False)
        gps("p8", 140.0, 37.02)                                               # after the session

        summary = self.analyse()

        ids = self.record_ids()
        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s"), [
            ("p0", 0, None), ("p1", 0, None), ("p2", 0, None), ("p4", 1, "missing"), ("p5", 2, "gap"), ("p6", 2, None),
            ("p-late", 2, None), ("q", 3, "time_reverse"), ("p7", 4, "gap"),
        ])
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE break_before IS NOT NULL AND segment_no IS NULL"),
                         [(0,)])
        session = self.rows("SELECT track_pos_kind, takeoff_record_id, landing_record_id, lon_scale, bounds "
                            "FROM flight_session")
        self.assertEqual(len(session), 1)
        kind, takeoff, landing, lon_scale, bounds = session[0]
        self.assertEqual((kind, takeoff, landing), ("gnss", ids["p0"], ids["p7"]))
        lats = [37.0, 37.001, 37.002, 37.004, 37.005, 37.006, 37.007, 37.008, 37.009]
        self.assertAlmostEqual(lon_scale, math.cos(math.radians(sum(lats) / len(lats))), places=12)
        bounds = json.loads(bounds)
        axis, mean_lat, m_per_deg = bounds.pop("axis_m"), bounds.pop("mean_lat"), bounds.pop("m_per_deg")
        deg = math.pi * 6_371_000 / 180                                       # metres of a degree of latitude
        self.assertEqual(bounds.pop("summary"), {                             # issue #115
            "span": [99.5, 129.5], "fixes": 9, "repeated_times": 0, "copies": 0, "segments": 5,
            "path_m": round(0.004 * deg, 1),                                  # p0-p1-p2 and p5-p6-p-late; no break
            "max_from_takeoff": {"m": round(0.009 * deg, 1), "record_id": ids["p7"], "takeoff_record_id": ids["p0"]},
            "max_from_home": None, "max_horizontal_speed": None,
            "missing": {"max_from_home": "no_home_point", "max_horizontal_speed": "no_common_value"},
            "not_in_common": ["battery"]})
        self.assertEqual(bounds, {"lat": [37.0, 37.009], "lon": [127.0, 127.0], "alt_m": [0.0, 6.0],
                                  "height_ref": "relative", "observation_role": "Gps",
                                  "height_basis": {"common_run_id": "run-android", "basis_id": "run-android.height.takeoff"},
                                  "heights_left_out": 1,            # p5: a height of an unknown reference
                                  # issue #148: p3 states a height alone; p6, q and p-late have none within 1 s of it
                                  "height_join": {"joined": 0, "max_apart_s": None, "window_s": 1.0,
                                                  "not_joined": {"no_record": 3}},
                                  "other_streams": [{"pos_kind": "vio", "observation_role": "Vio", "records": 1}]})
        self.assertAlmostEqual(mean_lat, sum(lats) / len(lats), places=12)
        self.assertAlmostEqual(m_per_deg, math.pi * 6_371_000 / 180, places=9)
        self.assertEqual(axis["lon"], 0.0)                                    # one longitude: no width
        self.assertAlmostEqual(axis["lat"], 0.009 * math.pi * 6_371_000 / 180, places=6)
        self.assertEqual(axis["alt"], 6.0)
        self.assertEqual(summary.track_points, 9)
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE alt_record_id IS NOT NULL"), [(0,)])

    def test_a_height_of_another_record_is_not_taken_when_it_is_far_ambiguous_or_of_an_unknown_reference(self):
        # issue #148: every fix but "own" states no height; the height records are of the same session
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android")  # noqa: E731
        fix = lambda name, utc_s, **more: c.sample(run, new(name), utc_s, role="Gps", lat=37.0, lon=127.0,  # noqa: E731
                                                   key="F", **more)
        alt = lambda name, utc_s, value, role="Alt", ref="takeoff_relative", **more: c.sample(  # noqa: E731
            run, new(name), utc_s, role=role, height=value, height_ref=ref, key="F", **more)
        fix("own", 100.0, height=5.0, height_ref="takeoff_relative")
        alt("a-own", 100.0, 50.0)                               # the fix keeps its own height
        fix("tie", 110.0)
        alt("t1", 109.5, 1.0)
        alt("t2", 110.5, 2.0)                                   # as near as t1, another height
        fix("same", 120.0)
        alt("e1", 119.5, 3.0)
        alt("e2", 120.5, 3.0)                                   # as near as e1, the same height: e1, the earlier
        fix("roles", 130.0)
        alt("r1", 130.1, 4.0)
        alt("r2", 130.8, 4.5, role="Baro")                      # a second height stream in the window
        fix("origins", 140.0)
        alt("o1", 140.1, 6.0)
        alt("o2", 140.2, 6.5, origin="second")                  # a second height origin in the window
        fix("unknown", 150.0)
        alt("u1", 150.0, 7.0, ref="weird")                      # a height of an unknown reference is no candidate
        fix("far", 160.0)
        alt("f1", 161.5, 8.0)                                   # 1.5 s away
        fix("clock", 170.0)
        alt("c1", 170.0, 9.0, clock="CAM")                      # the same second on another clock
        fix("run", 180.0)
        other = c.run("run-android-2", parse_run=2)             # the same second in another COMMON run: its height
        c.sample(other, c.record(other, "x1", "android"), 180.0, role="Alt", height=9.5,     # basis is another row
                 height_ref="takeoff_relative", key="F")
        fix("coord", 190.0)
        c.sample(run, new("g2"), 190.2, role="Gps2", lat=37.0, lon=127.0, height=4.0,        # a fix of another
                 height_ref="takeoff_relative", key="F")                                     # stream, no height record

        self.analyse()

        ids = self.record_ids()
        self.assertEqual(self.rows("SELECT source_record_id, alt_m, height_ref, alt_record_id FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s"), [
            ("own", 5.0, "relative", None), ("tie", None, None, None), ("same", 3.0, "relative", ids["e1"]),
            ("roles", None, None, None), ("origins", None, None, None), ("unknown", None, None, None),
            ("far", None, None, None), ("clock", None, None, None), ("run", None, None, None),
            ("coord", None, None, None)])
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual(bounds["height_join"], {"joined": 1, "max_apart_s": 0.5, "window_s": 1.0, "not_joined": {
            "no_record": 5, "several_streams": 2, "tie": 1}})
        self.assertEqual((bounds["alt_m"], bounds["height_ref"], bounds["heights_left_out"]), ([3.0, 5.0], "relative", 0))
        # the height records are as COMMON holds them, and no point of the track
        self.assertEqual(self.rows("SELECT count(*), count(alt_record_id), count(segment_no) FROM norm_record "
                                   "WHERE pos_kind IS NULL AND alt_m IS NOT NULL"), [(13, 0, 0)])

    def test_height_records_equally_near_in_milliseconds_are_a_tie_whatever_the_doubles_compute(self):
        # issue #157: the times of the source are whole milliseconds. 1428.169 - 1428.109 computes
        # 0.060000000000172804 and 1428.229 - 1428.169 computes 0.05999999999994543: both are 60 ms
        c = self.common
        run = c.run("run-android")
        new = lambda name: c.record(run, name, "android")  # noqa: E731
        fix = lambda name, utc_s: c.sample(run, new(name), utc_s, role="Gps", lat=37.0, lon=127.0, key="F")  # noqa: E731
        alt = lambda name, utc_s, value: c.sample(run, new(name), utc_s, role="Alt", height=value,  # noqa: E731
                                                   height_ref="takeoff_relative", key="F")
        self.assertNotEqual(1428.169 - 1428.109, 1428.229 - 1428.169)
        alt("t1", 1428.109, 0.01739501953125)
        fix("tie", 1428.169)                        # the record of the issue: 60 ms after t1, 60 ms before t2
        alt("t2", 1428.229, 0.021728515625)
        alt("n1", 1438.109, 1.0)
        fix("nearer", 1438.169)                     # 60 ms after n1, 61 ms before n2: n1 is nearer
        alt("n2", 1438.230, 2.0)
        alt("e1", 1448.109, 3.0)
        fix("same", 1448.169)                       # 60 ms on each side, one height: the earlier record is named
        alt("e2", 1448.229, 3.0)
        alt("w1", 2047.001, 4.0)                    # 1 s before, across a power of two: 2048.001 - 2047.001
        fix("edge", 2048.001)                       # computes 1.0000000000002274, and is within the window
        alt("x1", 2057.0, 5.0)                      # 1.001 s before: outside the window
        fix("out", 2058.001)
        self.assertGreater(2048.001 - 2047.001, 1.0)

        self.analyse()

        ids = self.record_ids()
        self.assertEqual(self.rows("SELECT source_record_id, alt_m, alt_record_id FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s"), [
            ("tie", None, None), ("nearer", 1.0, ids["n1"]), ("same", 3.0, ids["e1"]), ("edge", 4.0, ids["w1"]),
            ("out", None, None)])
        join = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["height_join"]
        self.assertEqual((join["joined"], join["not_joined"]), (3, {"no_record": 1, "tie": 1}))

    def test_a_copy_of_a_measurement_does_not_break_the_line_at_the_measurement_after_it(self):
        # issue #158: an app logs one sample twice, the copy after the next sample. The next sample was compared
        # with the copy, lay before it in the file and so became a time_reverse
        c = self.common
        run = c.run("run-ios")
        fix = lambda name, utc_s, lat: c.sample(run, c.record(run, name, "ios"), utc_s, role="Gps",  # noqa: E731
                                                 lat=lat, lon=127.0, key="F")
        fix("a", 100.0, 37.0)
        fix("b", 100.2, 37.00001)               # about 1.1 m on
        fix("a-copy", 100.0, 37.0)              # a again, written after b
        fix("a-again", 100.0, 37.0)             # and once more
        fix("c", 100.4, 37.00002)
        fix("c-copy", 100.4, 37.00002)          # a copy right after its measurement

        self.analyse()

        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s, record_id"), [
            ("a", 0, None), ("a-copy", 0, None), ("a-again", 0, None), ("b", 0, None), ("c", 0, None),
            ("c-copy", 0, None)])
        self.assertEqual(self.rows("SELECT count(*), count(lat) FROM norm_record"), [(6, 6)])     # every row is kept
        summary = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["summary"]
        deg = math.pi * 6_371_000 / 180
        self.assertEqual((summary["fixes"], summary["repeated_times"], summary["copies"], summary["segments"],
                          summary["path_m"]), (6, 3, 3, 1, round(0.00002 * deg, 1)))

    def test_equal_times_alone_make_no_copy_and_a_copy_hides_no_break(self):
        # issue #158: what is no copy, and the breaks that stay
        c = self.common
        run = c.run("run-ios")
        new = lambda name: c.record(run, name, "ios")  # noqa: E731
        fix = lambda name, utc_s, lat, **more: c.sample(run, new(name), utc_s, role="Gps", lat=lat,  # noqa: E731
                                                        lon=127.0, key="F", **more)
        fix("x", 110.0, 37.1)
        fix("y", 110.2, 37.10001)
        fix("x2", 110.0, 37.2)                  # the time of x, another coordinate: a measurement, and y lies
        fix("p", 120.0, 37.3)                   # before it in the file
        fix("q", 120.2, 37.30001)
        fix("p2", 120.0, 37.3, clock="CAM")     # the time and place of p on another clock
        fix("r", 130.0, 37.4, height=1.0, height_ref="takeoff_relative")
        fix("s", 130.2, 37.40001)
        fix("r2", 130.0, 37.4, height=1.0, height_ref="takeoff_relative", origin="second")   # another height origin
        fix("m", 140.0, 37.5)
        c.sample(run, new("lost"), 140.0, role="Gps", lat=0.0, lon=0.0, key="F")     # no usable position
        fix("n", 140.2, 37.50001)
        fix("m-copy", 140.0, 37.5)              # a copy of m: the record without a position still breaks at n
        fix("g", 150.0, 37.6)
        fix("g-copy", 150.0, 37.6)
        fix("h", 156.0, 37.60001)               # 6 s after g
        fix("u", 160.0, 37.7)
        fix("u-later", 160.2, 37.7)             # the place of u 0.2 s later: the aircraft stood still

        self.analyse()

        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY utc_s, record_id"), [
            ("x", 0, None), ("x2", 0, None), ("y", 1, "time_reverse"),
            ("p", 2, "gap"), ("p2", 2, None), ("q", 3, "time_reverse"),
            ("r", 4, "gap"), ("r2", 4, None), ("s", 5, "time_reverse"),
            ("m", 6, "gap"), ("m-copy", 6, None), ("n", 7, "missing"),
            ("g", 8, "gap"), ("g-copy", 8, None), ("h", 9, "gap"), ("u", 9, None), ("u-later", 9, None)])
        summary = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["summary"]
        self.assertEqual((summary["fixes"], summary["repeated_times"], summary["copies"], summary["segments"]),
                         (17, 5, 2, 10))

    def test_no_point_when_no_track_record_is_near_the_transition(self):
        c = self.common
        run = c.run("run-android")
        self.state(run, "st0", "android", 99.0, False)
        self.state(run, "st1", "android", 100.0, True)
        c.sample(run, c.record(run, "p1", "android"), 105.0, role="Gps", lat=37.0, lon=127.0)
        self.state(run, "st2", "android", 110.0, True)
        self.state(run, "st3", "android", 111.0, False)
        self.analyse()
        self.assertEqual(self.rows("SELECT track_pos_kind, takeoff_record_id, landing_record_id FROM flight_session"),
                         [("gnss", None, None)])

    def test_the_point_is_the_track_record_nearest_to_the_transition_within_a_second(self):
        c = self.common
        run = c.run("run-android")
        gps = lambda name, utc_s: c.sample(run, c.record(run, name, "android"), utc_s, role="Gps", lat=37.0, lon=127.0)  # noqa: E731
        self.state(run, "st0", "android", 99.0, False)
        self.state(run, "st1", "android", 100.0, True)       # takeoff at 100.0
        gps("after", 100.3)                                  # the only record near it comes after it
        gps("later", 100.9)
        gps("early", 119.0)                                  # 1.0 s before the landing: still taken
        self.state(run, "st2", "android", 119.5, True)
        self.state(run, "st3", "android", 120.0, False)      # landing at 120.0
        gps("late", 121.2)                                   # 1.2 s after it: too far, and farther than early
        self.analyse()
        ids = self.record_ids()
        self.assertEqual(self.rows("SELECT takeoff_record_id, landing_record_id FROM flight_session"),
                         [(ids["after"], ids["early"])])

    def test_a_local_position_is_not_drawn(self):
        c = self.common
        run = c.run("run-aircraft")
        new = lambda name: c.record(run, name, "aircraft")  # noqa: E731
        c.sample(run, new("v1"), 10.0, key="V", x=0.0, y=0.0, height=0.0, height_ref="local")
        c.sample(run, new("v2"), 11.0, key="V", x=1.0, y=2.0, height=1.5, height_ref="local")
        c.sample(run, new("v3"), 12.0, key="V", x=0.5, y=-1.0, frame="NEU2")

        self.analyse()

        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE pos_kind = 'vio' AND pos_status = 'valid'"),
                         [(3,)])                                              # usable positions, but local ones
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE segment_no IS NOT NULL"), [(0,)])
        self.assertEqual(self.rows("SELECT track_pos_kind, lon_scale, bounds FROM flight_session"), [(None, None, None)])

    def test_the_height_axis_takes_heights_of_one_reference(self):
        c = self.common
        run = c.run("run-ios")
        for n, (height, ref) in enumerate([(2.0, "takeoff_relative"), (4.0, "takeoff_relative"), (3.0, "takeoff_relative"),
                                            (120.0, "msl"), (130.0, "msl"), (50.0, "weird")]):
            c.sample(run, c.record(run, f"g{n}", "ios"), 10.0 + n, key="K", role="Gps", lat=37.0, lon=127.0 + n * 1e-4,
                     height=height, height_ref=ref)
        self.analyse()
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual((bounds["height_ref"], bounds["alt_m"], bounds["axis_m"]["alt"]), ("relative", [2.0, 4.0], 2.0))
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE segment_no IS NOT NULL"), [(6,)])

    def test_relative_heights_of_two_origins_are_not_one_scale(self):
        # issue #87: two relative height bases (first valid fixes 0.9 m apart) were mixed into one height range
        c = self.common
        run = c.run("run-ios")
        for n, (height, origin) in enumerate([(0.0, "takeoff"), (1.0, "takeoff"), (2.0, "takeoff"),
                                              (10.0, "second"), (11.0, "second")]):
            c.sample(run, c.record(run, f"g{n}", "ios"), 10.0 + n, key="K", role="Gps", lat=37.0, lon=127.0 + n * 1e-4,
                     height=height, height_ref="takeoff_relative", origin=origin)
        self.analyse()
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual((bounds["height_ref"], bounds["alt_m"], bounds["height_basis"], bounds["heights_left_out"]),
                         ("relative", [0.0, 2.0], {"common_run_id": "run-ios", "basis_id": "run-ios.height.takeoff"}, 2))
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE alt_m IS NOT NULL"), [(5,)])  # all kept

    def test_equal_height_references_are_chosen_by_name(self):
        c = self.common
        run = c.run("run-ios")
        for n, (height, ref) in enumerate([(120.0, "msl"), (2.0, "takeoff_relative")]):
            c.sample(run, c.record(run, f"g{n}", "ios"), 10.0 + n, key="K", role="Gps", lat=37.0, lon=127.0,
                     height=height, height_ref=ref)
        self.analyse()
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual((bounds["height_ref"], bounds["alt_m"]), ("msl", [120.0, 120.0]))

    def test_the_axis_lengths_follow_the_mean_latitude(self):
        c = self.common
        run = c.run("run-ios")
        points = [(37.0, 127.0), (37.01, 127.02), (37.005, 127.01)]
        for n, (lat, lon) in enumerate(points):
            c.sample(run, c.record(run, f"g{n}", "ios"), 10.0 + n, key="K", role="Gps", lat=lat, lon=lon)
        self.analyse()
        lon_scale, bounds = self.rows("SELECT lon_scale, bounds FROM flight_session")[0]
        bounds = json.loads(bounds)
        theta = math.radians(sum(lat for lat, _ in points) / len(points))
        per_degree = math.pi * 6_371_000 / 180                               # C = pi R / 180
        self.assertAlmostEqual(lon_scale, math.cos(theta), places=12)
        self.assertAlmostEqual(bounds["axis_m"]["lon"], 0.02 * per_degree * math.cos(theta), places=6)
        self.assertAlmostEqual(bounds["axis_m"]["lat"], 0.01 * per_degree, places=6)
        self.assertIsNone(bounds["axis_m"]["alt"])
        self.assertIsNone(bounds["height_ref"])
        # 2D: height / width = (latitude range / longitude range) / cos(theta)
        self.assertAlmostEqual(bounds["axis_m"]["lat"] / bounds["axis_m"]["lon"], (0.01 / 0.02) / math.cos(theta),
                               places=9)

    def test_a_session_without_a_usable_position_has_no_track(self):
        c = self.common
        run = c.run("run-aircraft")
        c.sample(run, c.record(run, "v1", "aircraft"), 10.0, key="V", lat=0.0, lon=0.0)
        c.sample(run, c.record(run, "v2", "aircraft"), 11.0, key="V", height=3.0, height_ref="takeoff_relative")
        self.analyse()
        self.assertEqual(self.rows("SELECT track_pos_kind, lon_scale, bounds FROM flight_session"), [(None, None, None)])
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE segment_no IS NOT NULL"), [(0,)])


class RelativeClockTest(EngineCase):
    """Seconds on a relative clock: kept apart from UTC and compared only on one clock stretch."""

    def rel(self, run, name, seconds, *, platform="aircraft", input_ref=INPUT_A, file_ref=FILE_1, clock=None,
            lat=None, key=None, on_ground=None, utc_s=None):
        """A record with seconds on a relative clock, optionally a GNSS fix, an on_ground value and a UTC time on
        another row of the record (a correspondence sample)."""
        c = self.common
        c.record(run, name, platform, input_ref=input_ref, file_ref=file_ref)
        c.sample(run, name, role="Gps" if lat is not None else "State", lat=lat, lon=None if lat is None else 127.0,
                 key=key, elapsed=("boot_elapsed_s", seconds), clock=clock)
        if utc_s is not None:
            c.sample(run, name, utc_s, occurrence=1, role="Clock")
        if on_ground is not None:
            c.behavior(run, name, on_ground=on_ground)

    def test_a_track_on_a_relative_clock_breaks_where_the_clock_resets(self):
        run = self.common.run("run-aircraft")
        for name, seconds, lat, ground in (("r0", 1.0, 37.0, 1), ("r1", 2.0, 37.001, 0), ("r2", 3.0, 37.002, 0),
                                           ("r3", 0.5, 37.003, 0), ("r4", 1.5, 37.004, 0), ("r5", 2.5, 37.005, 1)):
            self.rel(run, name, seconds, lat=lat, on_ground=ground)

        summary = self.analyse()

        ids = self.record_ids()
        self.assertEqual(self.rows("SELECT count(utc_s), count(end_utc_s), count(rel_s) FROM norm_record"), [(0, 0, 6)])
        self.assertEqual(summary.time_relative, 6)
        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY record_id"),
                         [("r1", 0, None), ("r2", 0, None), ("r3", 1, "reset"), ("r4", 1, None), ("r5", 1, None)])
        kind, takeoff, landing, start, end, bounds, clock, duration = self.rows(
            "SELECT track_pos_kind, takeoff_record_id, landing_record_id, start_utc_s, end_utc_s, bounds, rel_clock, "
            "duration_s FROM flight_session")[0]
        # takeoff and landing are found on the stretch of their own record: r1 on the first, r5 after the reset
        self.assertEqual((kind, takeoff, landing, start, end), ("gnss", ids["r1"], ids["r5"], None, None))
        base = json.loads(bounds)["relative_clock"]
        self.assertTrue(base.startswith(INPUT_A.hex()) and base.endswith("|boot_elapsed_s"), base)
        # the session crosses the reset, so it has no span on one stretch and no duration
        self.assertEqual((clock, duration), (None, None))
        clocks = dict(self.rows("SELECT source_record_id, rel_clock FROM norm_record"))
        self.assertEqual({clocks[name] for name in ("r0", "r1", "r2")}, {f"{base}#0"})
        self.assertEqual({clocks[name] for name in ("r3", "r4", "r5")}, {f"{base}#{FILE_1.hex()}:1"})
        self.assertEqual(summary.track_points, 5)

    def test_a_fix_without_a_height_takes_the_height_record_nearest_on_its_clock_stretch(self):
        # issue #148: an aircraft writes its fixes and its heights in two kinds of records of one boot counter
        c = self.common
        run = c.run("run-aircraft")

        def height(name, seconds, value, clock=None):
            c.sample(run, c.record(run, name, "aircraft"), role="Alt", height=value, height_ref="takeoff_relative",
                     key="K", elapsed=("boot_elapsed_s", seconds), clock=clock)

        height("h0", 1.0, 10.0)
        self.rel(run, "p0", 1.0, lat=37.0, key="K")             # the same second
        height("h1", 1.9, 12.0)
        self.rel(run, "p1", 2.0, lat=37.001, key="K")           # h0, h1 and h2 are within 1 s: h1 is the nearest
        height("h2", 2.4, 13.0)
        self.rel(run, "p2", 3.0, lat=37.002, key="K")           # 0.6 s after h2
        self.rel(run, "p3", 4.5, lat=37.003, key="K")           # 2.1 s after h2: not filled with the last value
        height("other", 4.5, 99.0, clock="BOOTB")               # the same second of another counter
        self.rel(run, "p4", 0.5, lat=37.004, key="K")           # the counter was reset: h0 is on the stretch before
        height("h3", 2.0, 1.0)
        self.rel(run, "p5", 2.0, lat=37.005, key="K")

        self.analyse()

        ids = self.record_ids()
        basis = "run-aircraft.height.takeoff"
        self.assertEqual(self.rows("SELECT source_record_id, alt_m, height_ref, height_basis_ref, alt_record_id, break_before "
                                   "FROM norm_record WHERE segment_no IS NOT NULL ORDER BY record_id"), [
            ("p0", 10.0, "relative", basis, ids["h0"], None), ("p1", 12.0, "relative", basis, ids["h1"], None),
            ("p2", 13.0, "relative", basis, ids["h2"], None), ("p3", None, None, None, None, None),
            ("p4", None, None, None, None, "reset"), ("p5", 1.0, "relative", basis, ids["h3"], None)])
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session WHERE track_pos_kind = 'gnss'")[0][0])
        join = bounds.pop("height_join")
        self.assertAlmostEqual(join.pop("max_apart_s"), 0.6, places=9)
        self.assertEqual(join, {"joined": 4, "window_s": 1.0, "not_joined": {"no_record": 2}})
        self.assertEqual((bounds["alt_m"], bounds["height_ref"], bounds["height_basis"], bounds["heights_left_out"]),
                         ([1.0, 13.0], "relative", {"common_run_id": "run-aircraft", "basis_id": basis}, 0))
        self.assertEqual(bounds["axis_m"]["alt"], 12.0)
        # the height records keep their own rows: no coordinate, no track segment
        self.assertEqual(self.rows("SELECT count(*), count(lat), count(segment_no), count(alt_record_id) FROM norm_record "
                                   "WHERE source_record_id IN ('h0', 'h1', 'h2', 'h3', 'other')"), [(5, 0, 0, 0)])
        from cerberus_engine.analysis.trace import Tracer
        with Tracer(self.analysis, c.path, []) as tracer:       # the trace of a point reaches its height record
            self.assertEqual(tracer.records_of("norm_record", ids["p1"]),
                             [("record", ids["p1"]), ("height_record", ids["h1"])])
            self.assertEqual(tracer.records_of("norm_record", ids["p3"]), [("record", ids["p3"])])

    def test_the_same_seconds_and_place_after_a_reset_are_no_copy(self):
        # issue #158: a copy has the clock stretch of its measurement
        run = self.common.run("run-aircraft")
        for name, seconds, lat in (("r0", 1.0, 37.0), ("r1", 2.0, 37.001), ("r2", 1.0, 37.0), ("r2-copy", 1.0, 37.0)):
            self.rel(run, name, seconds, lat=lat, key="K")
        self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, segment_no, break_before FROM norm_record "
                                   "WHERE segment_no IS NOT NULL ORDER BY record_id"),
                         [("r0", 0, None), ("r1", 0, None), ("r2", 1, "reset"), ("r2-copy", 1, None)])
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session WHERE track_pos_kind = 'gnss'")[0][0])
        self.assertEqual(bounds["summary"]["copies"], 1)

    def test_equal_streams_of_evidence_registered_again_draw_the_same_track(self):
        # issue #129: the same two logs under other input and file ids. The relative clock names carry the ids and
        # sort the other way round in the second input; the track is still drawn from the same points.
        c = self.common
        for input_ref, parse_run, files in ((INPUT_A, 1, (FILE_1, FILE_2)), (INPUT_B, 2, (FILE_4, FILE_3))):
            run = c.run(f"run-{parse_run}", input_ref=input_ref, parse_run=parse_run)
            for file_ref, lat in zip(files, (37.0, 38.0)):
                for n in range(4):
                    self.rel(run, f"{parse_run}-{lat}-{n}", 1.0 + n, input_ref=input_ref, file_ref=file_ref, key="K",
                             lat=lat + n * 0.001)
        self.analyse()
        bounds = [json.loads(row[0]) for row in self.rows("SELECT bounds FROM flight_session ORDER BY session_id")]
        self.assertEqual([[round(lat, 6) for lat in b["lat"]] for b in bounds], [[37.0, 37.003]] * 2)
        self.assertEqual([b["relative_clock"].split("|")[2] for b in bounds], [FILE_1.hex(), FILE_4.hex()])
        self.assertEqual([[stream["records"] for stream in b["other_streams"]] for b in bounds], [[4], [4]])

    def test_equal_seconds_of_two_files_or_two_inputs_are_one_clock_only_where_common_names_one(self):
        c = self.common
        one = c.run("run-one")
        two = c.run("run-two", input_ref=INPUT_B, parse_run=2)
        for file_ref, key, lat in ((FILE_1, "F1", 37.0), (FILE_2, "F2", 38.0)):
            for n in range(4):
                self.rel(one, f"{key}-{n}", 1.0 + n, file_ref=file_ref, key=key, lat=lat + n * 0.001)
        for n in range(4):
            self.rel(two, f"B-{n}", 1.0 + n, input_ref=INPUT_B, key="F1", lat=39.0 + n * 0.001)
        # clock.id names one clock in two files of one input: their seconds compare and the key groups overlap
        for file_ref, key, seconds in ((FILE_3, "G3", (10.0, 12.0)), (FILE_4, "G4", (11.0, 13.0))):
            for n, value in enumerate(seconds):
                self.rel(one, f"{key}-{n}", value, file_ref=file_ref, key=key, clock="BOOTA", lat=36.0 + n * 0.001)

        summary = self.analyse()

        sessions = self.rows("SELECT session_id, group_key, rel_clock, rel_start_s, rel_end_s, duration_s, start_utc_s "
                             "FROM flight_session")
        self.assertEqual(len(sessions), 4)
        by_clock = {row[2]: row for row in sessions}
        self.assertEqual(len(by_clock), 4)                      # F1, F2 and B's F1 are three clocks
        shared = f"{INPUT_A.hex()}|clock|boot-1|boot_elapsed_s#0"
        self.assertEqual(by_clock[shared][1:], (None, shared, 10.0, 13.0, 3.0, None))
        for session_id, key, clock, low, high, duration, start in sessions:
            if clock != shared:
                self.assertEqual((low, high, duration, start), (1.0, 4.0, 3.0, None))
            self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE session_id = ?", session_id), [(4,)])
        self.assertEqual(summary.track_points, 16)
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE break_before IS NOT NULL"), [(0,)])

    def test_a_key_group_and_the_runs_of_its_file_are_one_session_without_utc(self):
        run = self.common.run("run-aircraft")
        for name, seconds, ground in (("k0", 1.0, 1), ("k1", 2.0, 0), ("k2", 3.0, 0), ("k3", 4.0, 1)):
            self.rel(run, name, seconds, key="BOX1", on_ground=ground)
        self.common.sample(run, self.common.record(run, "k4", "aircraft"), key="BOX1")      # no time at all

        self.analyse()

        rows = self.rows("SELECT session_id, group_key, rel_start_s, rel_end_s, duration_s, boundary FROM flight_session")
        self.assertEqual([row[1:5] for row in rows], [("BOX1", 1.0, 4.0, 3.0)])
        self.assertEqual([b["kind"] for b in json.loads(rows[0][5])], ["key_start", "takeoff", "landing", "key_end"])
        self.assertEqual(set(self.members().values()), {rows[0][0]})

    def test_a_key_group_on_another_counter_joins_the_runs_of_its_file_by_source_order(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, seconds, ground in (("s0", 1.0, 1), ("s1", 2.0, 0), ("s2", 3.0, 0), ("s3", 4.0, 1)):
            self.rel(run, name, seconds, on_ground=ground)                                  # the boot counter
            c.record(run, f"k{name}", "aircraft")
            c.sample(run, f"k{name}", key="BOX1", elapsed=("log_elapsed_s", 100.0 + seconds))  # another counter

        self.analyse()

        # one session; its pieces lie on two clocks, so it has no span on one clock and no duration
        self.assertEqual(self.rows("SELECT group_key, rel_clock, rel_start_s, duration_s FROM flight_session"),
                         [("BOX1", None, None, None)])

    def test_a_record_is_placed_by_its_seconds_on_the_clock_of_a_session(self):
        run = self.common.run("run-aircraft")
        for n, seconds in enumerate((1.0, 4.0)):
            self.rel(run, f"k{n}", seconds, key="K", clock="BOOTA")
        self.rel(run, "in", 2.5, file_ref=FILE_2, clock="BOOTA")           # clock.id: the same clock in another file
        self.rel(run, "out", 5.0, file_ref=FILE_2, clock="BOOTA")
        self.rel(run, "other", 2.5, file_ref=FILE_3, clock="BOOTB")        # the same seconds on another clock
        self.analyse()
        session = self.rows("SELECT session_id FROM flight_session")[0][0]
        self.assertEqual(self.members(), {"k0": session, "k1": session, "in": session, "out": None, "other": None})

    def test_a_record_with_two_relative_values_gets_none(self):
        c = self.common
        run = c.run("run-aircraft")
        self.rel(run, "one", 1.0)
        c.record(run, "two_clocks", "aircraft")
        c.sample(run, "two_clocks", elapsed=("boot_elapsed_s", 2.0), clock="BOOTA")
        c.sample(run, "two_clocks", occurrence=1, elapsed=("boot_elapsed_s", 2.0), clock="BOOTB")
        c.record(run, "two_columns", "aircraft")                           # a row does not say which one its basis reads
        c.sample(run, "two_columns", elapsed=(("boot_elapsed_s", 2.0), ("log_elapsed_s", 3.0)))
        self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, rel_s FROM norm_record ORDER BY record_id"),
                         [("one", 1.0), ("two_clocks", None), ("two_columns", None)])

    def test_a_key_group_over_two_clocks_has_no_span(self):
        run = self.common.run("run-aircraft")
        for file_ref in (FILE_1, FILE_2):
            for seconds in (1.0, 2.0):
                self.rel(run, f"{file_ref.hex()[:2]}-{seconds}", seconds, file_ref=file_ref, key="M")
        self.analyse()
        self.assertEqual(self.rows("SELECT group_key, rel_clock, rel_start_s, rel_end_s, duration_s FROM flight_session"),
                         [("M", None, None, None, None)])

    def test_control_input_on_a_relative_clock_is_no_fact_of_a_utc_execution(self):
        # issue #85: a UTC execution span and control input with seconds alone stopped the run with a TypeError
        c = self.common
        run = c.run("run-android")
        for name, utc_s in (("s0", 100.0), ("s1", 110.0)):
            c.record(run, name, "android")
            c.sample(run, name, utc_s, key="F", lat=37.0, lon=127.0)
        c.record(run, "fly", "android")
        c.control(run, "fly", 102.0, event_role="action", action="TAKEOFF")
        self.rel(run, "rc", 5.0, platform="android")
        c.control(run, "rc", event_role="control_input", role="Rc", stick=(1.0, 0.0, 0.0, 0.0))
        self.analyse()
        facts = json.loads(self.rows("SELECT confirmed_facts FROM action")[0][0])
        self.assertNotIn("control_input", facts)
        self.assertEqual(json.loads(self.rows("SELECT value FROM event WHERE event_type = 'control_input'")[0][0])
                         ["until_rel_s"], 5.0)

    def test_states_and_control_input_follow_one_relative_clock(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, seconds, value in (("m0", 1.0, "A"), ("m1", 2.0, "A"), ("m2", 3.0, "B"), ("m3", 9.0, "B")):
            self.rel(run, name, seconds)
            c.behavior(run, name, flight_mode=value)
        self.rel(run, "o0", 2.5, file_ref=FILE_2)               # the same counter name in another file: another clock
        c.behavior(run, "o0", flight_mode="B")
        for name, seconds in (("rc0", 10.0), ("rc1", 11.0), ("rc2", 12.0), ("rc3", 30.0)):
            self.rel(run, name, seconds, file_ref=FILE_3)
            c.control(run, name, event_role="control_input", role="Rc", stick=(1.0, 0.0, 0.0, 0.0))

        self.analyse()

        ids = self.record_ids()
        events = {name: (kind, value, prev) for name, kind, value, prev in self.rows(
            """SELECT n.source_record_id, e.event_type, e.value, p.source_record_id FROM event e
               JOIN norm_record n ON n.record_id = e.record_id LEFT JOIN norm_record p ON p.record_id = e.prev_record_id""")}
        self.assertEqual({name: events[name] for name in ("m0", "m2", "m3", "o0")},
                         {"m0": ("state_change", "A", None), "m2": ("state_change", "B", "m1"),
                          "m3": ("state_change", "B", None), "o0": ("state_change", "B", None)})
        self.assertEqual(json.loads(events["rc0"][1]),
                         {"records": 3, "until_record_id": ids["rc2"], "until_utc_s": None, "until_rel_s": 12.0})
        self.assertEqual(json.loads(events["rc3"][1]),
                         {"records": 1, "until_record_id": ids["rc3"], "until_utc_s": None, "until_rel_s": 30.0})
        self.assertEqual(sorted(events), ["m0", "m2", "m3", "o0", "rc0", "rc3"])

    def pair(self, *, samples=((0.5, 1000.5), (20.0, 1020.0)), device_lat=37.0, plugin=PLUGIN, reverse=False,
             passes=(0.0,), twin=False, ground=True, second_log=False):
        """An aircraft flight on a relative clock, correspondence samples of that clock and a phone flight in UTC
        along the same path 1000 s after the aircraft's seconds. reverse flies the phone's path the other way,
        passes starts the aircraft's path again at each of these seconds, twin adds a second aircraft input that
        flies the path on its own clock. ground=False writes no on_ground, so the passes are one session."""
        c = self.common
        aircraft = c.run("run-aircraft", plugin=plugin)
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2, plugin=plugin)
        first, *rest = samples or ((None, None),)
        if first[0] is not None:
            self.rel(aircraft, "c0", first[0], utc_s=first[1])
        for start in passes:
            for n in range(14):
                self.rel(aircraft, f"g{start:g}-{n}" if start else f"g{n}", start + 1.0 + n, lat=37.0 + n * 0.0001,
                         on_ground=(1 if n in (0, 13) else 0) if ground else None, key="BOX")
        for n, (seconds, utc_s) in enumerate(rest, 1):
            self.rel(aircraft, f"c{n}", seconds, utc_s=utc_s)
        if twin:                    # twin=True: the same fixes; a number: that many metres east
            other = c.run("run-aircraft-2", input_ref=INPUT_C, parse_run=3, plugin=plugin)
            east = 0.0 if twin is True else twin / (111_320.0 * 0.7986)
            for n in range(14):
                self.rel(other, f"t{n}", 1501.0 + n, input_ref=INPUT_C, lat=37.0 + n * 0.0001,
                         on_ground=1 if n in (0, 13) else 0, key="BOX2")
                self.common.db.execute("UPDATE time_position SET longitude_deg = ? WHERE source_record_id = ?",
                                       (127.0 + east, f"t{n}"))
        for n in range(14):
            c.record(phone, f"p{n}", "android", input_ref=INPUT_B)
            step = 13 - n if reverse else n
            c.sample(phone, f"p{n}", 1001.0 + n, role="Gps", lat=device_lat + step * 0.0001, lon=127.0, key="UUID")
            c.behavior(phone, f"p{n}", on_ground=1 if n in (0, 13) else 0)
        if second_log:              # a second log of the same flight on another device input: the same fixes
            log = c.run("run-ios", input_ref=INPUT_D, parse_run=4, plugin=plugin)
            for n in range(14):
                c.record(log, f"q{n}", "ios", input_ref=INPUT_D)
                c.sample(log, f"q{n}", 1001.0 + n, role="Gps", lat=device_lat + n * 0.0001, lon=127.0, key="LOG")
        self.analyse()
        return self.rows("SELECT state, offset_s, matched, mismatched, time_relation FROM session_link ORDER BY link_id")

    def test_a_confirmed_time_relation_lets_a_relative_session_link_and_keeps_its_utc_empty(self):
        ids_links = self.pair()
        ids = self.record_ids()
        self.assertEqual(len(ids_links), 1)
        state, offset, matched, mismatched, relation = ids_links[0]
        self.assertEqual((state, offset, json.loads(mismatched)), ("linked", None, {}))
        matched = json.loads(matched)
        self.assertEqual(matched["time_range"], {"overlap_s": 13.0})     # key groups g0..g13 and p0..p13
        self.assertEqual(matched["boundary_order"]["diff_s"], {"takeoff": 0.0, "landing": 0.0})
        self.assertEqual(matched["position"]["median_m"], 0.0)
        relation = json.loads(relation)
        self.assertEqual(list(relation), ["aircraft"])                   # samples relate it: no track relation
        self.assertEqual({k: v for k, v in relation["aircraft"].items() if k != "clock"},
                         {"status": "confirmed", "method": "samples", "utc_minus_rel_s": 1000.0,
                          "records": [ids["c0"], ids["c1"]], "rel_range_s": [0.5, 20.0], "residual_max_s": 0.0,
                          "tolerance_s": 1.0})
        self.assertEqual(self.rows("SELECT source_type, acquisition, start_utc_s, rel_start_s FROM flight_session "
                                   "ORDER BY source_type"), [("aircraft", "both", None, 1.0), ("android", "both", 1001.0, None)])
        from cerberus_engine.analysis.trace import Tracer
        with Tracer(self.analysis, self.common.path, []) as tracer:     # the samples the relation rests on (#94)
            self.assertEqual([r for r in tracer.records_of("session_link", 1) if r[0].endswith("_clock_sample")],
                             [("aircraft_clock_sample", ids["c0"]), ("aircraft_clock_sample", ids["c1"])])

    def test_the_trace_of_a_track_relation_reaches_the_records_it_rests_on(self):
        # issue #94: a link related on its tracks kept no record_id, so its trace was empty
        from cerberus_engine.analysis.trace import Tracer
        computed = []
        original = links.track_relation

        def capture(*args, **kwargs):
            result = original(*args, **kwargs)
            if result[0] is not None:
                computed.extend(result[0].records)
            return result

        with mock.patch.object(links, "track_relation", capture):
            self.pair(samples=((0.5, 1000.5),))         # one clock sample: no relation of samples, a track relation
        ids = {record_id: name for name, record_id in self.record_ids().items()}
        link_id, offset_records = self.rows("SELECT link_id, offset_records FROM session_link")[0]
        self.assertIsNone(offset_records)               # no UTC offset is made
        with Tracer(self.analysis, self.common.path, []) as tracer:
            traced = tracer.trace_row("session_link", link_id)["records"]
        expected = [(role, record_id) for pair in computed for role, record_id in zip(("track_aircraft", "track_device"), pair)]
        self.assertEqual([(r["role"], r["analysis"]["record_id"]) for r in traced if r["role"].startswith("track_")], expected)
        self.assertEqual(len(computed), 13)
        self.assertTrue(all(ids[a].startswith("g") and ids[d].startswith("p") for a, d in computed))
        self.assertTrue(all(r["common"] is not None for r in traced))

    def test_relative_time_only_the_tracks_relate_the_clocks_and_the_pair_links(self):
        links_ = self.pair(samples=())
        self.assertEqual(len(links_), 1)
        state, offset, matched, mismatched, relation = links_[0]
        self.assertEqual((state, offset, json.loads(mismatched)), ("linked", None, {}))
        matched = json.loads(matched)
        self.assertEqual(matched["time_range"], {"overlap_s": 13.0})     # on the phone's UTC, the aircraft moved
        self.assertEqual(matched["boundary_order"]["diff_s"], {"takeoff": 0.0, "landing": 0.0})
        self.assertEqual((matched["position"]["median_m"], "position_area" in matched), (0.0, False))
        relation = json.loads(relation)
        self.assertEqual((relation["aircraft"]["status"], relation["aircraft"]["samples"]), ("unconfirmed", None))
        track = relation["track"]
        self.assertEqual((track["status"], track["method"], track["device_clock"], track["aircraft_minus_device_s"],
                          track["median_m"], track["pairs"]), ("confirmed", "track", "utc", -1000.0, 0.0, 13))
        self.assertTrue(track["aircraft_clock"].endswith("|boot_elapsed_s#0"))
        # no UTC is made for the aircraft session
        self.assertEqual(self.rows("SELECT source_type, acquisition, start_utc_s FROM flight_session ORDER BY 1"),
                         [("aircraft", "both", None), ("android", "both", 1001.0)])
        acquisition = json.loads(self.rows("SELECT acquisition FROM analysis_run")[0][0])[PLUGIN]
        self.assertEqual((acquisition["time"], acquisition["unavailable"]),
                         ({"aircraft": "relative", "android": "utc"},
                          {"clock_offset": "relative_time_only", "action_timing": "relative_time_only"}))
        self.assertEqual(acquisition["time_records"]["aircraft"], {"utc": 0, "relative": 14, "none": 0})

    def test_samples_that_disagree_give_no_relation_and_the_tracks_still_relate(self):
        links_ = self.pair(samples=((0.5, 1000.5), (20.0, 1030.0)))
        state, _, _, _, relation = links_[0]
        relation = json.loads(relation)
        self.assertEqual((state, relation["aircraft"]["samples"], relation["track"]["status"]),
                         ("linked", {"samples": 2, "spread_s": 10.0}, "confirmed"))

    def test_one_sample_gives_no_relation(self):
        state, _, _, _, relation = self.pair(samples=((0.5, 1000.5),))[0]
        self.assertEqual(json.loads(relation)["aircraft"]["samples"], {"samples": 1, "spread_s": 0.0})

    def test_tracks_that_do_not_fit_leave_the_pair_pending(self):
        state, offset, matched, _, relation = self.pair(samples=(), reverse=True)[0]
        self.assertEqual((state, offset), ("pending", None))
        self.assertEqual(json.loads(matched), {"position_area": {"near_fixes": 14, "device_fixes": 14, "within_m": 50.0}})
        self.assertEqual(json.loads(relation)["track"], {"status": "unconfirmed", "method": "track", "reason": "no_fit"})

    def test_a_path_flown_twice_gives_two_fits_and_no_relation(self):
        state, _, _, _, relation = self.pair(samples=(), passes=(0.0, 100.0), ground=False)[0]   # one key group
        self.assertEqual((state, json.loads(relation)["track"]["reason"]), ("pending", "ambiguous"))

    def test_two_aircraft_sessions_that_fit_one_phone_flight_stay_pending(self):
        links_ = self.pair(samples=(), twin=True)
        self.assertEqual([(state, json.loads(relation)["track"]["status"]) for state, _, _, _, relation in links_],
                         [("pending", "confirmed"), ("pending", "confirmed")])
        self.assertEqual(self.rows("SELECT candidate_count FROM session_link"), [(2,), (2,)])

    def test_an_aircraft_that_fits_far_worse_is_no_rival(self):
        links_ = self.pair(samples=(), twin=0.5)                # the second aircraft flies half a metre east
        self.assertEqual([(state, json.loads(relation)["track"]["median_m"]) for state, _, _, _, relation in links_],
                         [("linked", 0.0), ("pending", 0.5)])

    def test_two_logs_of_one_recording_that_both_fit_the_track_are_no_rivals(self):
        # issue #185: each link names the other log as a second record of one recording
        links_ = self.pair(samples=(), second_log=True)
        self.assertEqual([state for state, *_ in links_], ["linked", "linked"])
        readings = [[(c["shared"], c["reading"], c["track_median_m"]) for c in json.loads(matched)["candidates"]]
                    for _, _, matched, _, _ in links_]
        self.assertEqual(readings, [[("aircraft", "same_recording", 0.0)], [("aircraft", "same_recording", 0.0)]])

    def test_a_pair_apart_in_space_without_a_relation_is_not_a_candidate(self):
        self.assertEqual(self.pair(samples=(), device_lat=38.0), [])

    def test_a_session_across_a_reset_is_related_on_the_stretch_with_most_fixes(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        for n in range(14):
            self.rel(aircraft, f"g{n}", 1.0 + n, lat=37.0 + n * 0.0001, key="BOX")
        for n in range(6):                  # after a reset, far away: another stretch of the clock
            self.rel(aircraft, f"r{n}", 0.5 + n, lat=37.05 + n * 0.0001, key="BOX")
        for n in range(14):
            c.record(phone, f"p{n}", "android", input_ref=INPUT_B)
            c.sample(phone, f"p{n}", 1001.0 + n, role="Gps", lat=37.0 + n * 0.0001, lon=127.0, key="UUID")
        self.analyse()
        self.assertEqual(self.rows("SELECT rel_clock FROM flight_session WHERE source_type = 'aircraft'"), [(None,)])
        state, matched, relation = self.rows("SELECT state, matched, time_relation FROM session_link")[0]
        track = json.loads(relation)["track"]
        self.assertEqual((state, track["aircraft_minus_device_s"], track["pairs"]), ("linked", -1000.0, 13))
        self.assertTrue(track["aircraft_clock"].endswith("#0"))
        # the aircraft session has no span on one stretch: its track's times on the stretch give the overlap
        self.assertEqual(json.loads(matched)["time_range"], {"overlap_s": 13.0})

    def test_the_result_does_not_depend_on_the_plugin_name(self):
        first = self.pair(samples=())
        self.common.close()
        self.setUp()                                            # a new COMMON DB in a new folder
        second = self.pair(samples=(), plugin="another_maker_x1")
        strip = lambda rows: [(s, o, m, x, json.loads(r)["track"]["aircraft_minus_device_s"])  # noqa: E731
                              for s, o, m, x, r in rows]
        self.assertEqual(strip(first), strip(second))
        self.assertEqual(first[0][0], "linked")


class MissingValueTest(EngineCase):
    """What the engine does when a COMMON value is missing, partial or in a form it does not read (spec 11.11)."""

    def motor(self, run, name, platform, utc_s, value, *, key=None, input_ref=INPUT_A):
        c = self.common
        c.sample(run, c.record(run, name, platform, input_ref=input_ref), utc_s, key=key)
        c.behavior(run, name, motor_state=value)

    def test_a_common_db_without_a_readable_run_gives_an_empty_finished_run(self):
        summary = self.analyse()                                                # no run at all
        self.assertEqual((summary.status, summary.common_runs, summary.records, summary.sessions), ("done", 0, 0, {}))
        c = self.common
        failed = c.run("run-failed", status="FAILED")
        c.sample(failed, c.record(failed, "f1", "ios"), 10.0, key="K")
        summary = self.analyse()
        self.assertEqual((summary.status, summary.records, summary.acquisition), ("done", 0, {}))
        self.assertEqual(self.rows("SELECT scope FROM analysis_run WHERE analysis_run_id = ?", summary.analysis_run_id),
                         [('{"common_runs":[],"inputs":[]}',)])

    def test_records_without_a_platform_form_sessions_that_are_not_linked(self):
        c = self.common
        unknown = c.run("run-unknown")
        aircraft = c.run("run-aircraft", input_ref=INPUT_B, parse_run=2)
        c.sample(unknown, c.record(unknown, "u1", None), 10.0, key="K", lat=37.0, lon=127.0)
        c.sample(unknown, c.record(unknown, "u2", None), 20.0, key="K", lat=37.0, lon=127.0)
        c.sample(aircraft, c.record(aircraft, "a1", "aircraft", input_ref=INPUT_B), 10.0, key="K")
        c.sample(aircraft, c.record(aircraft, "a2", "aircraft", input_ref=INPUT_B), 20.0, key="K")
        summary = self.analyse()
        self.assertEqual(self.rows("SELECT source_type, acquisition, group_key, track_pos_kind FROM flight_session "
                                   "ORDER BY source_type IS NULL"),
                         [("aircraft", "aircraft_only", "K", None), (None, None, "K", "gnss")])
        self.assertEqual(self.rows("SELECT count(*) FROM session_link"), [(0,)])
        self.assertEqual(summary.sessions, {"aircraft": 1, "unconfirmed": 1})

    def test_a_record_with_two_session_keys_is_placed_by_its_time(self):
        c = self.common
        run = c.run("run-ios")
        c.sample(run, c.record(run, "k1", "ios"), 10.0, key="A")
        c.sample(run, c.record(run, "k2", "ios"), 20.0, key="A")
        two = c.record(run, "two", "ios")
        c.sample(run, two, 15.0, key="A")
        c.behavior(run, two, key="B")                                          # a second key on the same record
        c.sample(run, c.record(run, "out", "ios"), 30.0)
        c.behavior(run, "out", key="B")                                        # B on its own
        self.analyse()
        sessions = dict(self.rows("SELECT group_key, session_id FROM flight_session"))
        self.assertEqual(self.members(), {"k1": sessions["A"], "k2": sessions["A"], "two": sessions["A"],
                                          "out": sessions["B"]})

    def test_motor_state_in_the_true_false_form_gives_motor_boundaries(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, utc_s, value in (("m0", 80.0, "0"), ("m1", 90.0, "1"), ("m2", 135.0, "1"), ("m3", 140.0, "0")):
            self.motor(run, name, "aircraft", utc_s, value)
        both = c.record(run, "both", "aircraft")
        c.sample(run, both, 100.0)
        c.behavior(run, both, occurrence=0, motor_state="1")
        c.behavior(run, both, occurrence=1, motor_state="0")                   # two values: not read
        self.analyse()
        ids = self.record_ids()
        start, end, duration, boundary, takeoff = self.rows(
            "SELECT start_utc_s, end_utc_s, duration_s, boundary, takeoff_record_id FROM flight_session")[0]
        self.assertEqual((start, end, duration, takeoff), (90.0, 140.0, 50.0, None))
        self.assertEqual(json.loads(boundary), [
            {"kind": "motor_start", "utc_s": 90.0, "record_id": ids["m1"], "prev_record_id": ids["m0"], "prev_utc_s": 80.0},
            {"kind": "motor_stop", "utc_s": 140.0, "record_id": ids["m3"], "prev_record_id": ids["m2"], "prev_utc_s": 135.0},
        ])
        self.assertEqual(self.members()["both"], self.members()["m1"])          # placed by its time

    def test_motor_and_flight_runs_of_one_flight_are_one_session(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, utc_s, value in (("m0", 80.0, "0"), ("m1", 90.0, "1"), ("m3", 140.0, "0")):
            self.motor(run, name, "aircraft", utc_s, value)
        for name, utc_s, in_air in (("g0", 95.0, False), ("g1", 100.0, True), ("g2", 129.0, True), ("g3", 130.0, False)):
            self.state(run, name, "aircraft", utc_s, in_air)
        self.analyse()
        sessions = self.rows("SELECT start_utc_s, end_utc_s, boundary FROM flight_session")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0][:2], (90.0, 140.0))
        self.assertEqual([(b["kind"], b["utc_s"]) for b in json.loads(sessions[0][2])],
                         [("motor_start", 90.0), ("takeoff", 100.0), ("landing", 130.0), ("motor_stop", 140.0)])

    def test_motor_state_with_a_code_is_not_read_for_its_run(self):
        c = self.common
        coded = c.run("run-coded")
        for name, utc_s, value in (("c0", 80.0, "0"), ("c1", 90.0, "2"), ("c2", 100.0, "1"), ("c3", 110.0, "0")):
            self.motor(coded, name, "aircraft", utc_s, value)
        summary = self.analyse()
        self.assertEqual(summary.sessions, {})                                  # no key, no state read: no session

    def test_motor_boundaries_pair_an_aircraft_and_a_device_session(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        for name, utc_s, value in (("a0", 80.0, "0"), ("a1", 90.0, "1"), ("a2", 130.0, "1"), ("a3", 140.0, "0")):
            self.motor(aircraft, name, "aircraft", utc_s, value, key="K1")
        for name, utc_s, value in (("p0", 77.0, "0"), ("p1", 87.0, "1"), ("p2", 127.0, "1"), ("p3", 137.5, "0")):
            self.motor(phone, name, "android", utc_s, value, key="K1", input_ref=INPUT_B)
        self.analyse()
        ids = self.record_ids()
        state_, offset, records, matched = self.rows("SELECT state, offset_s, offset_records, matched FROM session_link")[0]
        self.assertEqual((state_, offset), ("linked", 2.75))
        self.assertEqual(json.loads(records), [[ids["a1"], ids["p1"]], [ids["a3"], ids["p3"]]])
        self.assertEqual(json.loads(matched)["boundary_order"],
                         {"diff_s": {"motor_start": 3.0, "motor_stop": 2.5}, "spread_s": 0.5})

    def test_the_last_motor_stop_of_a_session_is_paired(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        for name, utc_s, value in (("a0", 80.0, "0"), ("a1", 90.0, "1"), ("a2", 100.0, "0"),     # two motor runs
                                   ("a3", 110.0, "1"), ("a4", 130.0, "1"), ("a5", 140.0, "0")):
            self.motor(aircraft, name, "aircraft", utc_s, value, key="K1")
        for name, utc_s, in_air in (("g0", 95.0, False), ("g1", 98.0, True), ("g2", 125.0, True), ("g3", 126.0, False)):
            self.state(aircraft, name, "aircraft", utc_s, in_air, key="K1")                 # one flight over both
        for name, utc_s, value in (("p0", 77.0, "0"), ("p1", 87.0, "1"), ("p2", 128.0, "1"), ("p3", 138.0, "0")):
            self.motor(phone, name, "android", utc_s, value, key="K1", input_ref=INPUT_B)
        self.analyse()
        ids = self.record_ids()
        state_, offset, records = self.rows("SELECT state, offset_s, offset_records FROM session_link")[0]
        self.assertEqual((state_, offset), ("linked", 2.5))
        self.assertEqual(json.loads(records), [[ids["a1"], ids["p1"]], [ids["a5"], ids["p3"]]])

    def test_the_position_check_uses_the_same_stream_as_the_track(self):
        c = self.common
        video = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        for n in range(12):                                                      # the main stream: 12 fixes
            c.sample(video, c.record(video, f"m{n}", "aircraft"), 1000.0 + n, key="V", role="Main",
                     lat=37.0 + n * 0.0001, lon=127.0)
        for n in range(5):                                                       # another stream later on
            c.sample(video, c.record(video, f"x{n}", "aircraft"), 1020.0 + n, key="V", role="Extra", lat=38.0, lon=127.0)
        for n in range(12):
            c.sample(phone, c.record(phone, f"p{n}", "android", input_ref=INPUT_B), 1000.2 + n, key="P",
                     lat=37.0 + n * 0.0001, lon=127.0, role="Gps")
        for n in range(5):
            c.sample(phone, c.record(phone, f"q{n}", "android", input_ref=INPUT_B), 1020.2 + n, key="P",
                     lat=38.0, lon=127.0, role="Gps")
        self.analyse()
        position = grounds(self.rows("SELECT matched FROM session_link")[0][0])["position"]
        self.assertEqual(position, {"pairs": 12, "median_m": 0.0})                # the Extra fixes are not compared

    def test_a_session_with_two_position_streams_draws_its_track_from_one(self):
        c = self.common
        run = c.run("run-android")
        for n in range(8):                                                       # the flight file: 8 fixes
            c.sample(run, c.record(run, f"f{n}", "android"), 100.0 + n, key="K", role="FlightFile",
                     lat=37.0 + n * 0.0001, lon=127.0)
        for n in range(5):                                                       # the app log: 5 fixes, 10 m east
            c.sample(run, c.record(run, f"a{n}", "android", file_ref=FILE_2), 100.5 + n, key="K", role="AppGps",
                     lat=37.0 + n * 0.0001, lon=127.0001)
        self.analyse()
        tracked = {name for name, segment in self.rows("SELECT source_record_id, segment_no FROM norm_record")
                   if segment is not None}
        self.assertEqual(tracked, {f"f{n}" for n in range(8)})
        bounds = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertEqual((bounds["observation_role"], bounds["other_streams"], bounds["lon"]),
                         ("FlightFile", [{"pos_kind": "gnss", "observation_role": "AppGps", "records": 5}], [127.0, 127.0]))

    def test_a_gnss_track_lists_the_local_streams_it_leaves_out(self):
        c = self.common
        run = c.run("run-ios")
        for n in range(4):                                                       # the app log: GNSS
            c.sample(run, c.record(run, f"g{n}", "ios"), 100.0 + n, key="K", role="AppGps", lat=37.0, lon=127.0)
        for n in range(6):                                                       # a camera log: local NEU
            c.sample(run, c.record(run, f"v{n}", "ios", file_ref=FILE_2), 100.2 + n, key="K", role="shot_state",
                     x=float(n), y=0.0)
        c.sample(run, c.record(run, "v-axis", "ios", file_ref=FILE_2), 106.2, key="K", role="shot_state",
                 x=9.0, frame="WGS84")                                           # axis unknown: not counted
        self.analyse()
        tracked = {name for name, segment in self.rows("SELECT source_record_id, segment_no FROM norm_record")
                   if segment is not None}
        self.assertEqual(tracked, {f"g{n}" for n in range(4)})                   # fewer, but GNSS comes first
        track_kind, bounds = self.rows("SELECT track_pos_kind, bounds FROM flight_session")[0]
        self.assertEqual((track_kind, json.loads(bounds)["other_streams"]),
                         ("gnss", [{"pos_kind": "vio", "observation_role": "shot_state", "records": 6}]))
        position = json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])
        self.assertNotIn("x_m", position)                                        # the bounds are the GNSS track's

    def test_equal_streams_are_chosen_by_name(self):
        from cerberus_engine.analysis.track import track_stream
        c = self.common
        run = c.run("run-ios")
        for role in ("B", "A", None):
            for n in range(3):
                c.sample(run, c.record(run, f"{role}{n}", "ios"), 10.0 + n, key="K", role=role, lat=37.0, lon=127.0)
        self.analyse()
        self.assertEqual(json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["other_streams"],
                         [{"pos_kind": "gnss", "observation_role": "B", "records": 3},
                          {"pos_kind": "gnss", "observation_role": None, "records": 3}])
        empty = track_stream([])
        self.assertEqual((empty.kind, empty.records, empty.others), (None, [], []))

    def test_a_track_with_one_stream_lists_no_other(self):
        c = self.common
        run = c.run("run-ios")
        for n in range(3):
            c.sample(run, c.record(run, f"g{n}", "ios"), 10.0 + n, key="K", role="AppGps", lat=37.0, lon=127.0)
        self.analyse()
        self.assertEqual(json.loads(self.rows("SELECT bounds FROM flight_session")[0][0])["other_streams"], [])

    def test_sessions_without_a_time_are_compared_by_key_only(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        c.sample(aircraft, c.record(aircraft, "a1", "aircraft"), key="K", elapsed=("boot_elapsed_s", 1.0))
        c.sample(phone, c.record(phone, "p1", "android", input_ref=INPUT_B), key="K", elapsed=("log_elapsed_s", 2.0))
        self.analyse()
        self.assertEqual(self.rows("SELECT state, candidate_count, matched, mismatched FROM session_link"),
                         [("pending", 1, '{"group_key":"K"}', "{}")])

    def test_records_without_a_source_sequence_follow_the_numbered_ones(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, numbered, in_air in (("n0", True, False), ("n1", True, True), ("u0", False, True), ("u1", False, False)):
            c.sample(run, c.record(run, name, "aircraft", numbered=numbered), elapsed=("boot_elapsed_s", 1.0))
            c.behavior(run, name, on_ground=0 if in_air else 1)
        self.analyse()
        self.assertEqual(self.rows("SELECT source_record_id, source_order FROM norm_record ORDER BY record_id"),
                         [("n0", 0), ("n1", 1), ("u0", None), ("u1", None)])
        ids = self.record_ids()
        self.assertEqual([(b["kind"], b["record_id"]) for b in json.loads(self.rows("SELECT boundary FROM flight_session")[0][0])],
                         [("takeoff", ids["n1"]), ("landing", ids["u1"])])

    def test_a_record_naming_two_models_names_none(self):
        c = self.common
        run = c.run("run-aircraft")
        c.sample(run, c.record(run, "r1", "aircraft"), 10.0, key="K")
        c.aircraft(run, "r1", model="Model X", occurrence=0)
        c.aircraft(run, "r1", model="Model Y", occurrence=1)
        summary = self.analyse()
        self.assertEqual(self.rows("SELECT model FROM flight_session"), [(None,)])
        self.assertEqual(summary.acquisition[PLUGIN]["models"], ["Model X", "Model Y"])

    def test_a_source_naming_two_models_gives_each_session_its_own(self):
        c = self.common
        run = c.run("run-aircraft")
        for name, utc_s, key, model in (("x1", 10.0, "X", "Model X"), ("x2", 11.0, "X", None),
                                        ("y1", 30.0, "Y", "Model Y"), ("z1", 50.0, "Z", None)):
            c.sample(run, c.record(run, name, "aircraft"), utc_s, key=key)
            if model:
                c.aircraft(run, name, model=model)
        self.analyse()
        self.assertEqual(self.rows("SELECT group_key, model FROM flight_session ORDER BY group_key"),
                         [("X", "Model X"), ("Y", "Model Y"), ("Z", None)])


class EventActionTest(EngineCase):
    """Step 4 events and chains, step 5 verdicts, step 7 courses."""

    def keyed(self, run, name, utc_s, key, *, platform="android", lat=None, height=None, on_ground=None,
              input_ref=INPUT_A):
        """A record of session key key with a time, optionally a GNSS fix and an on_ground value."""
        c = self.common
        c.record(run, name, platform, input_ref=input_ref)
        c.sample(run, name, utc_s, role="State", key=key, lat=lat, lon=None if lat is None else 127.0,
                 height=height, height_ref=None if height is None else "takeoff_relative")
        if on_ground is not None:
            c.behavior(run, name, on_ground=on_ground)

    def ctl(self, run, name, utc_s, platform="android", input_ref=INPUT_A, file_ref=FILE_1, **columns):
        self.common.record(run, name, platform, input_ref=input_ref, file_ref=file_ref)
        self.common.control(run, name, utc_s, **columns)

    def events(self):
        """source_record_id -> list of (event_type, function_name, value, meaning, state_item, prev source id)."""
        found: dict[str, list] = {}
        for row in self.rows("""SELECT n.source_record_id, e.event_type, e.function_name, e.value, e.meaning,
                                       e.state_item, p.source_record_id
                                FROM event e JOIN norm_record n ON n.record_id = e.record_id
                                LEFT JOIN norm_record p ON p.record_id = e.prev_record_id ORDER BY e.event_id"""):
            found.setdefault(row[0], []).append(row[1:])
        return found

    def actions(self):
        """function_name or anchor -> action row as a dict, with its steps."""
        names = ("action_id", "function_name", "link_state", "link_keys", "candidates", "request_verdict",
                 "execute_verdict", "missing_links", "exec_from_utc_s", "exec_to_utc_s", "end_kind", "movement",
                 "position_gap", "confirmed_facts", "rule_id", "acquisition", "session_id")
        result = []
        for row in self.rows(f"SELECT {', '.join(names)} FROM action ORDER BY action_id"):
            action = dict(zip(names, row))
            for column in ("link_keys", "candidates", "missing_links", "movement", "confirmed_facts"):
                action[column] = None if action[column] is None else json.loads(action[column])
            action["steps"] = self.rows(
                """SELECT n.source_record_id, e.step, e.matched_by, e.event_type FROM event e
                   JOIN norm_record n ON n.record_id = e.record_id WHERE e.action_id = ? ORDER BY e.step_no""",
                action["action_id"])
            result.append(action)
        return result

    @staticmethod
    def meaning(code, label="FOLLOW", basis="reference_sdk_verified", **extra):
        """A code_meaning context (spec 9.6)."""
        return {"codebook": "cb.heart.v1", "scope": "heart_r1", "code": code, "label": label, "basis": basis, **extra}

    @staticmethod
    def bits(raw, *active, basis="reference_app_supported", conditions=None):
        """The quality_json of a behavior row whose warning_events_json has a warning_bits context (spec 9.6)."""
        bits = {"codebook": "cb.alarms.v1", "scope": "fcs_r1", "basis": basis, "raw": raw,
                "active": [{"code": code, "definitions": definitions} for code, definitions in active]}
        if conditions is not None:
            bits["conditions"] = conditions
        return {"warning_events_json": {"context": {"warning_bits": bits}}}

    def test_a_code_meaning_of_the_value_is_the_reference_of_its_event_and_nothing_more(self):
        c = self.common
        run = c.run("run-a")
        follow = self.meaning(11, enum="TaskMode", evidence={"sha256": "ab"})

        def context(entry, key="code_meaning"):
            return {"flight_mode": {"status": "preserved", "context": {key: entry}}}

        for name, utc_s, mode, quality in (
                ("m0", 100.0, "1", context(self.meaning(1, label="NORMAL"))),
                ("m1", 101.0, "11", context(follow)),
                ("m2", 102.0, "11", {}),                                          # a repeat: no event
                ("m3", 103.0, "7", context(self.meaning(8, label="OTHER"))),        # another code
                ("m4", 104.0, "9", context(self.meaning(9, basis="unconfirmed"))),  # a candidate
                ("m5", 105.0, "2", context(self.meaning(2), "fimi_interpretation")),  # a plugin's own key
                ("m6", 106.0, "3", context({"code": 3, "label": "L", "basis": "reference_app_supported"}))):
            c.record(run, name, "ios")
            c.behavior(run, name, utc_s=utc_s, flight_mode=mode, quality=quality)

        summary = self.analyse()

        refs = dict(self.rows("SELECT n.source_record_id, e.reference FROM event e JOIN norm_record n "
                              "ON n.record_id = e.record_id WHERE e.event_type = 'state_change'"))
        self.assertEqual(json.loads(refs["m1"]), {"codebook": "cb.heart.v1", "scope": "heart_r1", "code": 11,
                                                  "label": "FOLLOW", "basis": "reference_sdk_verified",
                                                  "enum": "TaskMode", "evidence": {"sha256": "ab"}})
        self.assertEqual(json.loads(refs["m0"])["label"], "NORMAL")
        self.assertEqual({name: refs[name] for name in ("m3", "m4", "m5", "m6")}, dict.fromkeys(("m3", "m4", "m5", "m6")))
        self.assertNotIn("m2", refs)
        self.assertEqual(self.rows("SELECT DISTINCT meaning FROM event"), [("unknown",)])   # a label confirms nothing
        self.assertEqual(summary.references, {"used": 2, "refused": {"code_differs": 1, "basis_not_accepted": 1,
                                                                      "missing_field": 1}})
        self.assertEqual(summary.actions, {})                                     # no request or action is made

    def test_warning_bits_give_an_interval_per_active_code_and_keep_every_observation(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        run = c.run("run-a")
        b12 = [{"text": "on the ground", "when": "IsInFlight=false"}, {"text": "in the air", "when": "IsInFlight=true"}]
        for name, utc_s, raw, active in (
                ("w0", 100.0, [0, 0, 0, 0], ()),                                 # all clear: no interval
                ("w1", 101.0, [0, 4096, 0, 0], (("B12", b12),)),                 # one bit, two definitions
                ("w2", 102.0, [0, 4096, 8192, 0], (("B12", b12), ("C13", []))),  # C13 has no definition
                ("w3", 103.0, [0, 0, 8192, 0], (("C13", []),)),
                ("w4", 109.0, [0, 0, 8192, 0], (("C13", []),)),                  # after a gap: a new interval
                ("w5", 110.0, [0, 0, 8192, 0], (("C13", []),)),
                ("w6", 111.0, [0, 0, 8192, 0], None)):                           # bits that are not of the value
            c.record(run, name, "aircraft")
            quality = self.bits([0, 0, 0, 1]) if active is None else self.bits(raw, *active)
            c.behavior(run, name, utc_s=utc_s, warning=json.dumps(raw), quality=quality)

        summary = self.analyse()

        self.assertEqual(summary.events["warning"], 7)                            # every observation stays
        rows = self.rows("""SELECT n.source_record_id, u.source_record_id, w.code, w.records, w.ended_by, w.reference
                            FROM warning_interval w JOIN norm_record n ON n.record_id = w.record_id
                            JOIN norm_record u ON u.record_id = w.until_record_id ORDER BY w.interval_id""")
        self.assertEqual([row[:5] for row in rows], [("w1", "w2", "B12", 2, "cleared"), ("w2", "w3", "C13", 2, "gap"),
                                                     ("w4", "w5", "C13", 2, "unread")])
        self.assertEqual(json.loads(rows[0][5]), {"codebook": "cb.alarms.v1", "scope": "fcs_r1",
                                                  "basis": "reference_app_supported", "definitions": b12})
        self.assertEqual(json.loads(rows[1][5])["definitions"], [])
        refs = dict(self.rows("SELECT n.source_record_id, e.reference FROM event e JOIN norm_record n "
                              "ON n.record_id = e.record_id WHERE e.event_type = 'warning'"))
        self.assertEqual((json.loads(refs["w0"])["active"], json.loads(refs["w2"])["active"], refs["w6"]),
                         ([], ["B12", "C13"], None))
        self.assertEqual((summary.warning_intervals, summary.references["refused"]), (3, {"raw_differs": 1}))
        ids = self.record_ids()
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("warning_interval", 1),
                             [("warning_start", ids["w1"]), ("warning_until", ids["w2"])])

    def test_warning_conditions_are_kept_per_definition_and_never_taken_for_the_whole_interval(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        run = c.run("run-a")
        b12 = [{"text": "on the ground"}, {"text": "in the air"}]       # two conditional definitions of one bit

        def held(*results):
            return {"method": "same-record.v1", "scope": "same_record", "source_refs": [{"field": "flight_state"}],
                    "results": [{"code": code, "definition": n, "result": result, "criteria": {"IsInFlight": value}}
                                for code, n, result, value in results]}

        for name, utc_s, conditions in (
                ("c0", 100.0, held(("B12", 0, "satisfied", True), ("B12", 1, "not_satisfied", False))),
                ("c1", 101.0, held(("B12", 0, "satisfied", True), ("B12", 1, "unknown", None))),
                ("c2", 102.0, None),                                              # not assessed
                ("c3", 103.0, held(("B12", 5, "satisfied", True))),               # no such definition: refused
                ("c4", 104.0, {"method": "m", "scope": "interval", "results": []})):  # another scope: refused
            c.record(run, name, "aircraft")
            c.behavior(run, name, utc_s=utc_s, warning="[4096]",
                       quality=self.bits([4096], ("B12", b12), ("C13", []), conditions=conditions))

        summary = self.analyse()

        rows = self.rows("""SELECT w.definition, w.result, w.method, n.source_record_id, u.source_record_id, w.records
                            FROM warning_condition w JOIN norm_record n ON n.record_id = w.record_id
                            JOIN norm_record u ON u.record_id = w.until_record_id ORDER BY w.condition_id""")
        self.assertEqual(rows, [(0, "satisfied", "same-record.v1", "c0", "c1", 2), (0, "not_assessed", None, "c2", "c4", 3),
                                (1, "not_satisfied", "same-record.v1", "c0", "c0", 1),
                                (1, "unknown", "same-record.v1", "c1", "c1", 1), (1, "not_assessed", None, "c2", "c4", 3)])
        # the bits of the refused conditions are still taken: each code stays one interval of five records; C13 has
        # no definition and so no condition
        self.assertEqual(self.rows("SELECT code, records, ended_by FROM warning_interval ORDER BY interval_id"),
                         [("B12", 5, "stream_end"), ("C13", 5, "stream_end")])
        refs = dict(self.rows("SELECT n.source_record_id, e.reference FROM event e JOIN norm_record n "
                              "ON n.record_id = e.record_id WHERE e.event_type = 'warning'"))
        self.assertEqual(json.loads(refs["c0"])["conditions"], {
            "method": "same-record.v1", "scope": "same_record", "source_refs": [{"field": "flight_state"}],
            "results": [{"code": "B12", "definition": 0, "result": "satisfied", "criteria": {"IsInFlight": True}},
                        {"code": "B12", "definition": 1, "result": "not_satisfied", "criteria": {"IsInFlight": False}}]})
        self.assertNotIn("conditions", json.loads(refs["c3"]))
        self.assertEqual((summary.references["refused"], summary.warning_conditions, summary.actions),
                         ({"conditions_invalid": 2}, {"satisfied": 1, "not_assessed": 2, "not_satisfied": 1, "unknown": 1},
                          {}))
        ids = self.record_ids()
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("warning_condition", 1),
                             [("condition_start", ids["c0"]), ("condition_until", ids["c1"])])

    def test_conditions_with_a_code_that_is_not_text_are_refused_and_the_bits_stay(self):
        # #140 review: a list or an object as the code of a condition result raised TypeError and stopped the run
        c = self.common
        run = c.run("run-a")
        for n, code in enumerate(([], {}, None, "other", 12)):
            name = f"k{n}"
            c.record(run, name, "aircraft")
            conditions = {"method": "same-record.v1", "scope": "same_record",
                          "results": [{"code": code, "definition": 0, "result": "satisfied"}]}
            c.behavior(run, name, utc_s=100.0 + n, warning="[4096]",
                       quality=self.bits([4096], ("B12", [{"text": "defined"}]), conditions=conditions))

        summary = self.analyse()

        self.assertEqual((summary.status, summary.events["warning"], summary.references),
                         ("done", 5, {"used": 5, "refused": {"conditions_invalid": 5}}))
        self.assertEqual(self.rows("SELECT code, records, ended_by FROM warning_interval"), [("B12", 5, "stream_end")])
        self.assertEqual(self.rows("SELECT definition, result, method, records FROM warning_condition"),
                         [(0, "not_assessed", None, 5)])
        self.assertEqual({json.dumps(sorted(json.loads(ref))) for (ref,) in
                          self.rows("SELECT reference FROM event WHERE event_type = 'warning'")},
                         {json.dumps(["active", "basis", "codebook", "scope"])})     # no conditions kept

    def test_a_state_overlaps_control_input_and_warnings_of_its_source_on_its_clock_only(self):
        c = self.common
        run = c.run("run-a")
        stick = (1.0, 0.0, 0.0, 0.0)
        for name, utc_s, mode in (("s0", 100.0, "7"), ("s1", 103.0, "7"), ("s2", 106.0, "7"), ("s3", 108.0, "1")):
            c.record(run, name, "android")
            c.behavior(run, name, utc_s=utc_s, flight_mode=mode)
        for name, utc_s in (("rc0", 101.0), ("rc1", 102.0), ("rc-late", 120.0)):
            self.ctl(run, name, utc_s, event_role="control_input", role="Rc", stick=stick)
        c.record(run, "w0", "android")
        c.behavior(run, "w0", utc_s=105.0, warning="[1]", quality=self.bits([1], ("A0", [])))
        c.record(run, "rc-rel", "android")                                       # the same seconds on a counter
        c.sample(run, "rc-rel", elapsed=("boot_elapsed_s", 101.0))
        c.control(run, "rc-rel", None, event_role="control_input", role="Rc", stick=stick)
        other = c.run("run-b", input_ref=INPUT_B, parse_run=2)                   # another source at the same time
        self.ctl(other, "rc-other", 101.0, input_ref=INPUT_B, event_role="control_input", role="Rc", stick=stick)

        summary = self.analyse()

        rows = self.rows("""SELECT n.source_record_id, o.other_kind, o.from_at, o.to_at, o.timeline FROM event_overlap o
                            JOIN event e ON e.event_id = o.event_id JOIN norm_record n ON n.record_id = e.record_id
                            ORDER BY 1, 2""")
        self.assertEqual(rows, [("s0", "control_input", 101.0, 102.0, "utc"), ("s0", "warning", 105.0, 105.0, "utc")])
        self.assertEqual((summary.overlaps, summary.actions), ({"control_input": 1, "warning": 1}, {}))

    def test_events_take_their_kind_from_the_common_roles_and_keep_the_text(self):
        c = self.common
        run = c.run("run-a")
        self.ctl(run, "req", 100.0, event_role="request", command="开始", params='{"mode":6}')
        self.ctl(run, "yes", 100.1, event_role="response", result="1")
        self.ctl(run, "no", 100.2, event_role="response", result="0")
        self.ctl(run, "both", 100.3, event_role="mixed", command="cmd", result='{"mode":6}')
        self.ctl(run, "plain", 100.4, role="Rx")                                  # no event role: no event
        self.ctl(run, "fly", 100.5, event_role="action", action="TAKEOFF")
        c.record(run, "warn", "android")
        c.behavior(run, "warn", utc_s=100.6, warning='"GNSS weak"')
        other = c.run("run-b", input_ref=INPUT_B, parse_run=2)
        self.ctl(other, "code", 100.0, event_role="response", result="OK", input_ref=INPUT_B)
        self.ctl(other, "one", 100.1, event_role="response", result="1", input_ref=INPUT_B)  # a run of codes
        self.analyse()
        events = self.events()
        self.assertEqual(events["req"], [("request", "开始", '{"mode":6}', "unknown", None, None)])
        self.assertEqual(events["yes"], [("approve", None, "1", "confirmed", None, None)])
        self.assertEqual(events["no"], [("reject", None, "0", "confirmed", None, None)])
        self.assertEqual(events["both"], [("request", "cmd", None, "unknown", None, None),
                                          ("response", "cmd", '{"mode":6}', "unknown", None, None)])
        self.assertNotIn("plain", events)
        self.assertEqual(events["fly"], [("start", "TAKEOFF", None, "unknown", None, None)])
        self.assertEqual(events["warn"], [("warning", None, '"GNSS weak"', "unknown", None, None)])
        self.assertEqual(events["code"][0][:2], ("response", None))
        self.assertEqual(events["one"][0][0], "response")
        rules = json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])
        self.assertIn("event", rules)
        self.assertIn("action", rules)

    def test_a_state_is_an_event_when_its_value_changes_or_comes_back_after_a_gap(self):
        c = self.common
        run = c.run("run-a")
        for name, utc_s, value, role in (("a1", 100.0, "A", "Cam"), ("a2", 101.0, "A", "Cam"), ("b1", 102.0, "B", "Cam"),
                                         ("b2", 103.0, "B", "Cam"), ("b3", 110.0, "B", "Cam"), ("x1", 102.5, "A", "App")):
            c.record(run, name, "android")
            c.behavior(run, name, utc_s=utc_s, tracking_state=value, role=role)
        for name, utc_s, value in (("g1", 100.0, 1), ("g2", 101.0, 0)):
            c.record(run, name, "android")
            c.behavior(run, name, utc_s=utc_s, on_ground=value)
        c.record(run, "two", "android")                       # two values of one stream in one record: none
        c.behavior(run, "two", utc_s=104.0, tracking_state="C", role="Cam")
        c.behavior(run, "two", occurrence=1, utc_s=104.0, tracking_state="D", role="Cam")
        self.analyse()
        self.assertNotIn("two", self.events())
        events = self.events()
        self.assertEqual(events["a1"], [("state_change", None, "A", "unknown", "tracking_state", None)])
        self.assertNotIn("a2", events)
        self.assertEqual(events["b1"], [("state_change", None, "B", "unknown", "tracking_state", "a2")])
        self.assertNotIn("b2", events)
        self.assertEqual(events["b3"], [("state_change", None, "B", "unknown", "tracking_state", None)])
        self.assertEqual(events["x1"][0][4:], ("tracking_state", None))       # another role is another stream
        self.assertEqual(events["g2"], [("state_change", None, "0", "confirmed", "on_ground", "g1")])

    def test_control_input_is_one_event_per_stretch(self):
        c = self.common
        run = c.run("run-a")
        for number, utc_s in enumerate((100.0, 101.0, 102.0, 110.0, 111.0)):
            self.ctl(run, f"rc{number}", utc_s, event_role="control_input", role="Rc", stick=(12.0, -8.0, 0.0, 8.0))
        self.analyse()
        events = self.events()
        self.assertEqual(sorted(name for name in events), ["rc0", "rc3"])
        self.assertEqual(json.loads(events["rc0"][0][2])["records"], 3)
        self.assertEqual(json.loads(events["rc3"][0][2])["records"], 2)

    def test_replies_are_found_by_link_key_function_and_order(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F", lat=37.0)
        self.keyed(run, "s1", 200.0, "F", lat=37.001)
        self.ctl(run, "req1", 110.0, event_role="request", command="cmd", params='{"x":1}', link_key="L1")
        self.ctl(run, "rep1", 130.0, event_role="response", result='{"r":2}', link_key="L1")
        self.ctl(run, "req2", 140.0, event_role="request", command="go", params='{"mode":6,"p":0}')
        self.ctl(run, "rep2", 140.2, event_role="response", result='{"mode":6,"result":0}')
        self.ctl(run, "req3", 150.0, event_role="request", command="ai", params='{"q":1}')
        self.ctl(run, "rep3", 150.1, event_role="response", result="1")
        self.common.record(run, "st", "android")
        self.common.behavior(run, "st", utc_s=151.0, tracking_state="T", role="Cam", clock="CAM")   # another clock
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        cmd, go, ai = by_name["cmd"], by_name["go"], by_name["ai"]
        self.assertEqual(cmd["steps"], [("req1", "request", None, "request"), ("rep1", "receive", "request_id", "response")])
        self.assertEqual((cmd["link_state"], cmd["link_keys"]), ("linked", {"request_id": "L1"}))
        self.assertEqual((cmd["request_verdict"], cmd["execute_verdict"]), ("user_request", "undetermined"))
        self.assertEqual(cmd["missing_links"], [{"reason": "no_execution_record", "step": "status_report"},
                                             {"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertIsNone(cmd["exec_from_utc_s"])
        self.assertEqual(go["steps"][1], ("rep2", "receive", "function", "response"))
        self.assertEqual(go["link_keys"], {"parameters": {"mode": 6}})
        self.assertEqual(ai["steps"], [("req3", "request", None, "request"), ("rep3", "receive", "order", "approve"),
                                       ("st", "status_report", "time", "state_change")])
        self.assertEqual(ai["link_state"], "pending")
        self.assertEqual((ai["request_verdict"], ai["execute_verdict"]), ("user_request", "undetermined"))
        self.assertEqual(ai["missing_links"], [{"reason": "time_only", "step": "status_report"},
                                            {"reason": "aircraft_not_acquired", "step": "execute"}])
        state = ai["confirmed_facts"]["status_report"][0]
        self.assertEqual((state["accepted"], state["time_ground"]), (False, {"same_clock": False, "sole_request": True}))
        # a state change found by time and not accepted opens no execution
        self.assertEqual((ai["exec_from_utc_s"], ai["exec_to_utc_s"], ai["end_kind"], ai["movement"],
                          ai["position_gap"]), (None, None, None, None, None))
        self.assertEqual(ai["rule_id"], f"{PLUGIN}@0.2.0")
        self.assertEqual(ai["acquisition"], "device_only")

    def test_a_step_named_by_the_request_makes_the_execution_a_user_request(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "req", 110.0, event_role="request", command="ai", params='{"code":6}')
        self.ctl(run, "rep", 110.1, event_role="response", result="1")
        self.ctl(run, "cs1", 110.2, event_role="command_state", state='{"code":6,"now":"run"}', role="Ai")
        self.ctl(run, "cs2", 120.0, event_role="command_state", state='{"code":0,"now":"idle"}', role="Ai")
        self.analyse()
        ai = next(a for a in self.actions() if a["function_name"] == "ai")
        self.assertEqual(ai["steps"][2], ("cs1", "status_report", "function", "state_change"))
        self.assertEqual((ai["link_state"], ai["request_verdict"], ai["execute_verdict"]),
                         ("linked", "user_request", "user_request"))
        # the next value of the stream that started the execution ends it
        self.assertEqual((ai["exec_from_utc_s"], ai["exec_to_utc_s"], ai["end_kind"]), (110.2, 120.0, "function_end"))

    def test_a_state_change_on_the_clock_of_the_only_request_before_it_is_the_execution(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F", lat=37.0)
        self.keyed(run, "s1", 200.0, "F", lat=37.001)
        for name, utc_s, command in (("req1", 110.0, "a"), ("req2", 150.0, "b"), ("req3", 152.0, "c")):
            self.ctl(run, name, utc_s, event_role="request", command=command)
            self.ctl(run, f"{name}-ok", utc_s + 0.1, event_role="response", result="1")
        for name, utc_s, role in (("st1", 111.0, "Cam"), ("st2", 153.0, "Cam2")):   # st2 follows req3, and req2
            self.common.record(run, name, "android")                                 # within 5 s before it
            self.common.behavior(run, name, utc_s=utc_s, tracking_state=name, role=role)
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        a, c = by_name["a"], by_name["c"]
        self.assertEqual(a["steps"][2], ("st1", "status_report", "time", "state_change"))
        self.assertEqual((a["link_state"], a["request_verdict"], a["execute_verdict"], a["missing_links"]),
                         ("linked", "user_request", "user_request", [{"reason": "aircraft_not_acquired", "step": "execute"}]))
        fact = a["confirmed_facts"]["status_report"][0]
        self.assertEqual((fact["accepted"], fact["time_ground"]), (True, {"same_clock": True, "sole_request": True}))
        # the accepted state change starts the execution; nothing ends it but the track
        self.assertEqual((a["exec_from_utc_s"], a["exec_to_utc_s"], a["end_kind"]), (111.0, 200.0, "position_end"))
        self.assertEqual((a["movement"]["points"], a["position_gap"]), (1, 1))
        self.assertEqual((c["link_state"], c["execute_verdict"]), ("pending", "undetermined"))
        self.assertEqual(c["confirmed_facts"]["status_report"][0]["time_ground"],
                         {"same_clock": True, "sole_request": False})

    def test_a_request_with_its_execution_in_the_stream_does_not_compete_for_a_later_change(self):
        # A camera leaves a mode (stop) and enters it again (go) 4 s later: the change after go is the first one
        # after go, while stop already has its own in that stream. In another stream stop has none, so it competes;
        # so does stop3, whose change in the stream is not accepted (r1 lies just before it).
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F", lat=37.0)
        self.keyed(run, "s1", 200.0, "F", lat=37.001)
        for name, utc_s in (("stop", 110.0), ("go", 114.0), ("stop2", 150.0), ("go2", 154.0), ("r1", 180.0),
                            ("stop3", 182.0), ("go3", 186.0)):
            self.ctl(run, name, utc_s, event_role="request", command=name)
            self.ctl(run, f"{name}-ok", utc_s + 0.1, event_role="response", result="1")
        for name, utc_s, role in (("idle", 113.0, "Cam"), ("shot", 114.1, "Cam"),
                                  ("gimbal", 153.0, "Gimbal"), ("shot2", 154.1, "Cam2"),
                                  ("idle3", 183.0, "Cam3"), ("shot3", 186.1, "Cam3")):
            self.common.record(run, name, "android")
            self.common.behavior(run, name, utc_s=utc_s, tracking_state=name, role=role)
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        for command, step in (("stop", "idle"), ("go", "shot"), ("stop2", "gimbal")):
            action = by_name[command]
            fact = action["confirmed_facts"]["status_report"][0]
            self.assertEqual((action["steps"][2][0], action["execute_verdict"], fact["accepted"], fact["time_ground"]),
                             (step, "user_request", True, {"same_clock": True, "sole_request": True}), command)   # accepted by time: it judges (issue #152)
        for command in ("go2", "stop3", "go3"):
            action = by_name[command]
            self.assertEqual((action["execute_verdict"], action["confirmed_facts"]["status_report"][0]["time_ground"]),
                             ("undetermined", {"same_clock": True, "sole_request": False}), command)

    def pair(self, *, boundaries):
        """An aircraft session (INPUT_A) and a device session (INPUT_B) of one flight with the same key. With
        boundaries the aircraft clock runs 2 s ahead of the device clock and the pair has that offset."""
        c = self.common
        aircraft, device = c.run("run-air"), c.run("run-dev", input_ref=INPUT_B, parse_run=2)
        if boundaries:
            self.flight(aircraft, "aircraft", ["a0", "a1", "a2", "a3"], [100.0, 102.0, 140.0, 150.0], input_ref=INPUT_A,
                        key="F")
            self.flight(device, "android", ["d0", "d1", "d2", "d3"], [98.0, 100.0, 138.0, 148.0], input_ref=INPUT_B,
                        key="F")
        else:
            for name, utc_s in (("a0", 100.0), ("a1", 150.0)):
                self.keyed(aircraft, name, utc_s, "F", platform="aircraft")
            for name, utc_s in (("d0", 99.0), ("d1", 149.0)):
                self.keyed(device, name, utc_s, "F", input_ref=INPUT_B)
        return aircraft, device

    def test_a_device_request_joins_what_the_linked_aircraft_session_recorded(self):
        aircraft, device = self.pair(boundaries=True)
        self.ctl(device, "send", 110.0, event_role="request", command="go", params='{"cmd":7}', input_ref=INPUT_B)
        self.ctl(aircraft, "got", 112.5, "aircraft", event_role="request", command="basic_cmd", params='{"cmd":7}')
        self.common.record(aircraft, "mode", "aircraft")
        self.common.behavior(aircraft, "mode", utc_s=113.0, flight_mode="AUTO", role="Fc")
        self.common.record(aircraft, "mode2", "aircraft")
        self.common.behavior(aircraft, "mode2", utc_s=120.0, flight_mode="MANUAL", role="Fc")
        self.analyse()
        link_id, offset = self.rows("SELECT link_id, offset_s FROM session_link WHERE state = 'linked'")[0]
        self.assertEqual(offset, 2.0)
        actions = self.actions()
        self.assertEqual(len(actions), 1)       # the aircraft's own chain is part of the device request now
        go = actions[0]
        aircraft_session = self.members()["a1"]
        self.assertEqual((go["session_id"], go["function_name"]), (aircraft_session, "go"))
        self.assertEqual(self.rows("SELECT link_id FROM action")[0][0], link_id)
        self.assertEqual(go["steps"], [("send", "request", None, "request"), ("got", "receive", "function", "request"),
                                       ("mode", "state_change", "time", "state_change")])
        self.assertEqual((go["link_state"], go["request_verdict"], go["execute_verdict"]),
                         ("linked", "user_request", "user_request"))       # the state by time was accepted (issue #152)
        self.assertEqual(go["link_keys"], {"parameters": {"cmd": 7}})
        self.assertEqual(go["confirmed_facts"]["request"][0]["action_clock_s"], 112.0)   # device 110 + 2
        # times on the aircraft clock: the aircraft mode change starts it, the next mode ends it
        self.assertEqual((go["exec_from_utc_s"], go["exec_to_utc_s"], go["end_kind"]), (113.0, 120.0, "function_end"))
        self.assertEqual(go["acquisition"], "both")

    def test_an_aircraft_change_found_by_time_across_the_pair_is_not_accepted(self):
        aircraft, device = self.pair(boundaries=True)
        self.ctl(device, "send", 110.0, event_role="request", command="go", input_ref=INPUT_B)
        self.ctl(device, "ok", 110.1, event_role="response", result="1", input_ref=INPUT_B)
        self.common.record(aircraft, "mode", "aircraft")
        self.common.behavior(aircraft, "mode", utc_s=113.0, flight_mode="AUTO", role="Fc")
        # a request whose execution the aircraft names takes no change of another stream by time
        self.ctl(device, "send2", 130.0, event_role="request", command="beam", input_ref=INPUT_B)
        self.ctl(aircraft, "beamed", 132.5, "aircraft", event_role="command_state", state='{"fn":"beam"}', role="Cam")
        self.common.record(aircraft, "track", "aircraft")
        self.common.behavior(aircraft, "track", utc_s=133.0, tracking_state="T", role="Fc")
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        go, beam = by_name["go"], by_name["beam"]
        self.assertEqual(go["steps"][2], ("mode", "state_change", "time", "state_change"))
        self.assertEqual(go["confirmed_facts"]["state_change"][0]["time_ground"], {"other_session": True})
        self.assertEqual((go["link_state"], go["request_verdict"], go["execute_verdict"]),
                         ("pending", "user_request", "undetermined"))
        self.assertEqual([s[:3] for s in beam["steps"]], [("send2", "request", None),
                                                         ("beamed", "state_change", "function")])
        self.assertEqual((beam["link_state"], beam["execute_verdict"]), ("linked", "user_request"))

    def test_a_step_on_a_clock_that_follows_the_request_clock_counts_when_every_offset_keeps_it_in_the_window(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "q", 110.0, event_role="request", command="cam", params='{"mode_code":6}')
        self.ctl(run, "q2", 150.0, event_role="request", command="cam", params='{"mode_code":0}')
        # the camera clock reads the app clock up to 1 s behind (CAMSET): 110.3 is 110.3 to 111.3 on the app clock,
        # 149.95 is 149.95 to 150.95 and may come before q2
        for name, utc_s, value in (("six", 110.3, "6"), ("nine", 149.95, "9")):
            self.common.record(run, name, "android")
            self.common.behavior(run, name, utc_s=utc_s, tracking_state=value, role="Cam", clock="CAMSET")
        self.analyse()
        by_anchor = {a["steps"][0][0]: a for a in self.actions()}
        q, q2 = by_anchor["q"], by_anchor["q2"]
        fact = q["confirmed_facts"]["status_report"][0]
        self.assertEqual((fact["matched_by"], fact["accepted"], fact["time_ground"]["clock_bound"]),
                         ("time", True, {"earliest_s": 110.3, "latest_s": 111.3, "inside": True}))
        self.assertEqual((q["link_state"], q["execute_verdict"]), ("linked", "user_request"))
        self.assertEqual(q2["confirmed_facts"]["status_report"][0]["accepted"], False)
        self.assertEqual((q2["link_state"], q2["execute_verdict"]), ("pending", "undetermined"))

    def test_bases_that_name_one_clock_compare_and_bounds_given_the_wrong_way_are_not_read(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "q", 110.0, event_role="request", command="cam", params='{"mode_code":6}', clock="APPA")
        self.common.record(run, "same", "android")      # another log file of the phone (APPB: id phone too)
        self.common.behavior(run, "same", utc_s=110.3, tracking_state="6", role="Cam", clock="APPB")
        self.ctl(run, "q2", 150.0, event_role="request", command="cam", params='{"mode_code":0}')
        self.common.record(run, "bad", "android")
        self.common.behavior(run, "bad", utc_s=150.3, flight_mode="M", role="Cam2", clock="CAMBAD")
        self.analyse()
        by_anchor = {a["steps"][0][0]: a for a in self.actions()}
        fact = by_anchor["q"]["confirmed_facts"]["status_report"][0]
        self.assertEqual((fact["accepted"], fact["time_ground"]), (True, {"same_clock": True, "sole_request": True}))
        fact = by_anchor["q2"]["confirmed_facts"]["status_report"][0]
        self.assertEqual((fact["accepted"], fact["time_ground"]), (False, {"same_clock": False, "sole_request": True}))

    def test_an_execution_that_starts_before_the_capture_or_two_that_want_it_are_not_joined(self):
        aircraft, device = self.pair(boundaries=True)       # aircraft clock = device clock + 2 s
        self.ctl(device, "early", 108.0, event_role="request", command="rec", params='"1"', input_ref=INPUT_B)
        for n in range(31):                                 # 110.5 to 140.5 on the aircraft clock
            self.ctl(device, f"b{n}", 108.5 + n, event_role="command_state", state='{"mode":"rec"}', role="Beat",
                     input_ref=INPUT_B)
        self.common.media(aircraft, self.common.record(aircraft, "video", "aircraft"), 112.2, 142.0,
                          media_type="video")
        # a second video and two requests that both hold most of it
        for name, command, start in (("one", "a", 120.0), ("two", "b", 120.4)):
            self.ctl(device, name, start, event_role="request", command=command, params=f'"{command}"',
                     input_ref=INPUT_B)
            for n in range(9):
                self.ctl(device, f"{name}{n}", start + 0.2 + n, event_role="command_state",
                         state=f'{{"fn":"{command}"}}', role=f"S{command}", input_ref=INPUT_B)
        self.common.media(aircraft, self.common.record(aircraft, "video2", "aircraft"), 122.0, 131.0,
                          media_type="video")
        self.analyse()
        anchors = {a["steps"][0][0] for a in self.actions()}
        # the execution starts 1.7 s before the video: it does not start within it
        self.assertIn("video", anchors)
        self.assertIn("video2", anchors)

    def test_a_capture_that_holds_the_execution_of_a_device_request_is_its_execution(self):
        aircraft, device = self.pair(boundaries=True)       # aircraft clock = device clock + 2 s
        self.ctl(device, "rec", 110.0, event_role="request", command="rec", params='"1"', input_ref=INPUT_B)
        for n in range(31):                                 # the device sees the recording from 110.5 to 140.5
            self.ctl(device, f"b{n}", 110.5 + n, event_role="command_state", state='{"mode":"rec"}', role="Beat",
                     input_ref=INPUT_B)
        self.ctl(device, "look", 120.0, event_role="request", command="look", params='"x"', input_ref=INPUT_B)
        self.ctl(device, "looked", 120.2, event_role="command_state", state='{"look":"x"}', role="Ui",
                 input_ref=INPUT_B)
        self.ctl(device, "unlook", 125.0, event_role="command_state", state='{"look":"-"}', role="Ui",
                 input_ref=INPUT_B)
        # the video goes on after the landing of the aircraft at 150
        self.common.media(aircraft, self.common.record(aircraft, "video", "aircraft"), 112.2, 155.0,
                          media_type="video")
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        self.assertNotIn("video", by_name)                  # the capture is no action of its own now
        rec, look = by_name["rec"], by_name["look"]
        video = next(s for s in rec["steps"] if s[0] == "video")
        self.assertEqual(video, ("video", "execute", "time", "capture"))
        fact = next(f for f in rec["confirmed_facts"]["execute"] if f["event_type"] == "capture")
        self.assertEqual(fact["time_ground"]["span"], {"shared_s": 30.0, "execution_s": 30.0, "capture_s": 42.8})
        # on the aircraft clock: the video starts it and ends it, the landing does not
        self.assertEqual((rec["exec_from_utc_s"], rec["exec_to_utc_s"], rec["end_kind"]),
                         (112.2, 155.0, "capture_end"))
        self.assertEqual((rec["link_state"], rec["execute_verdict"], rec["link_keys"]["span"]),
                         ("linked", "user_request", "capture_holds_execution"))
        # a short execution inside the video shares less than half of the video
        self.assertFalse(any(s[0] == "video" for s in look["steps"]))

    def test_a_device_step_accepted_by_time_does_not_keep_the_aircraft_steps_out(self):
        aircraft, device = self.pair(boundaries=True)
        self.ctl(device, "send", 110.0, event_role="request", command="go", input_ref=INPUT_B)
        self.common.record(device, "dev", "android", input_ref=INPUT_B)
        self.common.behavior(device, "dev", utc_s=110.5, tracking_state="T", role="Cam")
        self.common.record(aircraft, "mode", "aircraft")
        self.common.behavior(aircraft, "mode", utc_s=113.0, flight_mode="AUTO", role="Fc")
        self.analyse()
        go = next(a for a in self.actions() if a["function_name"] == "go")
        # only an execution found by request_id or function keeps an aircraft step found by time out
        self.assertEqual([s[:3] for s in go["steps"]], [("send", "request", None), ("dev", "state_change", "time"),
                                                       ("mode", "state_change", "time")])
        # the device step was accepted and judges; the aircraft step was not, so the chain stays pending
        self.assertEqual((go["link_state"], go["execute_verdict"]), ("pending", "user_request"))

    def test_without_an_offset_the_kth_request_of_a_function_on_both_sides_is_joined(self):
        aircraft, device = self.pair(boundaries=False)
        for name, utc_s in (("send1", 110.0), ("send2", 120.0)):
            self.ctl(device, name, utc_s, event_role="request", command="go", input_ref=INPUT_B)
        for name, utc_s in (("got1", 111.0), ("got2", 121.0)):
            self.ctl(aircraft, name, utc_s, "aircraft", event_role="request", command="go")
        self.ctl(device, "other", 130.0, event_role="request", command="look", input_ref=INPUT_B)
        for name, utc_s in (("look1", 131.0), ("look2", 132.0)):     # two on the aircraft side, one on the device
            self.ctl(aircraft, name, utc_s, "aircraft", event_role="request", command="look")
        self.analyse()
        self.assertEqual(self.rows("SELECT offset_s, state FROM session_link"), [(None, "linked")])
        joined = {a["steps"][0][0]: a for a in self.actions()}
        self.assertEqual(joined["send1"]["steps"][1], ("got1", "receive", "order", "request"))
        self.assertEqual(joined["send2"]["link_keys"], {"function_name": "go", "order": 1})
        self.assertEqual(joined["send1"]["request_verdict"], "user_request")
        self.assertNotIn("action_clock_s", joined["send1"]["confirmed_facts"]["request"][0])
        self.assertEqual(len(joined["other"]["steps"]), 1)
        self.assertIn("look1", joined)                                # not joined: the counts differ

    def test_an_execution_that_holds_shows_the_request_reached_the_aircraft_without_a_reply(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "go", 110.0, event_role="request", command="fly", params='"UP"')
        self.ctl(run, "did", 110.1, event_role="action", action="TAKEOFF", role="Fc")   # found by time, accepted
        self.ctl(run, "look", 150.0, event_role="request", command="cam")
        self.ctl(run, "seen", 150.5, event_role="action", action="TURN", role="Fc", clock="CAM")
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        fly, cam = by_name["fly"], by_name["cam"]
        self.assertEqual(fly["steps"][1], ("did", "status_report", "time", "start"))
        self.assertEqual((fly["request_verdict"], fly["execute_verdict"]), ("user_request", "user_request"))
        self.assertEqual(fly["missing_links"], [{"reason": "no_reply", "step": "receive"}, {"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertEqual((cam["request_verdict"], cam["execute_verdict"]), ("undetermined", "undetermined"))
        self.assertEqual(cam["missing_links"], [{"reason": "no_reply", "step": "receive"},
                                                {"reason": "time_only", "step": "status_report"},
                                                {"reason": "aircraft_not_acquired", "step": "execute"}])

    def test_a_one_word_parameter_names_the_action_and_a_reply_taken_by_a_later_request_is_no_candidate(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "rec0", 108.0, event_role="request", command="rec", params='"0"')
        self.ctl(run, "rec0-ok", 108.5, event_role="response", result='{"isStart":false}')
        self.ctl(run, "fly", 110.0, event_role="request", command="ctl", params='"TAKEOFF"')
        self.ctl(run, "did", 110.1, event_role="action", action="TAKEOFF", role="Fc")
        self.ctl(run, "rec1", 111.0, event_role="request", command="rec", params='"1"')
        self.ctl(run, "rec1-ok", 111.2, event_role="response", result='{"isStart":true}')
        self.common.record(run, "one", "android")
        self.common.behavior(run, "one", utc_s=111.5, tracking_state="1", role="Cam")
        self.analyse()
        by_first = {a["steps"][0][0]: a for a in self.actions()}
        fly, rec1 = by_first["fly"], by_first["rec1"]
        # TAKEOFF names the action: function, although rec0 lies within 5 s before it
        self.assertEqual(fly["steps"][1], ("did", "status_report", "function", "start"))
        self.assertEqual(fly["link_keys"], {"parameter_value": "TAKEOFF"})
        self.assertIsNone(fly["candidates"])        # rec1-ok came after rec1, which took it
        self.assertEqual((fly["request_verdict"], fly["execute_verdict"]), ("user_request", "user_request"))
        self.assertEqual(rec1["steps"][1], ("rec1-ok", "receive", "order", "response"))
        # rec0's own reply comes before rec1; the reply of rec1 in the same 5 s does not hold it back
        self.assertEqual(by_first["rec0"]["steps"][1:], [("rec0-ok", "receive", "order", "response")])
        # "1" is a number: it does not name the state value 1
        self.assertEqual(rec1["steps"][2], ("one", "status_report", "time", "state_change"))

    def test_a_state_naming_the_function_of_the_request_is_its_execution(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "fly", 109.0, event_role="request", command="ctl", params='"TAKEOFF"')
        self.ctl(run, "rec", 110.0, event_role="request", command="rec", params='"1"')
        self.ctl(run, "beat", 110.2, event_role="command_state", state='{"mode":"rec","state":"ON"}', role="Beat")
        self.common.record(run, "air", "android")
        self.common.behavior(run, "air", utc_s=110.5, flight_state="IN_AIR", role="Fc")
        self.analyse()
        rec = next(a for a in self.actions() if a["function_name"] == "rec")
        steps = {s[0]: s for s in rec["steps"]}
        # the state that names "rec" is found by function although "fly" lies within 5 s before it; the flight state
        # would be found by time only and not accepted, so the shown execution does not take it
        self.assertEqual(steps["beat"], ("beat", "status_report", "function", "state_change"))
        self.assertNotIn("air", steps)
        self.assertEqual((rec["link_state"], rec["execute_verdict"]), ("linked", "user_request"))

    def test_a_request_naming_the_state_between_two_records_starts_it_again(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 300.0, "F")
        on = '{"mode":"rec","state":"ON"}'
        self.ctl(run, "start", 110.0, event_role="request", command="rec", params='"1"')
        beats = [110.5 + k for k in range(20)] + [132.5 + k for k in range(19)] + [153.0 + k for k in range(18)]
        for number, utc_s in enumerate(beats):   # 3 s without a record at 129.5, no request there
            self.ctl(run, f"b{number}", utc_s, event_role="command_state", state=on, role="Beat")
        self.ctl(run, "stop", 151.0, event_role="request", command="rec", params='"0"')
        self.ctl(run, "again", 152.0, event_role="request", command="rec", params='"1"')
        self.analyse()
        states = [(name, row[5]) for name, rows in self.events().items() for row in rows if row[0] == "state_change"]
        # 2.5 s without a record, shorter than the gap of the stream at 129.5, but "rec" was asked for in between
        self.assertEqual(states, [("b0", None), ("b39", None)])
        by_anchor = {a["steps"][0][0]: a for a in self.actions()}
        start, stop, again = by_anchor["start"], by_anchor["stop"], by_anchor["again"]
        self.assertEqual((start["exec_from_utc_s"], start["exec_to_utc_s"], start["end_kind"]),
                         (110.5, 150.5, "function_end"))
        self.assertEqual(again["steps"][1], ("b39", "status_report", "function", "state_change"))
        self.assertEqual((again["exec_from_utc_s"], again["exec_to_utc_s"], again["execute_verdict"]),
                         (153.0, 170.0, "user_request"))
        self.assertEqual((stop["execute_verdict"], stop["missing_links"][-2:]),
                         ("undetermined", [{"reason": "no_execution_record", "step": "status_report"}, {"reason": "aircraft_not_acquired", "step": "execute"}]))

    def test_a_state_ends_at_its_last_record_when_the_next_value_comes_after_a_silence(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 300.0, "F")
        self.ctl(run, "rec", 110.0, event_role="request", command="rec", params='"1"')
        for number in range(11):                 # 110.5 to 120.5, then nothing for 80 s
            self.ctl(run, f"b{number}", 110.5 + number, event_role="command_state", state='{"mode":"rec","on":1}',
                     role="Beat")
        self.ctl(run, "idle", 200.5, event_role="command_state", state='{"mode":"rec"}', role="Beat")
        self.analyse()
        rec = next(a for a in self.actions() if a["function_name"] == "rec")
        self.assertEqual((rec["exec_from_utc_s"], rec["exec_to_utc_s"], rec["end_kind"]),
                         (110.5, 120.5, "function_end"))

    def test_a_state_the_request_names_runs_past_the_landing(self):
        run = self.common.run("run-a")
        for k in range(41):
            utc_s = 100.0 + k
            self.keyed(run, f"p{k}", utc_s, "F", on_ground=1 if utc_s in (100.0, 136.0, 137.0, 138.0, 139.0, 140.0)
                       else 0)
        self.ctl(run, "rec", 120.0, event_role="request", command="rec", params='"1"')
        for number in range(26):                 # the camera records on after the landing at 136
            self.ctl(run, f"b{number}", 120.5 + number, event_role="command_state", state='{"mode":"rec"}',
                     role="Beat")
        self.ctl(run, "look", 125.0, event_role="request", command="look")
        for number in range(20):
            self.common.record(run, f"t{number}", "android")
            self.common.behavior(run, f"t{number}", utc_s=125.5 + number, tracking_state="T", role="Cam")
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        rec, look = by_name["rec"], by_name["look"]
        self.assertEqual((rec["exec_from_utc_s"], rec["exec_to_utc_s"], rec["end_kind"]),
                         (120.5, 145.5, "function_end"))
        # a state found by time is no state the request names: the landing ends it
        self.assertEqual(look["steps"][1][2], "time")
        self.assertEqual((look["exec_from_utc_s"], look["exec_to_utc_s"], look["end_kind"]),
                         (125.5, 136.0, "flight_end"))

    def test_a_reply_on_another_clock_is_not_found_by_order(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "req", 110.0, event_role="request", command="a")
        self.ctl(run, "rep", 110.1, event_role="response", result="1", clock="CAM")
        self.analyse()
        a = next(a for a in self.actions() if a["function_name"] == "a")
        self.assertEqual((a["link_state"], a["request_verdict"]), ("pending", "undetermined"))
        self.assertEqual(len(a["candidates"][0]["event_ids"]), 1)

    def test_link_keys_join_across_the_pair_without_time(self):
        aircraft, device = self.pair(boundaries=False)
        self.ctl(device, "send1", 110.0, event_role="request", command="x", link_key="K1", input_ref=INPUT_B)
        self.ctl(aircraft, "got1", 140.0, "aircraft", event_role="request", command="y", link_key="K1")
        self.ctl(device, "send2", 120.0, event_role="request", command="z", link_key="K2", input_ref=INPUT_B)
        self.ctl(aircraft, "act2", 145.0, "aircraft", event_role="action", action="DO", link_key="K2", role="Fc")
        self.analyse()
        joined = {a["steps"][0][0]: a for a in self.actions()}
        self.assertEqual(joined["send1"]["steps"][1], ("got1", "receive", "request_id", "request"))
        self.assertEqual(joined["send2"]["steps"][1], ("act2", "execute", "request_id", "start"))
        self.assertNotIn("got1", joined)
        self.assertNotIn("act2", joined)
        self.assertEqual(joined["send2"]["link_keys"], {"request_id": "K2"})

    def test_two_aircraft_requests_in_the_window_are_candidates(self):
        aircraft, device = self.pair(boundaries=True)
        self.ctl(device, "send", 110.0, event_role="request", command="go", params='{"cmd":7}', input_ref=INPUT_B)
        for name, utc_s in (("got1", 112.5), ("got2", 113.0)):
            self.ctl(aircraft, name, utc_s, "aircraft", event_role="request", command="basic_cmd", params='{"cmd":7}')
        self.analyse()
        go = next(a for a in self.actions() if a["function_name"] == "go")
        self.assertEqual((go["link_state"], go["request_verdict"]), ("pending", "undetermined"))
        self.assertEqual(len(go["candidates"][0]["event_ids"]), 2)

    def test_several_replies_or_a_reject_leave_the_execution_undetermined(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "req1", 110.0, event_role="request", command="a")
        self.ctl(run, "r1", 110.1, event_role="response", result="1")
        self.ctl(run, "r2", 110.2, event_role="response", result="1")
        self.ctl(run, "req2", 150.0, event_role="request", command="b")
        self.ctl(run, "r3", 150.1, event_role="response", result="0")
        self.common.record(run, "st", "android")           # accepted by time (issue #152): the reject still limits
        self.common.behavior(run, "st", utc_s=151.0, tracking_state="T", role="Cam")
        self.analyse()
        by_name = {a["function_name"]: a for a in self.actions()}
        a, b = by_name["a"], by_name["b"]
        self.assertEqual(b["confirmed_facts"]["status_report"][0]["accepted"], True)
        self.assertEqual((a["link_state"], a["request_verdict"], a["execute_verdict"]),
                         ("pending", "undetermined", "undetermined"))
        self.assertEqual(len(a["candidates"][0]["event_ids"]), 2)
        self.assertEqual(a["missing_links"][0], {"reason": "candidates", "step": "receive"})
        self.assertEqual((b["request_verdict"], b["execute_verdict"]), ("user_request", "undetermined"))
        self.assertEqual(b["missing_links"], [{"reason": "rejected", "step": "status_report"}, {"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertIsNone(self.rows("SELECT candidates FROM action WHERE function_name = 'b'")[0][0])

    def test_a_reported_action_has_its_own_chain_and_course(self):
        run = self.common.run("run-a")
        times = [100.0 + k for k in range(41)]
        for k, utc_s in enumerate(times):
            on_ground = 1 if utc_s in (100.0, 136.0, 137.0, 138.0, 139.0, 140.0) else 0
            self.keyed(run, f"p{k}", utc_s, "F", lat=37.0 + 0.00001 * k, height=float(min(k, 10)), on_ground=on_ground)
        self.ctl(run, "takeoff", 98.0, event_role="action", action="TAKEOFF", role="Fly")   # before the session
        self.ctl(run, "land", 130.0, event_role="action", action="LAND", role="Fly")
        self.analyse()
        self.assertIsNone(self.members()["takeoff"])
        by_name = {a["function_name"]: a for a in self.actions()}
        takeoff, land = by_name["TAKEOFF"], by_name["LAND"]
        self.assertEqual(takeoff["steps"], [("takeoff", "status_report", None, "start")])
        self.assertEqual((takeoff["link_state"], takeoff["request_verdict"], takeoff["execute_verdict"]),
                         ("unlinked", "undetermined", "undetermined"))
        self.assertEqual(takeoff["missing_links"], [{"reason": "no_request_record", "step": "request"},
                                                    {"reason": "no_common_column", "step": "internal_reason"},
                                                    {"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertEqual((takeoff["exec_from_utc_s"], takeoff["exec_to_utc_s"], takeoff["end_kind"]),
                         (98.0, 130.0, "function_end"))
        movement = takeoff["movement"]
        self.assertEqual((movement["points"], movement["height_change_m"], movement["height_ref"]),
                         (31, 10.0, "relative"))
        self.assertAlmostEqual(movement["path_m"], 30 * 1.11, delta=0.5)
        self.assertEqual(takeoff["position_gap"], 0)
        self.assertEqual((land["exec_from_utc_s"], land["exec_to_utc_s"], land["end_kind"]), (130.0, 136.0, "flight_end"))

    def test_a_break_in_the_track_marks_a_position_gap(self):
        run = self.common.run("run-a")
        for k, utc_s in enumerate([100.0 + k for k in range(10)] + [120.0 + k for k in range(10)]):
            self.keyed(run, f"p{k}", utc_s, "F", lat=37.0 + 0.00001 * k)
        self.ctl(run, "go", 101.0, event_role="action", action="GO", role="Fly")
        self.ctl(run, "stop", 125.0, event_role="action", action="STOP", role="Fly")
        self.analyse()
        go = next(a for a in self.actions() if a["function_name"] == "GO")
        self.assertEqual((go["exec_to_utc_s"], go["end_kind"], go["position_gap"]), (125.0, "function_end", 1))

    def test_control_input_during_an_execution_is_a_confirmed_fact(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "go", 110.0, event_role="action", action="GO", role="Fly")
        for number, utc_s in enumerate((90.0, 94.0, 98.0, 102.0, 106.0, 110.5, 114.0)):   # begins before the session
            self.ctl(run, f"rc{number}", utc_s, event_role="control_input", role="Rc", stick=(0.0, 0.0, 0.0, 0.0))
        self.analyse()
        go = next(a for a in self.actions() if a["function_name"] == "GO")
        self.assertEqual([(fact["utc_s"], fact["until_utc_s"]) for fact in go["confirmed_facts"]["control_input"]],
                         [(90.0, 114.0)])

    def test_the_next_request_of_the_same_function_ends_the_execution(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "on", 110.0, event_role="request", command="ai", params='{"code":6}')
        self.ctl(run, "on-ok", 110.1, event_role="response", result="1")
        for number, utc_s in enumerate((111.0, 113.0, 115.0, 117.0, 119.0, 121.0)):   # one value, written on
            self.common.record(run, f"t{number}", "android")
            self.common.behavior(run, f"t{number}", utc_s=utc_s, tracking_state="T", role="Cam")
        self.ctl(run, "off", 118.0, event_role="request", command="ai", params='{"code":0}')
        self.analyse()
        on = next(a for a in self.actions() if a["steps"][0][0] == "on")
        self.assertEqual((on["exec_from_utc_s"], on["exec_to_utc_s"], on["end_kind"]), (111.0, 118.0, "function_end"))

    def test_a_capture_start_is_ended_by_its_own_end_a_named_end_or_the_only_end_after_it(self):
        c = self.common
        run = c.run("run-a")
        for key, lo in (("S1", 100.0), ("S2", 200.0), ("S3", 300.0), ("S4", 400.0)):
            self.keyed(run, f"{key}-0", lo, key, platform="aircraft")
            self.keyed(run, f"{key}-1", lo + 20.0, key, platform="aircraft")
        for name, start, end, media_id, file_name in (
                ("own", 101.0, 119.0, "M1", None),                         # S1: start and end in one row
                ("named", 201.0, None, "M2", None), ("named-end", None, 219.0, "M2", None),
                ("ordered", 301.0, None, "M3", None), ("ordered-end", None, 319.0, None, "F3.MP4"),
                ("two", 401.0, None, "M4", None), ("two-a", None, 410.0, None, "A.MP4"), ("two-b", None, 415.0, None, "B.MP4")):
            c.record(run, name, "aircraft")
            c.media(run, name, start, end, media_id=media_id, file_name=file_name, media_type="video")
        self.analyse()
        captures = {a["steps"][0][0]: a for a in self.actions()}
        self.assertEqual((captures["own"]["exec_to_utc_s"], captures["own"]["end_kind"], captures["own"]["link_state"]),
                         (119.0, "capture_end", "unlinked"))
        self.assertEqual(captures["named"]["steps"][1], ("named-end", "execute", "function", "capture"))
        self.assertEqual(captures["named"]["exec_to_utc_s"], 219.0)
        self.assertEqual(captures["ordered"]["steps"][1], ("ordered-end", "execute", "order", "capture"))
        self.assertEqual(captures["ordered"]["link_state"], "linked")
        self.assertEqual(captures["two"]["link_state"], "pending")
        self.assertEqual(len(captures["two"]["candidates"][0]["event_ids"]), 2)
        self.assertEqual(self.events()["own"], [("capture", "video", "M1", "confirmed", None, None)])

    def test_events_outside_every_session_join_the_nearest_session_of_their_file_and_the_trace_names_the_records(self):
        run = self.common.run("run-a")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.ctl(run, "far", 300.0, event_role="action", action="GO", role="Fly", file_ref=FILE_2)
        self.ctl(run, "ground", 290.0, event_role="action", action="GO", role="Fly")   # the file of the session
        self.ctl(run, "edge", 203.0, event_role="action", action="GO", role="Fly", file_ref=FILE_2)   # within 5 s
        self.ctl(run, "near", 110.0, event_role="action", action="GO", role="Fly")
        self.analyse()
        self.assertEqual(self.rows("SELECT count(*), count(action_id) FROM event")[0], (4, 3))
        self.assertEqual({a["steps"][0][0] for a in self.actions()}, {"near", "edge", "ground"})
        action_id = self.actions()[0]["action_id"]
        from cerberus_engine.analysis.trace import Tracer
        with Tracer(self.analysis, self.common.path, []) as tracer:
            records = tracer.records_of("action", action_id)
        self.assertEqual(len(records), 1)

    def acquired(self):
        return json.loads(self.rows("SELECT acquisition FROM analysis_run")[0][0])[PLUGIN]

    def asked(self, run, names, utc_s, platform, *, input_ref=INPUT_A):
        """A request, its reply 0.1 s later, and a state naming it 0.5 s later that ends 10 s later."""
        request, reply, state, state2 = names
        self.ctl(run, request, utc_s, platform, input_ref, event_role="request", command="go", params='{"cmd":7}')
        self.ctl(run, reply, utc_s + 0.1, platform, input_ref, event_role="response", result="1")
        self.ctl(run, state, utc_s + 0.5, platform, input_ref, event_role="command_state", state='{"cmd":7}', role="Fc")
        self.ctl(run, state2, utc_s + 10.0, platform, input_ref, event_role="command_state", state='{"cmd":0}',
                 role="Fc")

    def test_aircraft_records_alone_do_not_show_who_sent_a_request(self):
        run = self.common.run("run-air")
        self.keyed(run, "s0", 100.0, "F", platform="aircraft")
        self.keyed(run, "s1", 200.0, "F", platform="aircraft")
        self.asked(run, ("got", "ok", "st", "st2"), 110.0, "aircraft")
        self.common.media(run, self.common.record(run, "video", "aircraft"), 130.0, 140.0, media_type="video")
        self.ctl(run, "got2", 150.0, "aircraft", event_role="request", command="look")      # no reply, no step
        self.analyse()
        acquired = self.acquired()
        self.assertEqual(acquired["condition"], "aircraft_only")
        self.assertEqual(acquired["unavailable"], {"session_link": "device_not_acquired",
                                                   "clock_offset": "device_not_acquired",
                                                   "request_stage": "device_not_acquired"})
        self.assertEqual(self.rows("SELECT count(*) FROM session_link"), [(0,)])
        by_first = {a["steps"][0][0]: a for a in self.actions()}
        go, video = by_first["got"], by_first["video"]
        # the request the aircraft recorded is what it received; the chain and its course stay
        self.assertEqual(go["steps"], [("got", "receive", None, "request"), ("ok", "receive", "order", "approve"),
                                       ("st", "state_change", "function", "state_change")])
        self.assertEqual((go["link_state"], go["request_verdict"], go["execute_verdict"]),
                         ("linked", "undetermined", "undetermined"))
        self.assertEqual(go["missing_links"], [{"reason": "device_not_acquired", "step": "request"}])
        self.assertEqual((go["exec_from_utc_s"], go["exec_to_utc_s"], go["end_kind"]), (110.5, 120.0, "function_end"))
        self.assertEqual(go["acquisition"], "aircraft_only")
        self.assertEqual(video["steps"], [("video", "execute", None, "capture")])
        self.assertEqual(video["missing_links"], [{"reason": "device_not_acquired", "step": "request"},
                                                  {"reason": "no_common_column", "step": "internal_reason"}])
        # the request the aircraft recorded is the receive stage: no reply leaves no receive item
        self.assertEqual(by_first["got2"]["missing_links"], [{"reason": "device_not_acquired", "step": "request"},
                                                             {"reason": "no_execution_record", "step": "execute"}])

    def test_device_records_alone_are_judged_up_to_what_the_device_received(self):
        run = self.common.run("run-dev")
        self.keyed(run, "s0", 100.0, "F")
        self.keyed(run, "s1", 200.0, "F")
        self.asked(run, ("send", "ok", "st", "st2"), 110.0, "android")
        self.ctl(run, "land", 150.0, event_role="action", action="LAND", role="Fly")
        self.common.media(run, self.common.record(run, "clip", "android"), 160.0, 170.0, media_type="video")
        self.analyse()
        acquired = self.acquired()
        self.assertEqual(acquired["condition"], "device_only")
        self.assertEqual(acquired["unavailable"], {"session_link": "aircraft_not_acquired",
                                                   "clock_offset": "aircraft_not_acquired",
                                                   "aircraft_execution": "aircraft_not_acquired"})
        by_first = {a["steps"][0][0]: a for a in self.actions()}
        go, land, clip = by_first["send"], by_first["land"], by_first["clip"]
        # what the device recorded of the aircraft is a status report; the aircraft's own execution is missing
        self.assertEqual(go["steps"], [("send", "request", None, "request"), ("ok", "receive", "order", "approve"),
                                       ("st", "status_report", "function", "state_change")])
        self.assertEqual((go["request_verdict"], go["execute_verdict"]), ("user_request", "user_request"))
        self.assertEqual(go["missing_links"], [{"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertEqual(sorted(go["confirmed_facts"]), ["receive", "request", "status_report"])
        self.assertEqual((go["exec_from_utc_s"], go["exec_to_utc_s"], go["end_kind"]), (110.5, 120.0, "function_end"))
        self.assertEqual(land["steps"], [("land", "status_report", None, "start")])
        self.assertEqual(land["missing_links"], [{"reason": "no_request_record", "step": "request"},
                                                 {"reason": "no_common_column", "step": "internal_reason"},
                                                 {"reason": "aircraft_not_acquired", "step": "execute"}])
        self.assertEqual(clip["steps"], [("clip", "status_report", None, "capture")])

    def test_a_session_without_a_linked_session_of_the_other_side_names_that_link_as_missing(self):
        aircraft, device = self.common.run("run-air"), self.common.run("run-dev", input_ref=INPUT_B, parse_run=2)
        for name, utc_s in (("a0", 100.0), ("a1", 200.0)):
            self.keyed(aircraft, name, utc_s, "A", platform="aircraft")
        for name, utc_s in (("d0", 1000.0), ("d1", 1100.0)):        # another flight: no pair
            self.keyed(device, name, utc_s, "D", input_ref=INPUT_B)
        self.asked(aircraft, ("got", "ok", "st", "st2"), 110.0, "aircraft")
        self.asked(device, ("send", "ok2", "dst", "dst2"), 1010.0, "android", input_ref=INPUT_B)
        self.analyse()
        self.assertEqual((self.acquired()["condition"], self.acquired()["unavailable"]), ("both", {}))
        self.assertEqual(self.rows("SELECT count(*) FROM session_link"), [(0,)])
        by_first = {a["steps"][0][0]: a for a in self.actions()}
        got, send = by_first["got"], by_first["send"]
        self.assertEqual((got["acquisition"], got["request_verdict"], got["execute_verdict"], got["missing_links"]),
                         ("aircraft_only", "undetermined", "undetermined",
                          [{"reason": "no_linked_device_session", "step": "request"}]))
        self.assertEqual((send["acquisition"], send["execute_verdict"], send["missing_links"], send["steps"][2][1]),
                         ("device_only", "user_request", [{"reason": "no_linked_aircraft_session", "step": "execute"}],
                          "status_report"))

    def test_records_of_no_confirmed_platform_leave_both_stages_undetermined(self):
        run = self.common.run("run-x")
        self.keyed(run, "s0", 100.0, "F", platform=None)
        self.keyed(run, "s1", 200.0, "F", platform=None)
        self.ctl(run, "q", 110.0, None, event_role="request", command="go")
        self.ctl(run, "ok", 110.1, None, event_role="response", result="1")
        self.ctl(run, "q2", 150.0, None, event_role="request", command="look")
        self.analyse()
        acquired = self.acquired()
        self.assertIsNone(acquired["condition"])
        self.assertEqual(acquired["unavailable"], dict.fromkeys(
            ("session_link", "clock_offset", "request_stage", "aircraft_execution"), "platform_unconfirmed"))
        by_first = {a["steps"][0][0]: a for a in self.actions()}
        go = by_first["q"]
        # which side recorded the request is unknown: a missing reply is still named
        self.assertEqual(by_first["q2"]["missing_links"], [{"reason": "platform_unconfirmed", "step": "request"},
                                                           {"reason": "no_reply", "step": "receive"},
                                                           {"reason": "no_execution_record", "step": "execute"}])
        self.assertEqual(go["steps"], [("q", "request", None, "request"), ("ok", "receive", "order", "approve")])
        self.assertEqual((go["acquisition"], go["request_verdict"], go["execute_verdict"]),
                         (None, "undetermined", "undetermined"))
        self.assertEqual(go["missing_links"], [{"reason": "platform_unconfirmed", "step": "request"},
                                               {"reason": "no_execution_record", "step": "execute"}])


CONTAINER = bytes([10]) * 16


class ObservationTest(EngineCase):
    """State intervals, the raw control axes and the flow of a session (issue #167)."""

    def stated(self, run, name, utc_s, *, clock="UTC", platform="android", input_ref=INPUT_A, **columns):
        """A record with one behavior row at a UTC time of a clock."""
        self.common.record(run, name, platform, input_ref=input_ref)
        self.common.behavior(run, name, utc_s=utc_s, clock=clock, **columns)

    def rc(self, run, name, utc_s, stick, *, clock="UTC"):
        self.common.record(run, name, "android")
        self.common.control(run, name, utc_s, event_role="control_input", role="Rc", stick=stick, clock=clock)

    def intervals(self):
        """first record -> (last record, records, repeated_times, widest_step_s, ended_by, next record, from_at,
        to_at, next_at) of each state interval."""
        rows = self.rows("""SELECT n.source_record_id, u.source_record_id, i.records, i.repeated_times,
                                   i.widest_step_s, i.ended_by, x.source_record_id, i.from_at, i.to_at, i.next_at
                            FROM state_interval i JOIN event e ON e.event_id = i.event_id
                            JOIN norm_record n ON n.record_id = e.record_id
                            JOIN norm_record u ON u.record_id = i.until_record_id
                            LEFT JOIN event f ON f.event_id = i.next_event_id
                            LEFT JOIN norm_record x ON x.record_id = f.record_id""")
        return {row[0]: row[1:] for row in rows}

    def axes(self):
        return self.rows("""SELECT n.source_record_id, a.axis, a.records, a.repeated_times, a.min_value, a.max_value,
                                   a.first_value, a.last_value, a.distinct_values, a.changes, a.activity
                            FROM control_input_axis a JOIN event e ON e.event_id = a.event_id
                            JOIN norm_record n ON n.record_id = e.record_id ORDER BY 1, 2""")

    def flow(self, session_id, timeline="utc"):
        """(seq, from_at, to_at, kind, item, first record, last record, reading) of a session's flow on a timeline."""
        return self.rows("""SELECT f.seq, f.from_at, f.to_at, f.kind, f.item, n.source_record_id, u.source_record_id,
                                   f.reading
                            FROM session_flow f JOIN norm_record n ON n.record_id = f.record_id
                            JOIN norm_record u ON u.record_id = f.until_record_id
                            WHERE f.session_id = ? AND f.timeline = ? ORDER BY f.seq""", session_id, timeline)

    def test_a_state_interval_keeps_what_was_observed_of_a_value_and_how_it_ended(self):
        from cerberus_engine.analysis.trace import Tracer
        run = self.common.run("run-a")
        for name, utc_s, value in (("a1", 100.0, "A"), ("a2", 101.0, "A"), ("a3", 101.0, "A"), ("b1", 103.0, "B"),
                                   ("b2", 104.0, "B"), ("b3", 110.0, "B"), ("c1", 120.0, "C")):
            self.stated(run, name, utc_s, tracking_state=value, role="Cam")

        summary = self.analyse()

        # a3 has the time of a2; b3 comes 6 s after b2, and c1 10 s after b3: the source was silent in between
        self.assertEqual(self.intervals(), {
            "a1": ("a3", 3, 1, 1.0, "changed", "b1", 100.0, 101.0, 103.0),
            "b1": ("b2", 2, 0, 1.0, "gap", "b3", 103.0, 104.0, 110.0),
            "b3": ("b3", 1, 0, 0.0, "gap", "c1", 110.0, 110.0, 120.0),
            "c1": ("c1", 1, 0, 0.0, "stream_end", None, 120.0, 120.0, None)})
        self.assertEqual(summary.state_intervals, {"changed": 1, "gap": 2, "stream_end": 1})
        self.assertEqual(self.rows("SELECT DISTINCT timeline, clock FROM state_interval"),
                         [("utc", f"{INPUT_A.hex()}:UTC")])
        # states without a request are observations: no request, no execution and no action is made of them
        self.assertEqual((summary.actions, self.rows("SELECT count(*) FROM action")), ({}, [(0,)]))
        ids = self.record_ids()
        (first,) = self.rows("SELECT event_id FROM event WHERE record_id = ?", ids["a1"])[0]
        with Tracer(self.analysis, self.common.path, []) as tracer:
            self.assertEqual(tracer.records_of("state_interval", first),
                             [("state_first", ids["a1"]), ("state_last", ids["a3"]), ("state_next", ids["b1"])])

    def test_a_request_for_the_value_and_a_reset_end_an_interval_and_a_reset_parts_control_input(self):
        c = self.common
        run = c.run("run-a")
        self.stated(run, "f1", 200.0, flight_mode="FOLLOW", role="App")
        c.record(run, "ask", "android")
        c.control(run, "ask", 201.0, event_role="request", command="set_mode", params='"FOLLOW"')
        self.stated(run, "f2", 202.0, flight_mode="FOLLOW", role="App")
        # records with a UTC time that also hold the seconds of one counter, which goes back before the third
        for name, utc_s, seconds in (("r1", 300.0, 50.0), ("r2", 301.0, 51.0), ("r3", 302.0, 2.0)):
            self.stated(run, name, utc_s, tracking_state="T", role="Cam")
            c.sample(run, name, None, elapsed=("boot_elapsed_s", seconds))
        for name, utc_s, seconds in (("i1", 400.0, 60.0), ("i2", 401.0, 61.0), ("i3", 402.0, 3.0)):
            self.rc(run, name, utc_s, (1.0, 1.0, 1.0, 1.0))
            c.sample(run, name, None, elapsed=("boot_elapsed_s", seconds))

        self.analyse()

        found = self.intervals()
        self.assertEqual(found["f1"][:6], ("f1", 1, 0, 0.0, "asked_again", "f2"))
        self.assertEqual(found["r1"][:6], ("r2", 2, 0, 1.0, "reset", "r3"))
        self.assertEqual(found["r3"][:6], ("r3", 1, 0, 0.0, "stream_end", None))
        self.assertEqual([row[:3] for row in self.axes() if row[1] == "aileron"],
                         [("i1", "aileron", 2), ("i3", "aileron", 1)])

    def test_two_utc_clocks_of_one_source_are_two_streams(self):
        run = self.common.run("run-a")
        for name, utc_s, clock, value in (("u1", 100.0, "UTC", "A"), ("k1", 101.0, "CAM", "B"),
                                          ("u2", 102.0, "UTC", "A"), ("k2", 103.0, "CAM", "B")):
            self.stated(run, name, utc_s, clock=clock, tracking_state=value, role="Cam")
        for name, utc_s, clock in (("x1", 100.0, "UTC"), ("y1", 101.0, "CAM"), ("x2", 102.0, "UTC")):
            self.rc(run, name, utc_s, (1.0, 2.0, 3.0, 4.0), clock=clock)

        self.analyse()

        # read as one stream the values would alternate, four changes that no clock shows
        self.assertEqual({name: row[:2] + row[4:6] for name, row in self.intervals().items()},
                         {"u1": ("u2", 2, "stream_end", None), "k1": ("k2", 2, "stream_end", None)})
        self.assertEqual(self.rows("SELECT clock FROM state_interval ORDER BY 1"),
                         [(f"{INPUT_A.hex()}:CAM",), (f"{INPUT_A.hex()}:UTC",)])
        self.assertEqual([row[:3] for row in self.axes() if row[1] == "aileron"],
                         [("x1", "aileron", 2), ("y1", "aileron", 1)])

    def test_control_axes_keep_the_raw_values_of_a_stretch_and_give_no_activity(self):
        run = self.common.run("run-a")
        sticks = ((100.0, (512.0, 512.0, 512.0, None)), (101.0, (512.0, 600.0, 512.0, None)),
                  (101.0, (512.0, 600.0, 512.0, None)), (102.0, (512.0, 512.0, 300.0, None)),
                  (110.0, (0.0, 0.0, 0.0, None)))
        for number, (utc_s, stick) in enumerate(sticks):
            self.rc(run, f"rc{number}", utc_s, stick)

        summary = self.analyse()

        # the aileron never moves from 512: a constant, which COMMON does not call neutral. No axis has an activity
        self.assertEqual(self.axes(), [
            ("rc0", "aileron", 4, 1, 512.0, 512.0, 512.0, 512.0, 1, 0, "undetermined"),
            ("rc0", "elevator", 4, 1, 512.0, 600.0, 512.0, 512.0, 2, 2, "undetermined"),
            ("rc0", "throttle", 4, 1, 300.0, 512.0, 512.0, 300.0, 2, 1, "undetermined"),
            ("rc4", "aileron", 1, 0, 0.0, 0.0, 0.0, 0.0, 1, 0, "undetermined"),
            ("rc4", "elevator", 1, 0, 0.0, 0.0, 0.0, 0.0, 1, 0, "undetermined"),
            ("rc4", "throttle", 1, 0, 0.0, 0.0, 0.0, 0.0, 1, 0, "undetermined")])     # no rudder value, no row
        self.assertEqual((summary.control_axes, summary.events, summary.actions), (6, {"control_input": 2}, {}))

    def test_the_flow_of_a_session_puts_its_items_in_order_on_each_timeline(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        run = c.run("run-a")
        for name, utc_s, lat, height, ground in (("p0", 100.0, 37.0, 0.0, 1), ("p1", 101.0, 37.0001, 1.0, 0),
                                                 ("p2", 102.0, 37.0002, 9.0, 0), ("p3", 110.0, 37.0003, 3.0, 0),
                                                 ("p4", 111.0, 37.0003, 0.0, 1)):
            c.record(run, name, "android")
            c.sample(run, name, utc_s, role="State", key="F", lat=lat, lon=127.0, height=height,
                     height_ref="takeoff_relative", origin="second" if name == "p2" else "takeoff")
            c.behavior(run, name, on_ground=ground)
        for name, utc_s, mode in (("m1", 101.5, "7"), ("m2", 103.0, "7"), ("m3", 104.0, "1")):
            self.stated(run, name, utc_s, flight_mode=mode, role="App")
        self.rc(run, "rc1", 102.5, (1.0, 0.0, 0.0, 0.0))
        self.rc(run, "rc2", 103.5, (2.0, 0.0, 0.0, 0.0))
        self.stated(run, "w1", 105.0, warning='"GNSS weak"')
        self.stated(run, "w2", 106.0, warning="[1]", quality=EventActionTest.bits([1], ("A0", [])))
        c.record(run, "rel", "android")                                      # of the flight, on a counter only
        c.sample(run, "rel", None, elapsed=("boot_elapsed_s", 5.0), key="F")
        c.behavior(run, "rel", tracking_state="T", role="Cam")

        summary = self.analyse()

        ((session_id,),) = self.rows("SELECT session_id FROM flight_session")
        utc = self.flow(session_id)
        self.assertEqual([row[1:] for row in utc], [
            (100.0, 100.0, "boundary", "key_start", "p0", "p0", "confirmed"),
            (100.0, 102.0, "track_segment", "segment", "p0", "p2", "confirmed"),
            (100.0, 100.0, "event", "state_change", "p0", "p0", "confirmed"),
            (101.0, 101.0, "boundary", "takeoff", "p1", "p1", "confirmed"),
            (101.0, 102.0, "event", "state_change", "p1", "p2", "confirmed"),     # p3 comes 8 s later: a new interval
            (101.5, 103.0, "event", "state_change", "m1", "m2", "unknown"),
            (102.5, 103.5, "event", "control_input", "rc1", "rc2", "unknown"),
            (104.0, 104.0, "event", "state_change", "m3", "m3", "unknown"),
            (105.0, 105.0, "event", "warning", "w1", "w1", "unknown"),
            (106.0, 106.0, "warning_interval", "A0", "w2", "w2", "reference"),     # not its observation as well
            (110.0, 111.0, "track_segment", "segment", "p3", "p4", "confirmed"),
            (110.0, 110.0, "event", "state_change", "p3", "p3", "confirmed"),
            (111.0, 111.0, "boundary", "key_end", "p4", "p4", "confirmed"),      # two boundaries of one record: by name
            (111.0, 111.0, "boundary", "landing", "p4", "p4", "confirmed"),
            (111.0, 111.0, "event", "state_change", "p4", "p4", "confirmed")])
        self.assertEqual([row[0] for row in utc], list(range(len(utc))))
        # the record on a counter is a flow of its own: its seconds are compared with no UTC time
        (clock,) = self.rows("SELECT rel_clock FROM norm_record WHERE source_record_id = 'rel'")[0]
        self.assertEqual(self.flow(session_id, clock),
                         [(0, 5.0, 5.0, "event", "state_change", "rel", "rel", "unknown")])
        details = {row[0]: json.loads(row[1]) for row in self.rows(
            "SELECT f.item || ':' || n.source_record_id, f.detail FROM session_flow f "
            "JOIN norm_record n ON n.record_id = f.record_id WHERE f.detail IS NOT NULL")}
        first = details["segment:p0"]
        self.assertEqual((first["segment_no"], first["points"], first["break_before"]), (0, 3, None))
        self.assertAlmostEqual(first["path_m"], 2e-4 * math.pi * 6_371_000.0 / 180.0, delta=0.1)
        self.assertEqual(first["straight_m"], first["path_m"])
        # p2 states its height from another origin: it is a point of the segment and none of its heights
        self.assertEqual(first["height"], {"height_ref": "relative", "first_m": 0.0, "last_m": 1.0,
                                           "min_m": 0.0, "max_m": 1.0, "points": 2})
        self.assertEqual(details["segment:p3"]["break_before"], "gap")
        self.assertEqual((details["key_start:p0"], sorted(d["session"] for name, d in details.items()
                                                          if name.endswith(":p4") and "session" in d)),
                         ({"session": "start"}, ["end"]))
        self.assertEqual(self.rows("SELECT DISTINCT placed_by, shift_s, time_error_s, link_id FROM session_flow"),
                         [("own_clock", 0.0, 0.0, None)])
        self.assertEqual(summary.flow_items, {"boundary": 4, "track_segment": 2, "event": 9, "warning_interval": 1})
        # the flow adds no event and no action: ten events, nine of them items (not the warning whose bits were read)
        self.assertEqual((sum(summary.events.values()), summary.actions), (10, {}))
        ids = self.record_ids()
        (segment,) = self.rows("SELECT flow_id FROM session_flow WHERE kind = 'track_segment' AND seq = 1")[0]
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("session_flow", segment),
                             [("flow_first", ids["p0"]), ("flow_last", ids["p2"])])

    def test_a_linked_pair_with_an_offset_puts_the_device_items_on_the_aircraft_clock(self):
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0),
                    input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1098.5, 1108.5),
                    input_ref=INPUT_B, key="K1")
        self.stated(phone, "pm", 1050.0, input_ref=INPUT_B, flight_mode="7", role="App")
        self.flight(phone, "android", ("q0", "q1", "q2", "q3"), (9000.0, 9010.0, 9100.0, 9110.0),
                    input_ref=INPUT_B, file_ref=FILE_3)                          # another flight, linked to nothing

        self.analyse()

        ((link_id, offset),) = self.rows("SELECT link_id, offset_s FROM session_link WHERE state = 'linked'")
        self.assertEqual(offset, 1.75)
        rows = self.rows("""SELECT s.source_type, f.placed_by, f.link_id, f.shift_s, f.time_error_s, f.from_at
                            FROM session_flow f JOIN flight_session s ON s.session_id = f.session_id
                            JOIN norm_record n ON n.record_id = f.record_id
                            WHERE n.source_record_id = 'pm' ORDER BY 1""")
        # on the aircraft clock the phone's state is its time plus the offset. The offset lies between the paired
        # boundaries, whose records are 10 s after the ones before: that is the error the clock relation gives it
        self.assertEqual(rows, [("aircraft", "link_offset", link_id, 1.75, 9.75, 1051.75),
                                ("android", "own_clock", None, 0.0, 0.0, 1050.0)])
        placed = self.rows("""SELECT s.source_type, s.group_key, count(*) FROM session_flow f
                              JOIN flight_session s ON s.session_id = f.session_id
                              WHERE f.placed_by = 'link_offset' GROUP BY 1, 2""")
        self.assertEqual([row[:2] for row in placed], [("aircraft", "K1")])     # only the linked pair shares a flow
        order = self.rows("""SELECT n.source_record_id FROM session_flow f
                             JOIN flight_session s ON s.session_id = f.session_id
                             JOIN norm_record n ON n.record_id = f.record_id
                             WHERE s.source_type = 'aircraft' AND f.kind = 'event' AND f.item = 'state_change'
                             ORDER BY f.seq""")
        self.assertEqual([name for (name,) in order], ["p0", "a0", "p1", "a1", "pm", "a2", "p2", "a3", "p3"])


def uid(name):
    """A COMMON id as the stored ones are: a UUID. The contract of issue #171 names runs, records and bases by them."""
    return str(uuid.uuid5(uuid.NAMESPACE_OID, name))


class ContractCase(EngineCase):
    """Rows that carry the contract common.observations.v1 (issue #171)."""

    COLUMNS = ("control_aileron", "control_elevator", "control_throttle", "control_rudder")

    def setUp(self):
        super().setUp()
        self.names = {}

    def rec(self, run, name, platform, **options):
        """A source record whose id is a UUID; results are read back by its name (named)."""
        self.names[uid(name)] = name
        return self.common.record(run, uid(name), platform, **options)

    def named(self, rows):
        return [tuple(self.names.get(value, value) if isinstance(value, str) else value for value in row)
                for row in rows]

    @staticmethod
    def ref(run, name, field, file_ref=FILE_1):
        return {"common_run_id": run, "source_record_id": uid(name), "source_file_ref": str(uuid.UUID(bytes=file_ref)),
                "field_path": field, "locator_space": "source_bytes", "field_locator": {"offset": 0, "length": 4}}

    def item(self, run, name, quantity, value, *, clock="UTC", reference=("unknown", None, "unconfirmed"),
             file_ref=FILE_1, **members):
        """One measurement of a row of record name, whose time is on the time basis variant clock."""
        found = {"measurement_id": quantity, "quantity": quantity, "value": value, "unit": "m",
                 "value_kind": "reported", "reference": dict(zip(("kind", "key", "status"), reference)),
                 "basis": {"kind": "source_layout_verified", "evidence": {"layout": "test"}},
                 "source_refs": [self.ref(run, name, quantity, file_ref)],
                 "time_ref": {"common_run_id": run, "source_record_id": uid(name),
                              "time_basis_id": self.common.basis_id(run, "time", clock), "kind": "sensor_sample",
                              "status": "available", "reason": None}}
        found.update(members)
        return found

    @staticmethod
    def envelope(measurements=(), required=(), definitions=None, diagnostics=(), version="common.observations.v1"):
        """The quality_json of a row that carries an envelope beside its columns."""
        return {"common_observations": {
            "schema_version": version, "measurements": list(measurements),
            "control_axes": {"required_axes": list(required), "definitions": definitions or {}},
            "diagnostics": list(diagnostics)}}

    def definition(self, run, name, column, *, band=(500, 524), limits=(0, 1023), configuration="mode2",
                   sequence=(0, None)):
        ground = {"kind": "reference_sdk_verified", "evidence": {"sdk": "test"}}
        unconfirmed = {"kind": "unconfirmed", "evidence": {"reason": "not verified"}}
        return {"definition_id": "rc.v1", "unit": "raw", "minimum": limits[0], "maximum": limits[1],
                "neutral_band": None if band is None else list(band), "direction": None,
                "basis": {"unit": ground, "range": ground, "neutral_band": unconfirmed if band is None else ground,
                          "direction": unconfirmed},
                "scope": {"source_input_ref": str(uuid.UUID(bytes=INPUT_A)),
                          "source_file_ref": str(uuid.UUID(bytes=FILE_1)), "profile_id": "test.profile",
                          "profile_revision": "1", "configuration_key": configuration,
                          "from_sequence": sequence[0], "until_sequence": sequence[1]},
                "source_refs": [self.ref(run, name, column)]}

    def rc(self, run, name, utc_s, stick, definitions="all", required=None, **options):
        """A control input row. definitions: 'all' for one definition per axis, None for a row without an envelope,
        or the definitions object itself; required names the axes the row requires (all four by default)."""
        self.rec(run, name, "android")
        if definitions == "all":
            definitions = {column: self.definition(run, name, column, **options) for column in self.COLUMNS}
        quality = None if definitions is None else self.envelope(
            required=self.COLUMNS if required is None else required, definitions=definitions)
        self.common.control(run, uid(name), utc_s, event_role="control_input", role="Rc", stick=stick, quality=quality)

    def diagnostics(self):
        return set(self.named(self.rows(
            """SELECT d.origin, d.part, d.subject, d.code, d.reason, d.records, n.source_record_id
               FROM observation_diagnostic d JOIN norm_record n ON n.record_id = d.first_record_id""")))



class ContractTest(ContractCase):
    """What the engine reads under the contract common.observations.v1 (issue #171)."""

    def test_measurements_are_kept_in_series_of_values_that_may_be_compared(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        air = c.run(uid("run-air"), plugin="fimi_x8_se")
        distances = (0.0, 10.0, 148.16, 148.16, 0.0)
        home = ("home", None, "unconfirmed")
        for number, (utc_s, ground) in enumerate(((100.0, 1), (101.0, 0), (102.0, 0), (102.0, 0), (104.0, 1))):
            name = f"a{number}"
            self.rec(air, name, "aircraft")
            items = [self.item(air, name, "distance_from_home", distances[number], reference=home),
                     self.item(air, name, "height", float(number))]
            if number == 2:     # the same field read against a reference the plugin supports: another series
                items.append(self.item(air, name, "height", 2.0, measurement_id="height_takeoff",
                                       reference=("takeoff", "takeoff-1", "supported")))
                # and against another reference on the same grounds: the reference alone parts two series
                items.append(self.item(air, name, "height", 50.0, measurement_id="height_msl",
                                       reference=("msl", None, "unconfirmed")))
                # and a height another field reports: the field alone parts two series
                items.append(self.item(air, name, "height", 7.0, measurement_id="height_baro",
                                       source_refs=[self.ref(air, name, "baro_alt")]))
            if number == 4:     # a value whose time the plugin could not resolve
                items.append(self.item(air, name, "travelled_distance", 300.0, time_ref={
                    "common_run_id": air, "source_record_id": uid(name), "time_basis_id": None, "kind": "unknown",
                    "status": "unavailable", "reason": "no_common_time"}))
            c.sample(air, uid(name), utc_s, role="State", key="F", quality=self.envelope(items))
            c.behavior(air, uid(name), on_ground=ground)
        fields = ("acc1_x", "acc1_y", "acc1_z")
        norm = self.item(air, "a1", "acceleration_norm", 1.02, unit="g", value_kind="derived",
                         measurement_id="imu1.norm", reference=("sensor", "imu1", "supported"),
                         source_refs=[self.ref(air, "a1", field) for field in fields],
                         derivation={"algorithm": "euclidean_norm.v1", "parameters": {"components": list(fields)}})
        c.behavior(air, uid("a1"), occurrence=1, utc_s=101.0, tracking_state="T", role="Imu",
                   quality=self.envelope([norm]))
        app = c.run(uid("run-app"), input_ref=INPUT_B, parse_run=2)     # another plugin and input: never one series
        for name, utc_s, clock, value in (("p0", 100.0, "UTC", 5.0), ("p1", 101.0, "UTC", 6.0), ("k0", 101.0, "CAM", 7.0)):
            # p1 is in another file: a home that has no key is not the home of two files
            file_ref = FILE_2 if name == "p1" else FILE_1
            self.rec(app, name, "android", input_ref=INPUT_B, file_ref=file_ref)
            item = self.item(app, name, "distance_from_home", value, clock=clock, reference=home, file_ref=file_ref)
            c.behavior(app, uid(name), utc_s=utc_s, clock=clock, flight_mode="M", role="App",
                       quality=self.envelope([item]))

        summary = self.analyse()

        rows = self.named(self.rows(
            """SELECT s.quantity, s.value_kind, s.reference_kind, s.reference_key, s.reference_status, s.time_status,
                      s.timeline, s.clock, s.samples, s.repeated_times, s.first_value, s.last_value, s.min_value,
                      s.max_value, x.source_record_id, f.source_type, s.source_fields
               FROM measurement_series s JOIN norm_record x ON x.record_id = s.max_record_id
               LEFT JOIN flight_session f ON f.session_id = s.session_id ORDER BY 1, 3, 8, 9, 11"""))
        a_clock, b_clock, cam = f"{INPUT_A.hex()}:UTC", f"{INPUT_B.hex()}:UTC", f"{INPUT_B.hex()}:CAM"
        self.assertEqual(rows, [
            ("acceleration_norm", "derived", "sensor", "imu1", "supported", "available", "utc", a_clock, 1, 0, 1.02,
             1.02, 1.02, 1.02, "a1", "aircraft", '["acc1_x","acc1_y","acc1_z"]'),
            # the aircraft's reported distance: both 148.16 at 102.0 are kept, the first of them is the highest
            ("distance_from_home", "reported", "home", None, "unconfirmed", "available", "utc", a_clock, 5, 1, 0.0,
             0.0, 0.0, 148.16, "a2", "aircraft", '["distance_from_home"]'),
            ("distance_from_home", "reported", "home", None, "unconfirmed", "available", "utc", cam, 1, 0, 7.0, 7.0,
             7.0, 7.0, "k0", None, '["distance_from_home"]'),
            ("distance_from_home", "reported", "home", None, "unconfirmed", "available", "utc", b_clock, 1, 0, 5.0,
             5.0, 5.0, 5.0, "p0", None, '["distance_from_home"]'),
            ("distance_from_home", "reported", "home", None, "unconfirmed", "available", "utc", b_clock, 1, 0, 6.0,
             6.0, 6.0, 6.0, "p1", None, '["distance_from_home"]'),
            ("height", "reported", "msl", None, "unconfirmed", "available", "utc", a_clock, 1, 0, 50.0, 50.0, 50.0,
             50.0, "a2", "aircraft", '["height"]'),
            ("height", "reported", "takeoff", "takeoff-1", "supported", "available", "utc", a_clock, 1, 0, 2.0, 2.0,
             2.0, 2.0, "a2", "aircraft", '["height"]'),
            ("height", "reported", "unknown", None, "unconfirmed", "available", "utc", a_clock, 1, 0, 7.0, 7.0, 7.0,
             7.0, "a2", "aircraft", '["baro_alt"]'),
            ("height", "reported", "unknown", None, "unconfirmed", "available", "utc", a_clock, 5, 1, 0.0, 4.0, 0.0,
             4.0, "a4", "aircraft", '["height"]'),
            ("travelled_distance", "reported", "unknown", None, "unconfirmed", "unavailable", None, None, 1, 0, 300.0,
             300.0, 300.0, 300.0, "a4", "aircraft", '["travelled_distance"]')])
        self.assertEqual(summary.measurements, {"distance_from_home": 4, "height": 4, "acceleration_norm": 1,
                                                "travelled_distance": 1})
        values = self.named(self.rows(
            """SELECT n.source_record_id, v.source_table, v.occurrence, v.item, v.value, v.at
               FROM measurement_value v JOIN norm_record n ON n.record_id = v.record_id
               JOIN measurement_series s ON s.series_id = v.series_id
               WHERE s.quantity = 'height' OR s.time_status <> 'available' ORDER BY 4, v.record_id"""))
        self.assertEqual(values, [("a0", "time_position", 0, "height", 0.0, 100.0),
                                  ("a1", "time_position", 0, "height", 1.0, 101.0),
                                  ("a2", "time_position", 0, "height", 2.0, 102.0),
                                  ("a3", "time_position", 0, "height", 3.0, 102.0),
                                  ("a4", "time_position", 0, "height", 4.0, 104.0),
                                  ("a2", "time_position", 0, "height_baro", 7.0, 102.0),
                                  ("a2", "time_position", 0, "height_msl", 50.0, 102.0),
                                  ("a2", "time_position", 0, "height_takeoff", 2.0, 102.0),
                                  ("a4", "time_position", 0, "travelled_distance", 300.0, None)])
        self.assertEqual(summary.measurement_values, 18)
        # a reported height is no height of the record, and a value makes no event, no action and no diagnostic
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE alt_m IS NOT NULL"), [(0,)])
        self.assertEqual((summary.actions, summary.observation_diagnostics,
                          sorted(self.rows("SELECT DISTINCT event_type FROM event"))),
                         ({}, {}, [("state_change",)]))
        rules = json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])
        self.assertEqual((rules["observation"], rules["observation_contract"]), ("0.1.0", "common.observations.v1"))
        ids = self.record_ids()
        (series,) = self.rows("SELECT series_id FROM measurement_series WHERE samples = 5 AND quantity = 'height'")[0]
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("measurement_series", series),
                             [("series_first", ids[uid("a0")]), ("series_last", ids[uid("a4")]),
                              ("series_min", ids[uid("a0")]), ("series_max", ids[uid("a4")])])

    def test_an_envelope_that_does_not_hold_is_not_used_in_any_part_and_is_noted(self):
        c = self.common
        run = c.run(uid("run-a"))
        for name in ("r0", "r1", "r2", "r3", "r4", "r5", "r6"):
            self.rec(run, name, "android")
        notes = [{"code": "measurement_unavailable", "message": "Missing source measurement.", "source_refs": [],
                  "quantity": "height"},
                 {"code": "rc_calibration_unconfirmed", "message": "No verified calibration.",
                  "source_refs": [self.ref(run, "r0", "rc0")], "axis": "control_aileron"},
                 {"code": "state_semantics_unconfirmed", "message": "No verified common semantic.", "source_refs": [],
                  "column": "tracking_state"}]
        good = self.item(run, "r0", "distance_from_home", 12.0, reference=("home", None, "unconfirmed"))
        c.sample(run, uid("r0"), 100.0, quality=self.envelope([good], diagnostics=notes))
        c.sample(run, uid("r1"), 101.0, quality=self.envelope([self.item(run, "r1", "height", 1.0)],
                                                              version="common.observations.v2"))
        # one item that does not hold beside one that does: the envelope is not read, in no part
        c.sample(run, uid("r2"), 102.0, quality=self.envelope([
            self.item(run, "r2", "height", 1.0),
            self.item(run, "r2", "distance_from_home", -1.0, reference=("home", None, "unconfirmed"))]))
        c.sample(run, uid("r3"), 103.0, quality=self.envelope([          # the field of another record
            self.item(run, "r3", "height", 1.0, source_refs=[self.ref(run, "r0", "height")])]))
        missing = self.item(run, "r4", "height", 1.0)
        missing["time_ref"]["time_basis_id"] = uid("no such basis")
        c.sample(run, uid("r4"), 104.0, quality=self.envelope([missing]))
        c.sample(run, uid("r5"), 105.0, quality={"common_observations": ["not", "an", "object"]})
        # axes on a row that holds none: the measurement beside them is read
        c.sample(run, uid("r6"), 106.0, quality=self.envelope([self.item(run, "r6", "height", 6.0)],
                                                              required=self.COLUMNS[:1]))
        c.behavior(run, uid("r6"), flight_mode="M", role="App")

        summary = self.analyse()

        self.assertEqual(self.named(self.rows("""SELECT n.source_record_id, v.item, v.value FROM measurement_value v
                                                 JOIN norm_record n ON n.record_id = v.record_id ORDER BY v.value""")),
                         [("r6", "height", 6.0), ("r0", "distance_from_home", 12.0)])
        self.assertEqual(self.diagnostics(), {
            ("producer", "measurement", "height", "measurement_unavailable", "Missing source measurement.", 1, "r0"),
            ("producer", "control_axis", "control_aileron", "rc_calibration_unconfirmed", "No verified calibration.",
             1, "r0"),
            ("producer", "state_semantic", "tracking_state", "state_semantics_unconfirmed",
             "No verified common semantic.", 1, "r0"),
            ("engine", "envelope", None, "unsupported_version", "common.observations.v2", 1, "r1"),
            ("engine", "envelope", None, "invalid", "Distance and acceleration norms cannot be negative", 1, "r2"),
            ("engine", "envelope", None, "invalid", "Source reference is outside its owner", 1, "r3"),
            ("engine", "envelope", None, "invalid", "Measurement names a missing time basis", 1, "r4"),
            ("engine", "envelope", None, "unsupported_version", None, 1, "r5"),
            ("engine", "control_axis", None, "misplaced", None, 1, "r6")})
        self.assertEqual(summary.observation_diagnostics["engine/envelope/invalid"], 3)
        # what was refused changes nothing else: the one state of the run is the one event
        self.assertEqual((summary.events, summary.actions), ({"state_change": 1}, {}))

    def test_control_input_is_read_against_the_definition_each_row_gives_for_its_axes(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        run = c.run(uid("run-a"))
        self.rc(run, "rc0", 100.0, (512.0, 512.0, 512.0, 512.0))
        self.rc(run, "rc1", 101.0, (500.0, 524.0, 512.0, 512.0))        # both ends of the band are neutral
        self.rc(run, "rc2", 102.0, (499.0, 512.0, 512.0, 512.0))
        self.rc(run, "rc3", 103.0, (512.0, 512.0, 2000.0, 512.0))       # outside the range the definition gives
        self.rc(run, "rc4", 104.0, (512.0, 512.0, 512.0, None))
        self.rc(run, "rc5", 105.0, (512.0, 512.0, 512.0, 512.0), None)  # a row without an envelope
        self.rc(run, "rc6", 106.0, (512.0, 600.0, 512.0, 512.0), configuration="mode1")
        open_band = {column: self.definition(run, "rc7", column, configuration="mode1") for column in self.COLUMNS}
        open_band["control_rudder"] = self.definition(run, "rc7", "control_rudder", configuration="mode1", band=None)
        self.rc(run, "rc7", 107.0, (512.0, 512.0, 512.0, 512.0), open_band)
        wrong = {column: self.definition(run, "rc8", column, configuration="mode1") for column in self.COLUMNS}
        wrong["control_aileron"] = self.definition(run, "rc8", "control_aileron", configuration="mode1", band=(0, 2000))
        self.rc(run, "rc8", 108.0, (512.0, 512.0, 512.0, 512.0), wrong)     # a band outside its range: no envelope
        self.rc(run, "rc9", 109.0, (512.0, 512.0, 512.0, 512.0), configuration="mode1", sequence=(0, 9))  # end excluded
        two = {column: self.definition(run, "rcx", column) for column in self.COLUMNS[:2]}
        self.rc(run, "rcx", 110.0, (512.0, 512.0, 900.0, 900.0), two, required=self.COLUMNS[:2])   # two axes required
        self.rc(run, "rcy", 111.0, (512.0, 512.0, 512.0, 512.0),
                {"control_aileron": self.definition(run, "rcy", "control_aileron")})    # four required, one defined
        self.rc(run, "rcz", 112.0, (512.0, 512.0, 512.0, 512.0), sequence=(13, None))   # row 12 is before the start
        self.rc(run, "rcA", 200.0, (512.0, 512.0, 512.0, 512.0))        # a second stretch, all of it neutral
        self.rc(run, "rcB", 201.0, (510.0, 512.0, 512.0, 512.0))

        summary = self.analyse()

        parts = self.named(self.rows(
            """SELECT e.source_record_id, p.part_no, f.source_record_id, u.source_record_id, p.records, p.neutral,
                      p.non_neutral, p.unknown, p.unknown_reasons
               FROM control_input_part p JOIN event v ON v.event_id = p.event_id
               JOIN norm_record e ON e.record_id = v.record_id JOIN norm_record f ON f.record_id = p.record_id
               JOIN norm_record u ON u.record_id = p.until_record_id ORDER BY v.event_id, 2"""))
        self.assertEqual(parts, [
            ("rc0", 0, "rc0", "rc4", 5, 2, 1, 2, '{"no_value":1,"out_of_range":1}'),
            ("rc0", 1, "rc5", "rc5", 1, 0, 0, 1, '{"no_definition":1}'),
            ("rc0", 2, "rc6", "rc6", 1, 0, 1, 0, "{}"),                     # another configuration: another definition
            ("rc0", 3, "rc7", "rc7", 1, 0, 0, 1, '{"unconfirmed":1}'),     # the rudder's band is not confirmed
            ("rc0", 4, "rc8", "rc9", 2, 0, 0, 2, '{"refused":2}'),
            ("rc0", 5, "rcx", "rcx", 1, 1, 0, 0, "{}"),                     # read from the two axes it requires
            ("rc0", 6, "rcy", "rcy", 1, 0, 0, 1, '{"no_definition":1}'),
            ("rc0", 7, "rcz", "rcz", 1, 0, 0, 1, '{"refused":1}'),
            ("rcA", 0, "rcA", "rcB", 2, 2, 0, 0, "{}")])
        by_axis = """SELECT a.axis, d.definition_id, d.neutral_low, d.neutral_high, a.neutral, a.non_neutral, a.unknown,
                            a.unknown_reasons
                     FROM control_input_part_axis a JOIN control_input_part p ON p.part_id = a.part_id
                     JOIN norm_record n ON n.record_id = p.record_id
                     LEFT JOIN control_axis_definition d ON d.definition_ref = a.definition_ref
                     WHERE n.source_record_id = ? ORDER BY 1"""
        self.assertEqual(self.rows(by_axis, uid("rc0")), [
            ("aileron", "rc.v1", 500.0, 524.0, 4, 1, 0, "{}"), ("elevator", "rc.v1", 500.0, 524.0, 5, 0, 0, "{}"),
            ("rudder", "rc.v1", 500.0, 524.0, 4, 0, 1, '{"no_value":1}'),
            ("throttle", "rc.v1", 500.0, 524.0, 4, 0, 1, '{"out_of_range":1}')])
        self.assertEqual(self.rows(by_axis, uid("rcx")), [
            ("aileron", "rc.v1", 500.0, 524.0, 1, 0, 0, "{}"), ("elevator", "rc.v1", 500.0, 524.0, 1, 0, 0, "{}"),
            ("rudder", None, None, None, 0, 0, 1, '{"not_required":1}'),
            ("throttle", None, None, None, 0, 0, 1, '{"not_required":1}')])
        axes = self.named(self.rows(
            """SELECT n.source_record_id, a.axis, a.records, a.neutral, a.non_neutral, a.unknown, a.activity
               FROM control_input_axis a JOIN event e ON e.event_id = a.event_id
               JOIN norm_record n ON n.record_id = e.record_id ORDER BY e.event_id, 2"""))
        self.assertEqual(axes, [
            ("rc0", "aileron", 13, 8, 1, 4, "non_neutral"), ("rc0", "elevator", 13, 7, 1, 5, "non_neutral"),
            ("rc0", "rudder", 12, 5, 0, 7, "undetermined"), ("rc0", "throttle", 13, 6, 0, 7, "undetermined"),
            ("rcA", "aileron", 2, 2, 0, 0, "neutral"), ("rcA", "elevator", 2, 2, 0, 0, "neutral"),
            ("rcA", "rudder", 2, 2, 0, 0, "neutral"), ("rcA", "throttle", 2, 2, 0, 0, "neutral")])
        definitions = self.rows("""SELECT axis, json_extract(scope, '$.configuration_key'), neutral_low, records
                                   FROM control_axis_definition ORDER BY 1, 2, 3""")
        self.assertEqual(definitions, [
            ("aileron", "mode1", 500.0, 2), ("aileron", "mode2", 500.0, 9), ("elevator", "mode1", 500.0, 2),
            ("elevator", "mode2", 500.0, 8), ("rudder", "mode1", None, 1), ("rudder", "mode1", 500.0, 1),
            ("rudder", "mode2", 500.0, 7), ("throttle", "mode1", 500.0, 2), ("throttle", "mode2", 500.0, 7)])
        self.assertEqual(self.diagnostics(), {
            ("engine", "envelope", None, "invalid", "Neutral band is outside the control range", 1, "rc8"),
            *(("engine", "control_axis", column, "out_of_scope", None, 2, "rc9") for column in self.COLUMNS)})
        # the samples add up, and the stretches, their events and the missing actions are those of a run without
        # definitions
        self.assertEqual((summary.control_samples, summary.events, summary.actions, summary.axis_definitions),
                         ({"neutral": 5, "non_neutral": 2, "unknown": 8}, {"control_input": 2}, {}, 9))
        ids = self.record_ids()
        (part,) = self.rows("SELECT part_id FROM control_input_part WHERE records = 5")[0]
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("control_input_part", part),
                             [("part_first", ids[uid("rc0")]), ("part_last", ids[uid("rc4")])])

    def test_a_semantic_key_is_the_common_meaning_of_a_code_and_changes_no_other_reading(self):
        c = self.common
        run = c.run(uid("run-a"))
        self.flight(run, "android", ("p0", "p1", "p2", "p3"), (100.0, 101.0, 103.0, 104.0), input_ref=INPUT_A, key="F")

        def stated(name, utc_s, column, code, **members):
            entry = EventActionTest.meaning(code, **members)
            c.record(run, name, "android")
            c.behavior(run, name, utc_s=utc_s, role="App", quality={column: {"context": {"code_meaning": entry}}},
                       **{column: str(code)})

        proof = {"sha256": "ab"}
        stated("s1", 101.2, "flight_mode", 11, evidence=proof, semantic_version=1, semantic_key="flight.mode.follow")
        stated("s2", 101.4, "flight_mode", 12, evidence=proof, semantic_version=2, semantic_key="flight.mode.follow")
        stated("s3", 101.6, "flight_mode", 13, evidence=proof, semantic_version=1, semantic_key="flight.mode.sport")
        stated("s4", 101.8, "flight_mode", 14, semantic_version=1, semantic_key="flight.mode.return")   # no evidence
        stated("t1", 102.0, "tracking_state", 3, evidence=proof, semantic_version=1,
               semantic_key="tracking.target_absent")
        stated("t3", 102.4, "tracking_state", 20, evidence=proof)       # a codebook label and no common meaning
        stated("t4", 102.6, "tracking_state", 5, evidence=proof, basis="guess", semantic_version=1,
               semantic_key="tracking.enabled")
        # the source reports landed while on_ground says in the air: the key is a report and makes no boundary
        stated("f1", 102.8, "flight_state", 9, evidence=proof, semantic_version=1, semantic_key="flight.phase.landed")
        self.rc(run, "rc1", 102.9, (512.0, 512.0, 512.0, 512.0))

        summary = self.analyse()

        found = self.rows("""SELECT n.source_record_id, i.semantic_key, e.meaning, e.reference IS NOT NULL
                             FROM state_interval i JOIN event e ON e.event_id = i.event_id
                             JOIN norm_record n ON n.record_id = e.record_id
                             WHERE e.state_item <> 'on_ground' ORDER BY 1""")
        self.assertEqual(found, [
            ("f1", "flight.phase.landed", "unknown", 1), ("s1", "flight.mode.follow", "unknown", 1),
            ("s2", None, "unknown", 1), ("s3", None, "unknown", 1), ("s4", None, "unknown", 1),
            ("t1", "tracking.target_absent", "unknown", 1), ("t3", None, "unknown", 1), ("t4", None, "unknown", 0)])
        self.assertEqual(self.diagnostics(), {
            ("engine", "state_semantic", "flight_mode", "unsupported_version", None, 1, "s2"),
            ("engine", "state_semantic", "flight_mode", "invalid", None, 2, "s3")})
        self.assertEqual(summary.semantics, 3)
        boundary = json.loads(self.rows("SELECT boundary FROM flight_session")[0][0])
        ids = self.record_ids()
        self.assertEqual({(entry["kind"], entry["record_id"]) for entry in boundary if entry["kind"] in ("takeoff", "landing")},
                         {("takeoff", ids["p1"]), ("landing", ids["p3"])})
        details = dict(self.named(self.rows(
            """SELECT n.source_record_id, f.reading || ' ' || f.detail FROM session_flow f
               JOIN norm_record n ON n.record_id = f.record_id WHERE f.detail IS NOT NULL AND f.kind = 'event'""")))
        self.assertEqual(details, {
            "s1": 'reference {"semantic_key":"flight.mode.follow"}',
            "f1": 'reference {"semantic_key":"flight.phase.landed"}',
            "t1": 'reference {"semantic_key":"tracking.target_absent"}',
            "rc1": 'unknown {"neutral":1,"non_neutral":0,"parts":1,"samples":1,"unknown":0}'})
        self.assertEqual(summary.actions, {})

    def test_an_analysis_db_of_schema_6_keeps_its_axis_rows(self):
        db = sqlite3.connect(self.analysis, isolation_level=None)
        for script in sorted((REPO / "database/analysis/migrations").glob("000[1-6]_*.sql")):
            db.executescript(script.read_text(encoding="utf-8"))
        db.execute("INSERT INTO analysis_run (started_utc_s, status, scope, engine_version, rule_versions, "
                   "common_db_sha256) VALUES (1.0, 'done', '{}', '0.8.0', '{}', ?)", ("b" * 64,))
        db.execute("INSERT INTO norm_record (analysis_run_id, source_record_id, utc_s, time_status) "
                   "VALUES (1, 'old', 5.0, 'confirmed')")
        db.execute("INSERT INTO event (record_id, event_type, meaning) VALUES (1, 'control_input', 'unknown')")
        db.execute("INSERT INTO control_input_axis VALUES (1, 'aileron', 3, 0, 1.0, 2.0, 1.0, 2.0, 2, 1, 'undetermined')")
        db.close()
        self.common.run("run-a")

        self.analyse(previous_run_id=1)

        self.assertEqual(self.rows("PRAGMA user_version"), [(9,)])
        self.assertEqual(self.rows("SELECT * FROM control_input_axis"),
                         [(1, "aileron", 3, 0, 1.0, 2.0, 1.0, 2.0, 2, 1, 0, 0, 3, "undetermined")])
        with self.assertRaises(sqlite3.IntegrityError):         # the trigger was made again with the table
            db = sqlite3.connect(self.analysis)
            try:
                db.execute("INSERT INTO event (record_id, event_type, meaning) VALUES (1, 'warning', 'unknown')")
                db.execute("INSERT INTO control_input_axis VALUES (2, 'aileron', 1, 0, 1.0, 1.0, 1.0, 1.0, 1, 0, 0, 0, 1, "
                           "'undetermined')")
            finally:
                db.close()

    def test_the_engine_reads_the_contract_the_producers_validate_with(self):
        from cerberus_engine.analysis import contract, observations
        self.assertEqual(contract.PATH, REPO / "contracts/common/observations_v1.py")
        self.assertEqual((observations.CONTRACT, observations.KEY), ("common.observations.v1", "common_observations"))
        self.assertEqual(observations.COLUMNS, contract.v1.AXES)      # an axis is named by its COMMON column


class AssessmentTest(ContractCase):
    """What the observations of a session establish together, and what they cannot (issue #179)."""

    def air(self, run, names, times, grounds, *, key="F", file_ref=FILE_1, items=None):
        """State records of one flight: a time, on_ground, and for a name in items the measurements of its row."""
        for name, utc_s, ground in zip(names, times, grounds):
            self.rec(run, name, "android", file_ref=file_ref)
            found = (items or {}).get(name)
            self.common.sample(run, uid(name), utc_s, role="State", key=key,
                               quality=None if found is None else self.envelope(found))
            self.common.behavior(run, uid(name), on_ground=ground)

    def stated(self, run, name, utc_s, column, code, key=None, *, clock="UTC", file_ref=FILE_1, role="App"):
        """A record that reports a state code, with the common meaning key of the code when it has one."""
        members = {} if key is None else {"semantic_version": 1, "semantic_key": key}
        entry = EventActionTest.meaning(code, evidence={"sha256": "ab"}, **members)
        self.rec(run, name, "android", file_ref=file_ref)
        self.common.behavior(run, uid(name), utc_s=utc_s, clock=clock, role=role,
                             quality={column: {"context": {"code_meaning": entry}}}, **{column: str(code)})

    def norm(self, run, name, value, *, sensor="imu1", status="supported", unit="g", file_ref=FILE_1):
        """The norm of the acceleration a sensor measured, in the row of record name."""
        fields = tuple(f"{sensor}_{axis}" for axis in "xyz")
        return self.item(run, name, "acceleration_norm", value, unit=unit, value_kind="derived",
                         measurement_id=f"{sensor}.norm", reference=("sensor", sensor, status), file_ref=file_ref,
                         source_refs=[self.ref(run, name, field, file_ref) for field in fields],
                         derivation={"algorithm": "euclidean_norm.v1", "parameters": {"components": list(fields)}})

    def impacts(self):
        """first record -> (status, last record, missing, detail) of each impact assessment."""
        return {row[2]: (row[1], row[3], row[6], row[7]) for row in self.assessments() if row[0] == "impact"}

    def weighed(self, name):
        """(role, bearing, first record, last record, linked) of the evidence of the impact assessment that starts
        at record name."""
        return self.named(self.rows(
            """SELECT e.role, e.bearing, n.source_record_id, u.source_record_id, e.link_id IS NOT NULL
               FROM assessment_evidence e JOIN assessment a ON a.assessment_id = e.assessment_id
               JOIN norm_record n ON n.record_id = e.record_id JOIN norm_record u ON u.record_id = e.until_record_id
               JOIN norm_record f ON f.record_id = a.record_id
               WHERE a.rule_id = 'impact' AND f.source_record_id = ? ORDER BY e.seq""", uid(name)))

    def assessments(self):
        """(rule, status, first record, last record, from_at, to_at, missing, detail) of each assessment."""
        rows = self.named(self.rows(
            """SELECT a.rule_id, a.status, n.source_record_id, u.source_record_id, a.from_at, a.to_at,
                      a.missing_requirements, a.detail
               FROM assessment a JOIN norm_record n ON n.record_id = a.record_id
               JOIN norm_record u ON u.record_id = a.until_record_id ORDER BY a.assessment_id"""))
        return [(*row[:6], json.loads(row[6]), json.loads(row[7])) for row in rows]

    def evidence(self, rule):
        """(role, kind, first record, last record, detail) of the evidence of the assessments of a rule."""
        rows = self.named(self.rows(
            """SELECT e.role, e.kind, n.source_record_id, u.source_record_id, e.detail
               FROM assessment_evidence e JOIN assessment a ON a.assessment_id = e.assessment_id
               JOIN norm_record n ON n.record_id = e.record_id JOIN norm_record u ON u.record_id = e.until_record_id
               WHERE a.rule_id = ? ORDER BY a.assessment_id, e.seq""", rule))
        return [(*row[:4], json.loads(row[4])) for row in rows]

    def test_a_mode_left_and_entered_again_is_observed_with_what_was_recorded_meanwhile(self):
        from cerberus_engine.analysis.trace import Tracer
        c = self.common
        run = c.run(uid("run-a"))
        home = ("home", None, "unconfirmed")
        items = {name: [self.item(run, name, "distance_from_home", value, reference=home)]
                 for name, value in (("a1", 1.0), ("a2", 5.0), ("a3", 9.0), ("a4", 2.0))}
        self.air(run, ("g0", "a1", "a2", "a3", "a4", "g5"), (100.0, 101.1, 102.2, 103.2, 105.1, 107.0),
                 (1, 0, 0, 0, 0, 1), items=items)
        follow, normal = "flight.mode.follow", "flight.mode.normal"
        for name, utc_s, code, key in (("f1", 101.0, 11, follow), ("f2", 101.5, 11, follow), ("n1", 102.0, 1, normal),
                                       ("n2", 103.0, 1, normal), ("n3", 104.0, 1, normal), ("f3", 105.0, 11, follow),
                                       ("f4", 105.5, 11, follow)):
            self.stated(run, name, utc_s, "flight_mode", code, key)
        self.stated(run, "ph", 102.5, "flight_state", 3, "flight.phase.airborne", role="Phase")
        neutral, moved = (512.0, 512.0, 512.0, 512.0), (512.0, 700.0, 512.0, 512.0)
        for name, utc_s, stick in (("c0", 101.2, moved), ("c1", 101.8, moved), ("c2", 102.5, neutral),
                                   ("c3", 103.5, moved), ("c4", 104.5, neutral), ("c5", 105.2, moved)):
            self.rc(run, name, utc_s, stick)
        # control input of the same source on a clock that does not compare with the mode's: not put beside it
        self.rec(run, "cam", "android")
        cam = {column: self.definition(run, "cam", column) for column in self.COLUMNS}
        c.control(run, uid("cam"), 103.0, event_role="control_input", role="Rc", stick=moved, clock="CAM",
                  quality=self.envelope(required=self.COLUMNS, definitions=cam))

        summary = self.analyse()

        found = self.assessments()
        self.assertEqual([row[:6] for row in found], [
            ("mode.reentry", "observed", "f2", "f3", 101.5, 105.0),
            ("control.input_while_mode_left", "observed", "n1", "n3", 102.0, 104.0)])
        self.assertEqual(found[0][6:], ([], {"semantic_key": follow, "state_item": "flight_mode", "away_from_at": 102.0,
                                             "away_to_at": 104.0, "leaving_s": 0.5, "entering_s": 1.0}))
        # c1 lies after the last record of FOLLOW and before the first of what followed: the mode is not known there
        zones = {"leaving": {"samples": 1, "neutral": 0, "non_neutral": 1, "unknown": 0},
                 "away": {"samples": 2, "neutral": 1, "non_neutral": 1, "unknown": 0},
                 "entering": {"samples": 1, "neutral": 1, "non_neutral": 0, "unknown": 0}}
        self.assertEqual(found[1][6:], ([], {"semantic_key": follow, "state_item": "flight_mode", **zones}))
        evidence = self.evidence("mode.reentry")
        self.assertEqual([row[:4] for row in evidence], [
            ("left", "state_interval", "f1", "f2"), ("between", "state_interval", "n1", "n3"),
            ("entered", "state_interval", "f3", "f4"), ("control_input", "control_input_part", "c0", "c5"),
            ("measurement", "measurement_series", "a2", "a3"), ("during", "state_interval", "ph", "ph")])
        self.assertEqual(evidence[3][4], zones)
        self.assertEqual(evidence[4][4]["samples"], 2)
        self.assertEqual((evidence[4][4]["min_value"], evidence[4][4]["max_value"], evidence[4][4]["zone"]),
                         (5.0, 9.0, "away"))
        self.assertEqual(evidence[1][4], {"state_item": "flight_mode", "value": "1", "ended_by": "changed",
                                          "semantic_key": normal})
        self.assertEqual(self.rows("SELECT DISTINCT rule_version, parameters, limits FROM assessment WHERE rule_id = "
                                   "'mode.reentry'"),
                         [("1", "{}", '["reported_mode_only","no_statement_on_a_target","no_statement_on_an_operator"]')])
        self.assertEqual(summary.assessments, {"mode.reentry/observed": 1, "control.input_while_mode_left/observed": 1})
        # an assessment makes no event, no request and no action
        self.assertEqual((summary.actions, sorted(summary.events)), ({}, ["control_input", "state_change"]))
        rules = json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])
        self.assertEqual((rules["assessment"], rules["rule:mode.reentry"], rules["rule:impact"]), ("0.4.0", "1", "4"))
        ids = self.record_ids()
        (first,) = self.rows("SELECT assessment_id FROM assessment WHERE rule_id = 'mode.reentry'")[0]
        with Tracer(self.analysis, c.path, []) as tracer:
            self.assertEqual(tracer.records_of("assessment", first)[:4], [
                ("assessment_first", ids[uid("f2")]), ("assessment_last", ids[uid("f3")]),
                ("left_first", ids[uid("f1")]), ("left_last", ids[uid("f2")])])

    def test_a_reentry_needs_the_meaning_of_what_lay_between_and_readings_of_the_input(self):
        c = self.common
        run = c.run(uid("run-a"))
        follow, normal = "flight.mode.follow", "flight.mode.normal"
        # flight F: the code between two FOLLOW intervals has no common meaning
        self.air(run, ("g0", "a1", "g2"), (100.0, 101.0, 106.0), (1, 0, 1))
        for name, utc_s, code, key in (("f1", 101.0, 11, follow), ("x1", 102.0, 99, None), ("f2", 103.0, 11, follow)):
            self.stated(run, name, utc_s, "flight_mode", code, key)
        # flight G, in another file: known modes, and control input without a definition
        self.air(run, ("h0", "b1", "h2"), (200.0, 201.0, 206.0), (1, 0, 1), key="G", file_ref=FILE_2)
        for name, utc_s, code, key in (("m1", 201.0, 11, follow), ("m2", 202.0, 1, normal), ("m3", 203.0, 11, follow),
                                       ("m4", 204.0, 7, "flight.mode.return")):
            self.stated(run, name, utc_s, "flight_mode", code, key, file_ref=FILE_2)
        self.rec(run, "c1", "android", file_ref=FILE_2)
        c.control(run, uid("c1"), 202.0, event_role="control_input", role="Rc", stick=(1.0, 2.0, 3.0, 4.0))

        self.analyse()

        found = self.assessments()
        self.assertEqual([row[:4] for row in found], [
            ("mode.reentry", "insufficient", "f1", "f2"), ("mode.reentry", "observed", "m1", "m3"),
            ("control.input_while_mode_left", "insufficient", "m2", "m2")])
        self.assertEqual(found[0][6], [{"requirement": "semantic_key", "state_item": "flight_mode", "value": "99"}])
        # one sample in the away zone, and no definition to read it against: nothing is said of a stick
        self.assertEqual(found[2][6], [{"requirement": "axis_definition", "unknown_reasons": {"no_definition": 1}}])
        self.assertEqual(found[2][7]["away"], {"samples": 1, "neutral": 0, "non_neutral": 0, "unknown": 1})

    def test_a_target_the_tracker_reports_absent_after_present_is_a_candidate_and_codes_without_meaning_are_not(self):
        c = self.common
        run = c.run(uid("run-a"))
        present, absent = "tracking.target_present", "tracking.target_absent"
        self.air(run, ("g0", "a1", "g2"), (100.0, 101.0, 106.0), (1, 0, 1))
        for name, utc_s, code, key in (("t1", 101.0, 3, present), ("t2", 102.0, 3, present), ("t3", 103.0, 4, absent),
                                       ("t4", 104.0, 3, present)):
            self.stated(run, name, utc_s, "tracking_state", code, key)
        # the counter of the file goes back between a present and an absent record: the source restarted, and no
        # loss is drawn across the reset
        for name, utc_s, code, key, seconds in (("t5", 110.0, 3, present, 50.0), ("t6", 111.0, 4, absent, 2.0)):
            self.stated(run, name, utc_s, "tracking_state", code, key)
            c.sample(run, uid(name), None, elapsed=("boot_elapsed_s", seconds))
        # another flight whose tracking codes have a codebook label and no common meaning
        self.air(run, ("h0", "b1", "h2"), (200.0, 201.0, 206.0), (1, 0, 1), key="G", file_ref=FILE_2)
        for name, utc_s, code in (("u1", 201.0, 20), ("u2", 202.0, 21), ("u3", 203.0, 20)):
            self.stated(run, name, utc_s, "tracking_state", code, file_ref=FILE_2)

        summary = self.analyse()

        found = self.assessments()
        self.assertEqual([row[:6] for row in found], [
            ("tracking.target_lost", "candidate", "t2", "t3", 102.0, 103.0),
            ("tracking.target_lost", "insufficient", "u1", "u3", 201.0, 203.0)])
        self.assertEqual(found[0][6:], ([], {"state_item": "tracking_state", "window_s": 1.0, "present_again": True}))
        self.assertEqual(found[1][6], [{"requirement": "semantic_key", "state_item": "tracking_state",
                                        "values": ["20", "21"]}])
        self.assertEqual([row[:4] for row in self.evidence("tracking.target_lost")], [
            ("present", "state_interval", "t1", "t2"), ("absent", "state_interval", "t3", "t3"),
            ("present_again", "state_interval", "t4", "t4"), ("first", "state_interval", "u1", "u1"),
            ("last", "state_interval", "u3", "u3")])
        self.assertEqual(self.rows("SELECT DISTINCT limits FROM assessment"),
                         [('["tracker_report_only","no_identity_of_a_target"]',)])
        self.assertEqual((summary.assessments, summary.actions),
                         ({"tracking.target_lost/candidate": 1, "tracking.target_lost/insufficient": 1}, {}))

    def test_a_peak_in_the_air_with_the_records_ending_after_it_is_an_impact_candidate(self):
        c = self.common
        run = c.run(uid("run-a"))
        # flight F: a sensor reads 16 g in the air and the records end a second later with no landing
        norm = lambda name, value: self.norm(run, name, value)      # noqa: E731
        self.air(run, ("g0", "a1", "a2", "a3"), (100.0, 101.0, 102.0, 103.0), (1, 0, 0, 0),
                 items={"a1": [norm("a1", 1.0)], "a2": [norm("a2", 16.0)], "a3": [norm("a3", 1.1)]})
        self.stated(run, "f1", 101.5, "flight_mode", 11, "flight.mode.follow")
        # flight G lands: nothing is said of its end
        self.air(run, ("h0", "b1", "h2"), (200.0, 201.0, 202.0), (1, 0, 1), key="G", file_ref=FILE_2)
        # flight H ends in the air as well, and its source reports the landing phase at the end
        self.air(run, ("i0", "d1", "d2"), (300.0, 301.0, 302.0), (1, 0, 0), key="H", file_ref=FILE_3)
        self.stated(run, "l1", 301.5, "flight_state", 4, "flight.phase.landing", file_ref=FILE_3, role="Phase")

        summary = self.analyse()

        found = self.assessments()
        self.assertEqual([row[:6] for row in found], [
            ("record_end.without_landing", "observed", "a3", "a3", 103.0, 103.0),
            ("impact", "candidate", "a2", "a2", 102.0, 102.0)])
        peak = self.record_ids()[uid("a2")]
        ((session_id,),) = self.rows("SELECT session_id FROM assessment WHERE rule_id = 'impact'")
        self.assertEqual(found[1][6:], ([], {
            "anchor": "acceleration_episode",
            "episode": {"peaks": 1, "sensors": 1, "max_g": 16.0, "max_record_id": peak, "from_at": 102.0, "to_at": 102.0},
            "run": {"peaks": 1, "from_at": 102.0, "to_at": 102.0},
            "supports": ["acceleration_peak", "in_air_before_peak", "records_end_after_peak"], "opposes": [],
            "unmet": [], "not_counted": [], "cross_source": [],
            # what the candidate is of: occurrences are counted by it, not by rows
            "occurrence": {"session_id": session_id, "first_record_id": peak, "last_record_id": peak},
            # what no criterion is set for is named and decides nothing
            "no_criterion": {"attitude_change": "no_attitude_in_the_contract",
                             "height_change": "no_validated_threshold",
                             "sensor_disagreement": "no_validated_criterion"}}))
        self.assertEqual(self.weighed("a2"), [
            ("acceleration_peak", "supports", "a2", "a2", 0), ("records_end_after_peak", "supports", "a3", "a3", 0),
            ("state_before_peak", "supports", "a1", "a3", 0)])
        (version, parameters, limits), = self.rows(
            "SELECT rule_version, parameters, limits FROM assessment WHERE rule_id = 'impact'")
        self.assertEqual((version, json.loads(parameters)), ("4", {
            "acceleration_min_g": 5.0, "standard_gravity_m_s2": 9.80665, "window_s": 5.0, "state_hold_s": 5.0}))
        self.assertEqual(json.loads(limits), ["candidate_not_confirmed", "threshold_not_validated_on_flight_data",
                                              "no_criterion_for_attitude_or_height", "no_statement_on_cause_or_damage",
                                              "a_row_is_not_an_occurrence"])
        evidence = self.evidence("record_end.without_landing")
        self.assertEqual([row[:4] for row in evidence], [
            ("last_record", "boundary", "a3", "a3"), ("last_state", "state_interval", "a1", "a3"),
            ("last_state", "state_interval", "f1", "f1"), ("measurement", "measurement_series", "a1", "a3")])
        self.assertEqual(evidence[2][4]["before_end_s"], 1.5)
        self.assertEqual(evidence[3][4], {
            "quantity": "acceleration_norm", "samples": 3, "last_value": 1.1, "last_before_end_s": 0.0,
            "max_value": 16.0, "max_before_end_s": 1.0, "max_record_id": peak})
        # G landed and H reported a landing: neither has a row, and the candidate is of the session of F alone
        self.assertEqual(summary.assessments, {"record_end.without_landing/observed": 1, "impact/candidate": 1})
        self.assertEqual(self.rows("""SELECT count(DISTINCT n.session_id) FROM assessment_evidence e
                                      JOIN norm_record n ON n.record_id IN (e.record_id, e.until_record_id)"""), [(1,)])

    def test_an_impact_needs_a_verified_peak_in_the_air_and_something_beside_it(self):
        c = self.common
        run = c.run(uid("run-a"))

        def flight(prefix, start, grounds, values, *, key, file_ref=FILE_1, **series):
            """A flight of one state record a second; values gives the norm a sensor read by the number of a record
            (a tuple: one value per sensor)."""
            names = [f"{prefix}{n}" for n in range(len(grounds))]
            items = {f"{prefix}{n}": [self.norm(run, f"{prefix}{n}", value, sensor=f"imu{k + 1}", file_ref=file_ref,
                                                **series)
                                      for k, value in enumerate(found if isinstance(found, tuple) else (found,))]
                     for n, found in values.items()}
            self.air(run, names, [start + n for n in range(len(grounds))], grounds, key=key, file_ref=file_ref,
                     items=items)

        landed = (1, *(0,) * 12, 1)
        # P: one sensor reads 16 g in the air, and the flight goes on for ten seconds and lands
        flight("p", 1000.0, landed, {2: 1.0, 3: 16.0, 4: 1.0}, key="P")
        # Q: FOLLOW ends in an automatic landing; 6 g at the touchdown the source reported
        flight("q", 2000.0, (1, 0, 0, 0, 0, 1), {3: 1.0, 4: 6.0, 5: 1.0}, key="Q")
        for name, utc_s, code, key in (("qf1", 2001.5, 11, "flight.mode.follow"), ("qf2", 2002.5, 11, "flight.mode.follow"),
                                       ("ql1", 2003.2, 6, "flight.mode.auto_land")):
            self.stated(run, name, utc_s, "flight_mode", code, key)
        self.stated(run, "qp1", 2003.5, "flight_state", 4, "flight.phase.landing", role="Phase")
        for name, utc_s in (("qt1", 2001.5), ("qt2", 2003.0)):
            self.stated(run, name, utc_s, "tracking_state", 3, "tracking.target_present", role="Track")
        # R, S and T, each in a file of its own. R: the records end in the air after 16 g of a sensor whose
        # reference the plugin has not confirmed
        flight("r", 3000.0, (1, 0, 0, 0), {2: 16.0}, key="R", status="unconfirmed", file_ref=FILE_2)
        # S: the records end in the air nine seconds after the last value of the sensor
        flight("s", 4000.0, (1, *(0,) * 10), {1: 1.0}, key="S", file_ref=FILE_3)
        # T: the records end in the air, with values of the sensor up to the end and none of them a peak
        flight("t", 5000.0, (1, 0, 0, 0, 0), {1: 1.0, 2: 1.2, 3: 0.9, 4: 1.0}, key="T", file_ref=FILE_4)
        # U: two sensors read a peak in the air, and the flight goes on and lands
        flight("u", 6000.0, landed, {2: (1.0, 1.0), 3: (16.0, 12.0), 4: (1.0, 1.0)}, key="U")
        # W: 9 g in the air, in m/s2, and the ground a second later. Nothing reports a flight phase, so nothing
        # would have reported a landing: the ground is not told from the one a flight ends on
        flight("w", 7000.0, (1, 0, 0, 1), {1: 9.8, 2: 88.3, 3: 9.8}, key="W", unit="m/s2")
        # Y: the same, with the airborne phase reported up to the ground and no landing
        flight("y", 7500.0, (1, 0, 0, 1), {1: 1.0, 2: 9.0, 3: 1.0}, key="Y")
        for name, utc_s in (("yp1", 7500.5), ("yp2", 7501.5)):
            self.stated(run, name, utc_s, "flight_state", 2, "flight.phase.airborne", role="Phase")
        # Z: the same, and the landing phase is reported between the peak and the ground
        flight("z", 7700.0, (1, 0, 0, 0, 1), {1: 1.0, 2: 9.0, 3: 1.0}, key="Z")
        for name, utc_s, code, key in (("zp1", 7700.5, 2, "flight.phase.airborne"),
                                       ("zp2", 7701.5, 2, "flight.phase.airborne"),
                                       ("zl1", 7702.5, 4, "flight.phase.landing")):
            self.stated(run, name, utc_s, "flight_state", code, key, role="Phase")
        # V: a peak in records that tell nothing of flight or ground
        for name, utc_s, value in (("v1", 8001.0, 1.0), ("v2", 8002.0, 16.0), ("v3", 8003.0, 1.0)):
            self.rec(run, name, "android")
            c.sample(run, uid(name), utc_s, role="State", key="V", quality=self.envelope([self.norm(run, name, value)]))
        # X: the counter of the source goes back in the air (a restart) and the sensor reads 1 g throughout
        for n, (ground, elapsed) in enumerate(((1, 50.0), (0, 51.0), (0, 52.0), (0, 2.0), (0, 3.0), (1, 4.0))):
            name = f"x{n}"
            self.rec(run, name, "android")
            c.sample(run, uid(name), 9000.0 + n, role="State", key="X", elapsed=("boot_elapsed_s", elapsed),
                     quality=self.envelope([self.norm(run, name, 1.0)]))
            c.behavior(run, uid(name), on_ground=ground)

        summary = self.analyse()

        found = self.impacts()
        self.assertEqual({name: (row[0], row[1], row[3]["supports"], row[3]["opposes"], row[3]["unmet"])
                          for name, row in found.items() if name[0] != "x"}, {
            "p3": ("not_met", "p3", ["acceleration_peak", "in_air_before_peak"], [], ["observation_beside_the_peak"]),
            "q4": ("not_met", "q4", ["acceleration_peak", "in_air_before_peak"], ["landing_mode", "landing_phase"],
                   ["observation_beside_the_peak"]),
            "r3": ("insufficient", "r3", ["records_end_without_landing"], [], ["acceleration_peak"]),
            "s10": ("insufficient", "s10", ["records_end_without_landing"], [], ["acceleration_peak"]),
            "t4": ("not_met", "t4", ["records_end_without_landing"], ["no_acceleration_peak_before_end"],
                   ["acceleration_peak"]),
            "u3": ("candidate", "u3", ["acceleration_peak", "in_air_before_peak", "second_sensor"], [], []),
            "w2": ("insufficient", "w2", ["acceleration_peak", "in_air_before_peak"], [],
                   ["observation_beside_the_peak"]),
            "y2": ("candidate", "y2", ["acceleration_peak", "in_air_before_peak", "ground_contact_after_peak"], [], []),
            "z2": ("not_met", "z2", ["acceleration_peak", "in_air_before_peak"], [], ["observation_beside_the_peak"]),
            "v2": ("insufficient", "v2", ["acceleration_peak"], [], ["observation_beside_the_peak"])})
        # what is missing is named; a rule that is not met misses nothing
        self.assertEqual({name: row[2] for name, row in found.items() if row[0] != "insufficient"},
                         {name: [] for name in ("p3", "q4", "t4", "u3", "y2", "z2")} | {
                             name: [] for name, row in found.items() if name[0] == "x" and row[0] != "insufficient"})
        self.assertEqual(found["r3"][2], [{"requirement": "verified_measurement", "quantity": "acceleration_norm",
                                           "reasons": {"imu1": "reference_unconfirmed"}}])
        self.assertEqual(found["s10"][2], [{"requirement": "sample_in_window", "quantity": "acceleration_norm",
                                            "sensor": "imu1", "last_before_end_s": 9.0}])
        self.assertEqual(found["v2"][2], [{"requirement": "flight_state_before_peak"}])
        self.assertAlmostEqual(found["w2"][3]["episode"]["max_g"], 88.3 / 9.80665, places=5)
        # the ground after a peak stands beside it only where it is told from a landing; why it is not is named
        self.assertEqual(found["w2"][2], [{"requirement": "flight_phase_before_ground_contact"}])
        self.assertEqual({name: found[name][3]["not_counted"] for name in ("q4", "w2", "y2", "z2")}, {
            "q4": [{"observation": "ground_contact_after_peak", "reasons": ["landing_reported"], "after_peak_s": 1.0}],
            "w2": [{"observation": "ground_contact_after_peak", "reasons": ["no_flight_phase_reported"],
                    "after_peak_s": 1.0}],
            "y2": [],
            "z2": [{"observation": "ground_contact_after_peak", "reasons": ["landing_reported"], "after_peak_s": 2.0}]})
        self.assertEqual(self.weighed("q4"), [
            ("acceleration_peak", "supports", "q4", "q4", 0), ("ground_contact_after_peak", "context", "q5", "q5", 0),
            ("state_before_peak", "supports", "q1", "q4", 0), ("state_before_peak", "opposes", "ql1", "ql1", 0),
            ("state_before_peak", "opposes", "qp1", "qp1", 0)])
        self.assertEqual(sorted(self.weighed("y2")), [
            ("acceleration_peak", "supports", "y2", "y2", 0), ("ground_contact_after_peak", "supports", "y3", "y3", 0),
            ("state_before_peak", "supports", "y1", "y2", 0), ("state_before_peak", "supports", "yp1", "yp2", 0)])
        self.assertEqual(sorted(self.weighed("z2")), [
            ("acceleration_peak", "supports", "z2", "z2", 0), ("ground_contact_after_peak", "context", "z4", "z4", 0),
            ("landing_before_ground_contact", "context", "zl1", "zl1", 0),
            ("state_before_peak", "supports", "z1", "z3", 0), ("state_before_peak", "supports", "zp1", "zp2", 0)])
        self.assertEqual(self.weighed("t4"), [("last_record", "supports", "t4", "t4", 0),
                                              ("acceleration_before_end", "opposes", "t1", "t4", 0)])
        # the restart of X is no impact, and neither is the end of the records before it
        self.assertTrue(all(row[0] in ("not_met", "insufficient") for name, row in found.items() if name[0] == "x"))
        # the automatic landing of Q is no mode entered again and no target lost
        self.assertEqual({rule.split("/")[0] for rule in summary.assessments} & {"mode.reentry", "tracking.target_lost"},
                         set())
        self.assertEqual(summary.assessments["impact/candidate"], 2)
        self.assertEqual(summary.actions, {})

    def test_peaks_that_go_on_are_weighed_by_episode_and_a_reported_landing_is_no_impact(self):
        c = self.common
        run = c.run(uid("run-a"))
        # L (issue #203): a flight that lands as its source reports: airborne up to l30, the landing phase from
        # 30.5 s, the ground at l34. One sensor reads 6 g every second from l3 to l33, the other 1 g throughout
        items = {f"l{n}": [self.norm(run, f"l{n}", 1.0),
                           *([self.norm(run, f"l{n}", 6.0, sensor="imu2")] if 3 <= n <= 33 else [])]
                 for n in range(1, 35)}
        self.air(run, [f"l{n}" for n in range(36)], [1000.0 + n for n in range(36)], (1, *(0,) * 33, 1, 1), key="L",
                 items=items)
        for n in range(8):
            self.stated(run, f"lp{n}", 1001.5 + 4 * n, "flight_state", 2, "flight.phase.airborne", role="Phase")
        for n in range(4):
            self.stated(run, f"ll{n}", 1030.5 + n, "flight_state", 4, "flight.phase.landing", role="Phase")
        # H: the same sensor from h3 to h20 of a flight whose source reports no landing: airborne up to the ground
        # at h22, two seconds after the last peak
        self.air(run, [f"h{n}" for n in range(24)], [2000.0 + n for n in range(24)], (1, *(0,) * 21, 1, 1), key="H",
                 items={f"h{n}": [self.norm(run, f"h{n}", 6.0, sensor="imu2")] for n in range(3, 21)})
        for n in range(6):
            self.stated(run, f"hp{n}", 2001.5 + 4 * n, "flight_state", 2, "flight.phase.airborne", role="Phase")

        summary = self.analyse()

        found = self.impacts()
        alone = ["acceleration_peak", "in_air_before_peak"], [], ["observation_beside_the_peak"]
        # the run of 30 s is no occurrence. It is cut where the landing is reported and by the window; what reads the
        # same is one row, and the state of each part is its own
        self.assertEqual({name: (row[0], row[1], row[3]["supports"], row[3]["opposes"], row[3]["unmet"])
                          for name, row in found.items()}, {
            "l3": ("not_met", "l24", *alone), "l25": ("not_met", "l30", *alone),
            "l31": ("not_met", "l33", alone[0], ["landing_phase"], alone[2]),
            "h3": ("not_met", "h14", *alone), "h15": ("not_met", "h20", *alone)})
        ids = self.record_ids()
        self.assertEqual(found["l3"][3]["episode"], {
            "peaks": 22, "sensors": 1, "max_g": 6.0, "max_record_id": ids[uid("l3")], "from_at": 1003.0,
            "to_at": 1024.0, "episodes": 4})
        self.assertEqual([row[3]["run"] for name, row in found.items() if name[0] == "l"],
                         [{"peaks": 31, "from_at": 1003.0, "to_at": 1033.0}] * 3)
        # the ground follows the last peaks in the air and those of the landing: it is where the flight ends
        ended = ["landing_reported", "peaks_sustained"]
        self.assertEqual([found[name][3]["not_counted"] for name in ("l3", "l25", "l31")], [
            [], [{"observation": "ground_contact_after_peak", "reasons": ended, "after_peak_s": 4.0}],
            [{"observation": "ground_contact_after_peak", "reasons": ended, "after_peak_s": 1.0}]])
        # H reports no landing, and its peaks have gone on for 17 s: they end with the flight, they mark no moment
        self.assertEqual(found["h15"][3]["not_counted"], [
            {"observation": "ground_contact_after_peak", "reasons": ["peaks_sustained"], "after_peak_s": 2.0}])
        self.assertEqual(sorted(self.weighed("l25")), [
            ("acceleration_peak", "supports", "l25", "l30", 0),
            ("ground_contact_after_peak", "context", "l34", "l35", 0),
            ("landing_before_ground_contact", "context", "ll0", "ll3", 0),
            # what the other sensor read around the peaks is named, and decides nothing
            ("other_sensor_around_peak", "context", "l20", "l34", 0),
            ("state_before_peak", "supports", "l1", "l33", 0), ("state_before_peak", "supports", "lp0", "lp7", 0)])
        self.assertEqual(sorted(self.weighed("l31")), [
            ("acceleration_peak", "supports", "l31", "l33", 0),
            ("ground_contact_after_peak", "context", "l34", "l35", 0),
            ("other_sensor_around_peak", "context", "l26", "l34", 0),
            ("state_before_peak", "opposes", "ll0", "ll3", 0), ("state_before_peak", "supports", "l1", "l33", 0)])
        (other,) = [row[4] for row in self.evidence("impact") if row[0] == "other_sensor_around_peak"][:1]
        self.assertEqual(other, {"quantity": "acceleration_norm", "sensor": "imu1", "samples": 29, "max_g": 1.0})
        self.assertEqual(summary.assessments, {"impact/not_met": 5})

    def test_two_sensors_stand_beside_each_other_in_one_episode_and_nowhere_else_in_a_run(self):
        c = self.common
        run = c.run(uid("run-a"))
        # N: one sensor reads 6 g every second from n3 to n22 and the other 9 g at n5 alone. The flight lands as its
        # source reports, three seconds after the last peak
        items = {f"n{n}": [self.norm(run, f"n{n}", 9.0 if n == 5 else 1.0),
                           self.norm(run, f"n{n}", 6.0 if 3 <= n <= 22 else 1.0, sensor="imu2")] for n in range(1, 25)}
        self.air(run, [f"n{n}" for n in range(27)], [1000.0 + n for n in range(27)], (1, *(0,) * 24, 1, 1), key="N",
                 items=items)
        for n in range(6):
            self.stated(run, f"np{n}", 1001.5 + 4 * n, "flight_state", 2, "flight.phase.airborne", role="Phase")
        for n in range(3):
            self.stated(run, f"nl{n}", 1022.5 + n, "flight_state", 4, "flight.phase.landing", role="Phase")

        summary = self.analyse()

        found = self.impacts()
        # the two sensors are beside each other in the five seconds of n5 to n10, not over the run of twenty; and the
        # ground at its end is not put beside the peak of fifteen seconds before
        self.assertEqual({name: (row[0], row[1], row[3]["supports"][2:], row[3]["episode"]["sensors"])
                          for name, row in found.items()}, {
            "n3": ("not_met", "n4", [], 1), "n5": ("candidate", "n10", ["second_sensor"], 2),
            "n11": ("not_met", "n16", [], 1), "n17": ("not_met", "n22", [], 1)})
        ids = self.record_ids()
        ((session_id,),) = self.rows("SELECT DISTINCT session_id FROM assessment WHERE rule_id = 'impact'")
        self.assertEqual((found["n5"][3]["occurrence"], found["n5"][3]["run"]), (
            {"session_id": session_id, "first_record_id": ids[uid("n5")], "last_record_id": ids[uid("n10")]},
            {"peaks": 21, "from_at": 1003.0, "to_at": 1022.0}))
        self.assertEqual(found["n17"][3]["not_counted"][0]["reasons"], ["landing_reported", "peaks_sustained"])
        self.assertEqual(summary.assessments, {"impact/not_met": 3, "impact/candidate": 1})

    def test_a_session_that_ends_with_its_key_is_read_from_the_phase_its_source_last_reported(self):
        c = self.common
        run = c.run(uid("run-a"))
        takeoff, airborne, preflight, landed = (f"flight.phase.{name}" for name in ("takeoff", "airborne", "preflight",
                                                                                     "landed"))

        def phase(name, utc_s, key, code=None, meaning=None, file_ref=FILE_1):
            """A record of the session key at a time; with a code, it reports that flight_state too."""
            self.rec(run, name, "ios", file_ref=file_ref)
            c.sample(run, uid(name), utc_s, role="State", key=key)
            if code is not None:
                members = {} if meaning is None else {"semantic_version": 1, "semantic_key": meaning}
                entry = EventActionTest.meaning(code, evidence={"sha256": "ab"}, **members)
                c.behavior(run, uid(name), role="Phase", flight_state=str(code),
                           quality={"flight_state": {"context": {"code_meaning": entry}}})

        # A: a flight phase, then one preflight record at the end and no landing phase (the recording of the issue)
        for name, utc_s, code, meaning in (("a1", 101.0, 2, takeoff), ("a2", 102.0, 3, airborne),
                                           ("a3", 103.0, 3, airborne), ("a4", 103.2, 1, preflight)):
            phase(name, utc_s, "A", code, meaning)
        # B: the records end in a flight phase
        for name, utc_s in (("b1", 201.0), ("b2", 202.0)):
            phase(name, utc_s, "B", 3, airborne, FILE_2)
        # C: the source reports landed, then preflight
        for name, utc_s, code, meaning in (("c1", 301.0, 3, airborne), ("c2", 302.0, 5, landed), ("c3", 303.0, 1, preflight)):
            phase(name, utc_s, "C", code, meaning, FILE_3)
        # D: a flight phase last recorded long before the end of the key
        for name, utc_s, code, meaning in (("d1", 401.0, 3, airborne), ("d2", 410.0, None, None)):
            phase(name, utc_s, "D", code, meaning, FILE_4)
        # E: codes without a common meaning. F: no record of a phase at all
        for name, utc_s in (("e1", 501.0), ("e2", 502.0)):
            phase(name, utc_s, "E", 9, None, FILE_4)
        for name, utc_s in (("f1", 601.0), ("f2", 602.0)):
            phase(name, utc_s, "F", file_ref=FILE_4)

        summary = self.analyse()

        found = {row[2]: row for row in self.assessments() if row[0] == "record_end.flight_phase"}
        self.assertEqual({name: (row[1], row[3], row[4], row[5], row[7]["end_reading"]) for name, row in found.items()}, {
            "a3": ("insufficient", "a4", 103.0, 103.2, None),       # from the last airborne record to the end
            "b2": ("observed", "b2", 202.0, 202.0, "in_flight_phase"),
            "c3": ("observed", "c3", 303.0, 303.0, "landing_reported"),
            "d1": ("insufficient", "d2", 401.0, 410.0, None),
            "e2": ("insufficient", "e2", 502.0, 502.0, None), "f2": ("insufficient", "f2", 602.0, 602.0, None)})
        # the one preflight record is no landing, and the airborne phase is not drawn on to the end
        self.assertEqual(found["a3"][6], [{"requirement": "landing_phase", "after": airborne, "last_phase": preflight}])
        self.assertEqual({key: found["a3"][7][key] for key in ("last_phase", "previous_phase", "boundary")},
                         {"last_phase": preflight, "previous_phase": airborne, "boundary": "key_end"})
        self.assertAlmostEqual(found["a3"][7]["transition_s"], 0.2)
        self.assertEqual(found["d1"][6], [{"requirement": "phase_record_at_end", "last_phase": airborne,
                                           "before_end_s": 9.0}])
        self.assertEqual(found["e2"][6], [{"requirement": "semantic_key", "state_item": "flight_state", "value": "9"}])
        self.assertEqual(found["f2"][6], [{"requirement": "flight_phase_record"}])
        roles = self.named(self.rows(
            """SELECT e.role, e.kind, n.source_record_id, u.source_record_id
               FROM assessment_evidence e JOIN assessment a ON a.assessment_id = e.assessment_id
               JOIN norm_record n ON n.record_id = e.record_id JOIN norm_record u ON u.record_id = e.until_record_id
               JOIN norm_record f ON f.record_id = a.record_id
               WHERE a.rule_id = 'record_end.flight_phase' AND f.source_record_id = ? ORDER BY e.seq""", uid("a3")))
        self.assertEqual(roles, [("last_record", "boundary", "a4", "a4"), ("last_phase", "state_interval", "a4", "a4"),
                                 ("phase_before", "state_interval", "a2", "a3")])
        # an impact is left open only where a flight phase was reported and no landing is shown: A, B and D
        impacts = {row[2]: row[6] for row in self.assessments() if row[0] == "impact"}
        lacking = [{"requirement": "measurement", "quantity": "acceleration_norm"}]
        self.assertEqual(impacts, {"a4": lacking, "b2": lacking, "d2": lacking})
        self.assertEqual(summary.assessments, {"record_end.flight_phase/insufficient": 4,
                                               "record_end.flight_phase/observed": 2, "impact/insufficient": 3})
        self.assertEqual(self.rows("SELECT DISTINCT rule_version, limits FROM assessment WHERE rule_id = "
                                   "'record_end.flight_phase'"),
                         [("1", '["end_of_record_not_end_of_flight","reported_phase_only","no_impact_judged"]')])
        self.assertEqual(self.rows("SELECT count(*) FROM assessment WHERE status = 'candidate'"), [(0,)])
        # no boundary is made of a phase: the sessions keep the ends their keys give them
        kinds = {kind for (boundary,) in self.rows("SELECT boundary FROM flight_session")
                 for kind in (entry["kind"] for entry in json.loads(boundary))}
        self.assertEqual(kinds, {"key_start", "key_end"})

    def pair(self, *, fixes=True, phone_from=0, phone_to=30, noisy=False, peaks=(29,), ground_from=31):
        """An aircraft flight and a phone's records of it under one key, a record a second, neither of which lands.
        A sensor of the aircraft reads 9 g at a29 and its records end at a30. The phone writes a record 1.75 s
        before the aircraft's clock reads the time of it; phone_from and phone_to are the numbers of its first and
        last record. noisy: a second sensor of the aircraft reads 6 g at every record from a5 to a29. peaks: the
        records where the first reads 9 g. ground_from: the first record the aircraft reports the ground at."""
        c = self.common
        aircraft = c.run(uid("run-aircraft"))
        phone = c.run(uid("run-android"), input_ref=INPUT_B, parse_run=2)
        for run, platform, prefix, clock, input_ref, first in ((aircraft, "aircraft", "a", 0.0, INPUT_A, 0),
                                                               (phone, "android", "p", -1.75, INPUT_B, phone_from)):
            for n in range(first, 31 if platform == "aircraft" else phone_to + 1):
                name = f"{prefix}{n}"
                self.rec(run, name, platform, input_ref=input_ref)
                items = [self.norm(run, name, 9.0 if n in peaks else 1.0)] if platform == "aircraft" and n >= 25 else []
                if platform == "aircraft" and noisy and 5 <= n <= 29:
                    items.append(self.norm(run, name, 6.0, sensor="imu2"))
                position = {"lat": 37.0 + 0.00002 * n, "lon": 127.0} if fixes else {}
                c.sample(run, uid(name), 1000.0 + n + clock, role="State", key="K1",
                         quality=self.envelope(items) if items else None, **position)
                c.behavior(run, uid(name), on_ground=int(n == 0 or (platform == "aircraft" and n >= ground_from)))

    def test_a_linked_session_is_put_beside_a_peak_through_the_measured_clock_relation(self):
        from cerberus_engine.analysis.trace import Tracer
        self.pair()

        summary = self.analyse()

        ((link_id, offset, relation),) = self.rows(
            "SELECT link_id, offset_s, clock_relation FROM session_link WHERE state = 'linked'")
        relation = json.loads(relation)
        ids = self.record_ids()
        self.assertEqual((offset, relation["status"], relation["method"], relation["aircraft_minus_device_s"],
                          relation["error_s"], relation["pairs"]), (1.75, "measured", "track", 1.75, 0.05, 30))
        # the times it was measured over, on each clock, and the fixes it rests on
        self.assertEqual((relation["aircraft"], relation["device"]), (
            {"timeline": "utc", "clock": f"{INPUT_A.hex()}:UTC", "from_at": 1000.0, "to_at": 1029.0},
            {"timeline": "utc", "clock": f"{INPUT_B.hex()}:UTC", "from_at": 998.25, "to_at": 1027.25}))
        self.assertEqual(relation["records"][0], [ids[uid("a0")], ids[uid("p0")]])
        found = self.impacts()
        self.assertEqual({name: (row[0], row[1], row[3]["anchor"], row[3]["supports"]) for name, row in found.items()}, {
            "a29": ("candidate", "a29", "acceleration_episode",
                    ["acceleration_peak", "in_air_before_peak", "records_end_after_peak",
                     "linked_records_end_after_peak"]),
            "p30": ("candidate", "p30", "record_end", ["records_end_without_landing", "linked_acceleration_peak"])})
        # the row of the aircraft names the phone's records beside its own, and the row of the phone the aircraft's
        self.assertEqual(self.weighed("a29"), [
            ("acceleration_peak", "supports", "a29", "a29", 0), ("records_end_after_peak", "supports", "a30", "a30", 0),
            ("linked_records_end_after_peak", "supports", "p30", "p30", 1),
            ("state_before_peak", "supports", "a1", "a30", 0), ("linked_state_at_peak", "supports", "p1", "p30", 1)])
        self.assertEqual(self.weighed("p30"), [
            ("last_record", "supports", "p30", "p30", 0), ("linked_acceleration_peak", "supports", "a29", "a29", 1),
            ("state_before_peak", "supports", "a1", "a30", 1)])
        linked = self.named(self.rows(
            """SELECT n.source_record_id, e.role, e.link_id, e.from_at, e.shift_s, e.time_error_s, e.detail
               FROM assessment_evidence e JOIN norm_record n ON n.record_id = e.record_id
               WHERE e.role IN ('linked_records_end_after_peak', 'linked_acceleration_peak')"""))
        linked.sort()
        # the phone's last record at 1028.25 on its clock is 1030.0 on the aircraft's, a second after the peak; the
        # peak at 1029.0 is 1027.25 on the phone's, a second before its records end
        self.assertEqual([row[:6] for row in linked], [
            ("a29", "linked_acceleration_peak", link_id, 1029.0, -1.75, 0.05),
            ("p30", "linked_records_end_after_peak", link_id, 1028.25, 1.75, 0.05)])
        self.assertEqual(json.loads(linked[1][6]), {"kind": "last_observed", "after_peak_s": 1.0})
        self.assertEqual(found["p30"][3]["cross_source"][0]["apart_s"], 1.0)
        # the two rows are of one occurrence, the episode of the aircraft: it is counted once
        self.assertEqual(found["p30"][3]["occurrence"], found["a29"][3]["occurrence"])
        self.assertEqual(found["a29"][3]["occurrence"]["first_record_id"], ids[uid("a29")])
        self.assertEqual(summary.assessments["impact/candidate"], 2)
        # impact combines, so it does not carry the limit of the rules that read one session
        self.assertEqual(self.rows("SELECT DISTINCT rule_id FROM assessment WHERE limits LIKE '%linked_session_not_combined%'"),
                         [("record_end.without_landing",)])
        # the row of the phone traces to the records of the aircraft it rests on, and the link to its fixes
        (row,) = self.rows("""SELECT a.assessment_id FROM assessment a JOIN flight_session s USING (session_id)
                              WHERE a.rule_id = 'impact' AND s.source_type = 'android'""")[0]
        with Tracer(self.analysis, self.common.path, []) as tracer:
            self.assertIn(("linked_acceleration_peak_first", ids[uid("a29")]), tracer.records_of("assessment", row))
            self.assertIn(("clock_device", ids[uid("p0")]), tracer.records_of("session_link", link_id))

    def test_the_end_of_linked_records_stands_beside_the_last_peaks_of_a_run_that_is_over(self):
        # issue #203: a sensor of the aircraft reads the threshold for 24 s, the other at the last second alone, and
        # the records of both sessions end a second later
        self.pair(noisy=True)
        summary = self.analyse()
        found = self.impacts()
        self.assertEqual({name: (row[0], row[1], row[3]["supports"][2:]) for name, row in found.items()}, {
            "a5": ("not_met", "a23", []),
            "a24": ("candidate", "a29", ["second_sensor", "records_end_after_peak", "linked_records_end_after_peak"]),
            "p30": ("candidate", "p30", [])})
        self.assertEqual(found["a5"][3]["episode"]["episodes"], 4)
        # the end of the phone's records is seven seconds after the peaks before: it is not put beside them
        self.assertEqual([(entry["observation"], entry["combined"], entry.get("reason"), entry.get("apart_s"))
                          for entry in found["a5"][3]["cross_source"]],
                         [("state_at_peak", True, None, None), ("records_end", False, "outside_window", 7.0)])
        # one occurrence in two rows: the last five seconds of the run, with the peaks of both sensors
        self.assertEqual(found["p30"][3]["occurrence"], found["a24"][3]["occurrence"])
        entry = found["p30"][3]["cross_source"][0]
        self.assertEqual((entry["combined"], entry["apart_s"], entry["time_error_s"], entry["episode"]["peaks"],
                          entry["episode"]["sensors"], entry["episode"]["max_g"]), (True, 1.0, 0.05, 7, 2, 9.0))
        self.assertEqual(summary.assessments["impact/candidate"], 2)

    def test_the_end_of_linked_records_stands_beside_the_peak_in_the_air_and_not_the_one_on_the_ground(self):
        # 9 g at a28 in the air, the ground at a29 with 9 g again, and the phone's records end a second later with
        # no landing shown: the run of two peaks is cut where the ground is reported
        self.pair(peaks=(28, 29), ground_from=29)
        self.analyse()
        found = self.impacts()
        self.assertEqual({name: (row[0], row[1], row[3]["supports"][2:], row[3]["opposes"])
                          for name, row in found.items()}, {
            "a28": ("candidate", "a28", ["linked_records_end_after_peak"], []),
            # the end follows the peak on the ground as well, and the ground stands against that one
            "a29": ("not_met", "a29", ["linked_records_end_after_peak"], ["on_ground"]),
            "p30": ("candidate", "p30", [], [])})
        # nothing reports a flight phase, so the ground itself is not counted: the candidate rests on the phone
        self.assertEqual(found["a28"][3]["not_counted"][0]["reasons"], ["no_flight_phase_reported"])
        # the phone's row is of the peak in the air; the one on the ground is named and not what it stands beside
        self.assertEqual(found["p30"][3]["occurrence"], found["a28"][3]["occurrence"])
        self.assertEqual([(entry["combined"], entry.get("reason"), entry.get("readings"), entry["apart_s"])
                          for entry in found["p30"][3]["cross_source"]],
                         [(True, None, None, 2.0), (False, "not_in_the_air", ["on_ground"], 1.0)])
        self.assertEqual([row[:2] for row in self.weighed("p30") if row[4]],
                         [("linked_acceleration_peak", "supports"), ("state_before_peak", "supports")])

    def test_linked_records_that_end_while_the_peaks_go_on_stand_beside_none_of_them(self):
        # the phone's records end at p20, 1020 s on the aircraft's clock, and the sensor reads the threshold from
        # a5 to a29: the end lies within five seconds of the peaks before it, and is not where they stop
        self.pair(noisy=True, phone_to=20)
        self.analyse()
        found = self.impacts()
        self.assertEqual({name: (row[0], row[1], row[3]["supports"][2:], row[3]["opposes"])
                          for name, row in found.items()}, {
            "a5": ("not_met", "a23", [], []),
            "a24": ("candidate", "a29", ["second_sensor", "records_end_after_peak"], []),
            "p20": ("not_met", "p20", [], ["linked_peaks_go_on_after_end"])})
        ended = [entry for entry in found["a5"][3]["cross_source"] if entry["observation"] == "records_end"]
        self.assertEqual([(entry["combined"], entry["reason"], entry["apart_s"]) for entry in ended],
                         [(False, "end_before_last_peak", -3.0)])
        self.assertEqual(self.weighed("p20")[1][:2], ("linked_acceleration_before_end", "opposes"))

    def test_a_linked_session_is_not_combined_where_the_clock_relation_does_not_reach(self):
        # no fixes: the relation is measured at the takeoff alone, between records a second apart, and the peak lies
        # 28 s after it
        self.pair(fixes=False)
        self.analyse()
        ((relation,),) = self.rows("SELECT clock_relation FROM session_link WHERE state = 'linked'")
        relation = json.loads(relation)
        self.assertEqual((relation["status"], relation["method"], relation["aircraft_minus_device_s"],
                          relation["error_s"], relation["aircraft"]["to_at"], relation["track"]),
                         ("measured", "boundaries", 1.75, 1.0, 1001.0, "no_track_pairs"))
        found = self.impacts()
        # the aircraft has its own records beside the peak; the phone has no acceleration of its own
        self.assertEqual({name: (row[0], row[3]["supports"]) for name, row in found.items()}, {
            "a29": ("candidate", ["acceleration_peak", "in_air_before_peak", "records_end_after_peak"]),
            "p30": ("insufficient", ["records_end_without_landing"])})
        self.assertEqual([(entry["observation"], entry["combined"], entry["reason"])
                          for entry in found["a29"][3]["cross_source"]],
                         [("state_at_peak", False, "outside_measured_span"),
                          ("records_end", False, "outside_measured_span")])
        self.assertEqual([(entry["requirement"], entry.get("for")) for entry in found["p30"][2]],
                         [("measurement", None), ("clock_relation", "linked_acceleration")])
        self.assertEqual(found["p30"][2][1]["not_combined"][0]["reason"], "outside_measured_span")
        self.assertEqual(self.rows("SELECT count(*) FROM assessment_evidence WHERE link_id IS NOT NULL"), [(0,)])

    def test_a_link_without_a_measured_clock_relation_establishes_no_order(self):
        # the phone's records start in the air and there are no fixes: nothing pairs the two clocks
        self.pair(fixes=False, phone_from=1)
        self.analyse()
        ((state, offset, relation),) = self.rows("SELECT state, offset_s, clock_relation FROM session_link")
        self.assertEqual((state, offset, json.loads(relation)),
                         ("linked", None, {"status": "not_measured", "reason": "no_track_pairs"}))
        found = self.impacts()
        self.assertEqual({name: row[0] for name, row in found.items()}, {"a29": "candidate", "p30": "insufficient"})
        entry = found["p30"][2][1]["not_combined"][0]
        self.assertEqual((entry["reason"], entry["clock_relation"], entry["combined"]),
                         ("clock_relation_not_measured", "no_track_pairs", False))
        self.assertEqual(self.rows("SELECT count(*) FROM assessment_evidence WHERE link_id IS NOT NULL"), [(0,)])


class EvidenceFixture:
    """An Evidence DB built from the repository migration, holding one input."""

    def __init__(self, folder: Path, input_ref: bytes, name: str = "evidence.sqlite3"):
        self.path = folder / name
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.executescript((REPO / "database/evidence/migrations/0001_init.sql").read_text(encoding="utf-8"))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute(
            """INSERT INTO investigation_case (case_id, case_name, case_number, case_status, workspace_uri, opened_at)
               VALUES (?, 'test', ?, 'OPEN', 'file:///case', '2026-01-01T00:00:00Z')""", (CASE, name))
        self.db.execute(
            """INSERT INTO input_source (input_source_id, case_id, source_kind, original_uri, source_sha256)
               VALUES (?, ?, 'TAR', 'file:///evidence.tar', ?)""", (input_ref, CASE, "b" * 64))
        self.input_ref = input_ref

    def file(self, file_id, logical_path, *, parent=None, entry_type="file", sha256="c" * 64):
        self.db.execute(
            """INSERT INTO file_entry (file_entry_id, input_source_id, parent_file_id, entry_type, logical_path,
                   vfs_path_spec, size_bytes, sha256, hash_status, access_state, discovered_at)
               VALUES (?, ?, ?, ?, ?, '{"member":1}', 10, ?, 'COMPUTED', 'READY', '2026-01-01T00:00:00Z')""",
            (file_id, self.input_ref, parent, entry_type, logical_path, sha256))

    def target(self, target_id, parse_run, members):
        """A READY target with members [(file_id, snapshot)] and its first parse run, SUCCEEDED."""
        self.db.execute(
            """INSERT INTO parsing_target (target_id, case_id, profile_key, profile_version, data_format,
                   target_fingerprint, target_status, created_at)
               VALUES (?, ?, 'potensic.atom2.ios.flight_log', '1', 'flight_log', ?, 'READY', '2026-01-01T00:00:00Z')""",
            (target_id, CASE, target_id.hex()))
        for n, (file_id, snapshot) in enumerate(members):
            self.db.execute(
                """INSERT INTO target_file (target_file_id, target_id, file_entry_id, file_role, is_required,
                       content_hash_snapshot) VALUES (?, ?, ?, 'primary', 1, ?)""",
                (bytes([n + 40]) * 16, target_id, file_id, snapshot))
        self.db.execute(
            """INSERT INTO parse_run (parse_run_id, target_id, attempt_number, plugin_id, plugin_version, parse_status,
                   parsed_record_count, started_at, finished_at)
               VALUES (?, ?, 1, 'potensic_atom2', '0.5.0', 'SUCCEEDED', 2, '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z')""",
            (parse_run, target_id))

    def close(self):
        self.db.close()


class TraceTest(EngineCase):
    def evidence(self, input_ref=INPUT_A, name="evidence.sqlite3"):
        fixture = EvidenceFixture(self.folder, input_ref, name)
        self.addCleanup(fixture.close)
        return fixture

    def tracer(self, *evidence):
        from cerberus_engine.analysis.trace import Tracer
        tracer = Tracer(self.analysis, self.common.path, [e.path for e in evidence])
        self.addCleanup(tracer.close)
        return tracer

    def test_a_record_is_traced_to_its_file_the_files_around_it_and_its_place(self):
        c = self.common
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0, role="state_sample")
        c.sample(run, c.record(run, "r2", "ios", file_ref=FILE_2), 11.0)
        self.analyse()
        e = self.evidence()
        e.file(CONTAINER, "evidence.tar", entry_type="archive")
        e.file(FILE_1, "Documents/FlightLogFiles/10.txt", parent=CONTAINER)
        e.file(FILE_2, "Documents/FlightLogFiles/11.txt", parent=CONTAINER)
        e.target(bytes([30]) * 16, bytes([1]) * 16, [(FILE_1, "c" * 64), (FILE_2, "d" * 64)])

        tracer = self.tracer(e)
        ids = self.record_ids()
        result = tracer.trace(ids["r1"])

        self.assertEqual(result["analysis"], {"record_id": ids["r1"], "analysis_run_id": 1, "source_record_id": "r1",
                                              "source_type": "ios", "utc_s": 10.0})
        common = result["common"]
        self.assertEqual((common["record_kind"], common["source_input_ref"], common["source_file_ref"],
                          common["record_locator"]), ("state_sample", INPUT_A.hex(), FILE_1.hex(), {"line": 1}))
        self.assertEqual((common["run"]["common_run_id"], common["run"]["plugin_id"], common["run"]["source_parse_run_id"]),
                         ("run-ios", PLUGIN, (bytes([1]) * 16).hex()))
        self.assertEqual(common["rows"], [{"table": "time_position", "occurrence": 0, "observation_role": "state_sample",
                                           "source_location": json.loads(LOCATION)}])
        evidence = result["evidence"]
        self.assertEqual(evidence["database"], str(e.path))
        self.assertEqual((evidence["input_source"]["input_source_id"], evidence["input_source"]["source_kind"]),
                         (INPUT_A.hex(), "TAR"))
        self.assertEqual((evidence["file"]["file_entry_id"], evidence["file"]["logical_path"], evidence["file"]["vfs_path_spec"]),
                         (FILE_1.hex(), "Documents/FlightLogFiles/10.txt", {"member": 1}))
        self.assertEqual([(x["file_entry_id"], x["logical_path"]) for x in evidence["containers"]],
                         [(CONTAINER.hex(), "evidence.tar")])
        self.assertEqual((evidence["parse_run"]["parse_status"], evidence["parse_run"]["attempt_number"],
                          evidence["target"]["profile_key"], evidence["target"]["file_role"]),
                         ("SUCCEEDED", 1, "potensic.atom2.ios.flight_log", "primary"))
        self.assertIs(evidence["file_hash_matches_target"], True)
        self.assertIsNone(result["missing"])
        self.assertIs(tracer.trace(ids["r2"])["evidence"]["file_hash_matches_target"], False)   # snapshot d…, file c…

    def test_rows_of_the_analysis_tables_name_their_records(self):
        c = self.common
        aircraft = c.run("run-aircraft", parse_run=1)
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        self.flight(aircraft, "aircraft", ("a0", "a1", "a2", "a3"), (1000.0, 1010.0, 1100.0, 1110.0), input_ref=INPUT_A, key="K1")
        self.flight(phone, "android", ("p0", "p1", "p2", "p3"), (998.0, 1008.0, 1098.5, 1108.5), input_ref=INPUT_B, key="K1")
        c.app(phone, "p0", email="pilot@example.com")
        self.analyse()
        ids = self.record_ids()
        db = sqlite3.connect(self.analysis)
        aircraft_session = db.execute("SELECT session_id FROM flight_session WHERE source_type = 'aircraft'").fetchone()[0]
        action = db.execute("SELECT coalesce(max(action_id), 0) + 1 FROM action").fetchone()[0]
        event = db.execute("SELECT coalesce(max(event_id), 0) + 1 FROM event").fetchone()[0]
        db.execute("INSERT INTO action (action_id, session_id, link_state) VALUES (?, ?, 'unlinked')",
                   (action, aircraft_session))
        db.execute("INSERT INTO event (event_id, record_id, action_id, step, step_no, matched_by, event_type, meaning) "
                   "VALUES (?, ?, ?, 'request', 0, 'order', 'request', 'confirmed')", (event, ids["a1"], action))
        db.execute("INSERT INTO event (event_id, record_id, prev_record_id, action_id, step, step_no, matched_by, "
                   "event_type, state_item, meaning) "
                   "VALUES (?, ?, ?, ?, 'state_change', 1, 'order', 'state_change', 'on_ground', 'confirmed')",
                   (event + 1, ids["a3"], ids["a2"], action))
        db.execute("INSERT INTO time_basis (basis_id, analysis_run_id, basis_kind, method, basis_records) "
                   "VALUES (1, 1, 'clock_align', 'test', ?)", (json.dumps([ids["p0"], ids["p1"]]),))
        db.commit()
        db.close()

        tracer = self.tracer()
        roles = lambda table, row: [(role, record_id) for role, record_id in tracer.records_of(table, row)]  # noqa: E731
        self.assertEqual(roles("norm_record", ids["a1"]), [("record", ids["a1"])])
        self.assertEqual(roles("identity", 1), [("identity", ids["p0"])])
        self.assertEqual(roles("flight_session", aircraft_session), [   # boundaries in time order, then the points
            ("key_start", ids["a0"]), ("takeoff", ids["a1"]), ("landing", ids["a3"]), ("key_end", ids["a3"])])
        self.assertEqual(roles("session_link", 1), [("aircraft", ids["a1"]), ("device", ids["p1"]),
                                                    ("aircraft", ids["a3"]), ("device", ids["p3"]),
                                                    # the clock relation: each boundary and the record before it
                                                    ("clock_aircraft", ids["a1"]), ("clock_device", ids["p1"]),
                                                    ("clock_aircraft", ids["a0"]), ("clock_device", ids["p0"]),
                                                    ("clock_aircraft", ids["a3"]), ("clock_device", ids["p3"]),
                                                    ("clock_aircraft", ids["a2"]), ("clock_device", ids["p2"]),
                                                    ("aircraft_key_start", ids["a0"]), ("aircraft_key_end", ids["a3"]),
                                                    ("device_key_start", ids["p0"]), ("device_key_end", ids["p3"])])
        self.assertEqual(roles("action", action), [("step 0 request", ids["a1"]), ("step 1 state_change", ids["a3"]),
                                                   ("step 1 before_change", ids["a2"])])
        self.assertEqual(roles("event", event + 1), [("event", ids["a3"]), ("before_change", ids["a2"])])
        self.assertEqual(roles("time_basis", 1), [("basis", ids["p0"]), ("basis", ids["p1"])])
        traced = tracer.trace_row("session_link", 1)
        self.assertEqual([(r["role"], r["analysis"]["source_record_id"], r["evidence"]) for r in traced["records"]],
                         [("aircraft", "a1", None), ("device", "p1", None), ("aircraft", "a3", None), ("device", "p3", None),
                          ("clock_aircraft", "a1", None), ("clock_device", "p1", None),
                          ("clock_aircraft", "a0", None), ("clock_device", "p0", None),
                          ("clock_aircraft", "a3", None), ("clock_device", "p3", None),
                          ("clock_aircraft", "a2", None), ("clock_device", "p2", None),
                          ("aircraft_key_start", "a0", None), ("aircraft_key_end", "a3", None),
                          ("device_key_start", "p0", None), ("device_key_end", "p3", None)])
        self.assertTrue(all(r["missing"].startswith("No Evidence DB was given") for r in traced["records"]))
        for table, row, code in (("norm_record", 999, "INPUT_NOT_FOUND"), ("flight_session", 999, "INPUT_NOT_FOUND"),
                                 ("source_record", 1, "UNSUPPORTED_FORMAT")):
            with self.assertRaises(AnalysisError) as raised:
                tracer.records_of(table, row)
            self.assertEqual(raised.exception.code, code)
        with self.assertRaises(AnalysisError) as raised:
            tracer.trace(999)
        self.assertEqual(raised.exception.code, "INPUT_NOT_FOUND")

    def test_a_common_db_that_changed_after_the_analysis_is_refused(self):
        c = self.common
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        self.analyse()
        c.sample(run, c.record(run, "r2", "ios"), 11.0)
        with self.assertRaises(AnalysisError) as raised:
            self.tracer().trace(self.record_ids()["r1"])
        self.assertEqual(raised.exception.code, "PARSE_CHECKSUM_MISMATCH")

    def test_a_link_on_equal_session_keys_traces_the_key_ends_of_both_sessions(self):
        # issue #104: the link had no offset pairs, track or clock samples, and its trace was empty
        c = self.common
        aircraft = c.run("run-aircraft")
        phone = c.run("run-android", input_ref=INPUT_B, parse_run=2)
        for name, utc_s in (("a0", 100.0), ("a1", 150.0), ("a2", 200.0)):
            c.sample(aircraft, c.record(aircraft, name, "aircraft"), utc_s, key="K1")
        for name, utc_s in (("p0", 110.0), ("p1", 190.0)):
            c.sample(phone, c.record(phone, name, "android", input_ref=INPUT_B), utc_s, key="K1")
        self.analyse()
        ids = self.record_ids()
        link_id, state, offset_records, matched = self.rows("SELECT link_id, state, offset_records, matched FROM session_link")[0]
        self.assertEqual((state, offset_records, json.loads(matched)["group_key"]), ("linked", None, "K1"))

        traced = self.tracer().trace_row("session_link", link_id)
        self.assertEqual([(r["role"], r["analysis"]["record_id"]) for r in traced["records"]],
                         [("aircraft_key_start", ids["a0"]), ("aircraft_key_end", ids["a2"]),
                          ("device_key_start", ids["p0"]), ("device_key_end", ids["p1"])])
        self.assertTrue(all(r["common"] is not None for r in traced["records"]))
        self.assertNotIn("missing", traced)

        db = sqlite3.connect(self.analysis)         # a session that no longer holds the link's key gives no records
        with db:
            db.execute("UPDATE flight_session SET group_key = 'K2' WHERE source_type = 'android'")
        db.close()
        traced = self.tracer().trace_row("session_link", link_id)
        self.assertEqual([r["role"] for r in traced["records"]], ["aircraft_key_start", "aircraft_key_end"])
        self.assertEqual(traced["missing"], [{"ground": "group_key", "side": "device", "reason": "session_key_differs"}])

    def test_in_rollback_mode_an_open_trace_does_not_block_a_load_and_sees_it(self):
        # issue #106: a trace kept open held a read lock that blocked loads into the COMMON DB
        c = self.common
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        self.analyse()
        tracer = self.tracer()
        record_id = self.record_ids()["r1"]
        self.assertEqual(tracer.trace(record_id)["analysis"]["source_record_id"], "r1")
        c.db.execute("PRAGMA busy_timeout = 0").fetchall()
        c.sample(run, c.record(run, "r2", "ios"), 11.0)                 # not blocked by the open trace
        with self.assertRaises(AnalysisError) as raised:
            tracer.trace(record_id)
        self.assertEqual(raised.exception.code, "INPUT_READ_FAILED")

    def test_a_change_only_in_the_wal_after_the_analysis_is_refused(self):
        # issue #93: the DB file is unchanged, the commit is only in the -wal
        c = self.common
        wal_mode(c)
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        self.analyse()
        traced = self.tracer().trace(self.record_ids()["r1"])          # an unchanged DB is traced
        self.assertEqual(traced["analysis"]["source_record_id"], "r1")
        file_sha = hashlib.sha256(c.path.read_bytes()).hexdigest()
        c.sample(run, c.record(run, "r2", "ios"), 11.0)
        self.assertEqual(hashlib.sha256(c.path.read_bytes()).hexdigest(), file_sha)
        with self.assertRaises(AnalysisError) as raised:
            self.tracer().trace(self.record_ids()["r1"])
        self.assertEqual(raised.exception.code, "PARSE_CHECKSUM_MISMATCH")

    def test_evidence_dbs_that_cannot_be_used_are_refused(self):
        c = self.common
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        self.analyse()
        one, two = self.evidence(name="one.sqlite3"), self.evidence(name="two.sqlite3")        # the same input twice
        with self.assertRaises(AnalysisError) as raised:
            self.tracer(one, two)
        self.assertEqual(raised.exception.code, "INPUT_READ_FAILED")
        other = self.folder / "other.sqlite3"
        sqlite3.connect(other).close()
        from cerberus_engine.analysis.trace import Tracer
        with self.assertRaises(AnalysisError) as raised:
            Tracer(self.analysis, c.path, [other])
        self.assertEqual(raised.exception.code, "UNSUPPORTED_VERSION")
        with self.assertRaises(AnalysisError) as raised:
            Tracer(self.analysis, c.path, [self.folder / "missing.sqlite3"])
        self.assertEqual(raised.exception.code, "INPUT_NOT_FOUND")

    def test_the_command_line_prints_the_trace_or_the_error(self):
        import contextlib
        import io
        from cerberus_engine.analysis.trace import main
        c = self.common
        run = c.run("run-ios", parse_run=1)
        c.sample(run, c.record(run, "r1", "ios"), 10.0)
        self.analyse()
        record = str(self.record_ids()["r1"])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["--analysis", str(self.analysis), "--common", str(c.path), "--record", record]), 0)
            self.assertEqual(main(["--analysis", str(self.analysis), "--common", str(c.path), "--record", "999"]), 1)
        self.assertEqual(json.loads(out.getvalue())["common"]["source_record_id"], "r1")
        self.assertEqual(json.loads(err.getvalue())["code"], "INPUT_NOT_FOUND")


class TrackOffsetTest(unittest.TestCase):
    """The track shift of 11.2 on fixes made here: (utc_s, lat, lon, record_id)."""

    @staticmethod
    def fixes(times, *, clock=0.0, step=0.00045, first_id=1):
        """Fixes along a line north at 50 m/s; a fix is written at its true time plus clock."""
        return [(t + clock, 37.0 + step * t, 127.0, first_id + n) for n, t in enumerate(times)]

    def test_aircraft_fixes_more_than_the_track_gap_apart_are_not_joined(self):
        device = self.fixes([10.2 + 0.2 * n for n in range(29)], clock=-1.0, first_id=2000)   # true times 10.2 to 15.8
        whole = self.fixes([0.5 * n for n in range(61)], first_id=1000)
        shift = links.track_offset(whole, device)
        self.assertEqual(shift.offset_s, 1.0)
        holed = [fix for fix in whole if not 10.0 < fix[0] < 16.0]                           # 6 s without a fix
        self.assertIsNone(links.track_offset(holed, device))

    def test_a_device_fix_is_paired_with_the_nearer_aircraft_fix(self):
        aircraft = self.fixes([float(n) for n in range(15)], first_id=100)
        device = self.fixes([n + 0.8 for n in range(12)], first_id=200)
        times = [fix[0] for fix in aircraft]
        cost, records = links._shift_cost(aircraft, times, device, 0.0)
        self.assertAlmostEqual(cost, 0.0, places=6)
        self.assertEqual(records, [[101 + n, 200 + n] for n in range(12)])                 # 0.8 s on: the next one
        cost, records = links._shift_cost(aircraft, times, device, -0.6)
        self.assertEqual(records, [[100 + n, 200 + n] for n in range(12)])                 # 0.2 s on: the earlier one

    def score(self, curve):
        """track_offset with the score of each shift given by curve (None: too few pairs)."""
        def fake(aircraft, times, device, shift):
            value = curve(round(shift, 2))
            return None if value is None else (value, [[1, 2]] * 10)
        with mock.patch.object(links, "_shift_cost", fake):
            return links.track_offset([], [])

    def test_the_score_has_to_rise_on_both_sides(self):
        both = self.score(lambda s: abs(s - 2.0))
        self.assertEqual((both.offset_s, both.summary["median_m"], both.summary["rise_m"]), (2.0, 0.0, 5.0))
        one = self.score(lambda s: abs(s - 2.0) if s < 2.0 else 0.1 * (s - 2.0))      # 0.5 m on the right
        self.assertIsNone(one)
        far = self.score(lambda s: 60.0 + abs(s - 2.0))                                   # never within 50 m
        self.assertIsNone(far)

    def test_a_best_shift_at_the_end_of_what_can_be_scored_is_not_taken(self):
        self.assertIsNone(self.score(lambda s: s if s >= 0 else None))                    # nothing left of 0
        self.assertIsNone(self.score(lambda s: -s if s <= 0 else None))                   # nothing right of 0

    def test_the_clock_fit_gives_the_shift_with_the_error_the_tracks_leave(self):
        aircraft = self.fixes([0.5 * n for n in range(121)], first_id=1000)
        device = self.fixes([10.0 + 0.5 * n for n in range(60)], clock=-1.0, first_id=2000)
        found, reason = links.clock_fit(aircraft, device)
        self.assertEqual((found["shift_s"], found["error_s"], reason), (1.0, 0.05, None))
        self.assertEqual((found["device_span"], found["records"][0]), ((9.0, 38.5), [1020, 2000]))
        # a shift the pair already has is kept, and its error reaches to the shifts that no longer fit
        given, _ = links.clock_fit(aircraft, device, 1.2)
        self.assertEqual((given["shift_s"], round(given["error_s"], 6)), (1.2, 0.25))
        # a flight that hovers but for ten seconds: the mean distance settles the time where a median would not
        path = lambda t: min(max(t - 100.0, 0.0), 10.0)      # noqa: E731
        hover = [(0.5 * k, 37.0 + 0.00045 * path(0.5 * k), 127.0, k) for k in range(441)]
        late = [(t - 1.0, lat, lon, 9000 + n) for t, lat, lon, n in hover[40:400]]
        self.assertEqual(statistics.median(links._shift_distances(hover, [f[0] for f in hover], late, 20.0)[0]), 0.0)
        settled, _ = links.clock_fit(hover, late)
        self.assertEqual((settled["shift_s"], settled["error_s"]), (1.0, 0.05))
        # a track that stays in one place fits every shift: it does not settle the time
        still = [(t, 37.0, 127.0, n) for n, t in enumerate(0.5 * k for k in range(121))]
        self.assertEqual(links.clock_fit(still, [(t - 1.0, lat, lon, 5000 + n) for t, lat, lon, n in still[20:80]]),
                         (None, "not_settled"))
        self.assertEqual(links.clock_fit(aircraft, device[:5]), (None, "no_track_pairs"))

    def test_an_end_follows_a_peak_only_where_the_error_of_the_clocks_leaves_no_doubt(self):
        from cerberus_engine.analysis.assess import Assessor
        # the end minus the last peak of the episode, and of its run; the error of the clocks. The window is 5 s
        follows = Assessor._follows
        self.assertEqual((follows(1.0, 1.0, 0.05), follows(4.0, 4.0, 1.0), follows(1.168, 1.168, 0.25)),
                         ((True, None),) * 3)
        # outside the window; before the last peak of the episode, or of a run that goes on after it
        self.assertEqual((follows(8.0, 8.0, 1.0), follows(-1.0, -1.0, 0.5), follows(3.0, -9.0, 0.05)),
                         ((False, "outside_window"), (False, "end_before_last_peak"), (False, "end_before_last_peak")))
        # what the error leaves open: whether the end lies after the peak at all, and the window
        self.assertEqual((follows(-0.2, -0.2, 0.5), follows(0.2, 0.2, 0.5), follows(1.0, 1.0, 4.5)),
                         ((None, "order_not_established"),) * 3)
        self.assertEqual((follows(4.5, 4.5, 1.0), follows(3.0, 3.0, 2.5)), ((None, "time_error_exceeds_window"),) * 2)


class StepRuleTest(unittest.TestCase):
    def test_a_record_is_read_only_on_its_own_stretch(self):
        rec = Rec(1, "r", "aa", PLUGIN, "aircraft", "ff", 0, None, None, rel_s=3.0, rel_base="aa|clock|c|boot_elapsed_s",
                  rel_seg=1)
        self.assertEqual((links._own(rec, rec.rel_clock), links._own(rec, "aa|clock|c|boot_elapsed_s#0"),
                          links._own(rec, "utc")), (3.0, None, None))

    def test_acquisition_condition(self):
        self.assertEqual(condition({"aircraft": True, "android": False, "ios": True}), "both")
        self.assertEqual(condition({"aircraft": True, "android": False, "ios": False}), "aircraft_only")
        self.assertEqual(condition({"aircraft": False, "android": True, "ios": True}), "device_only")
        self.assertIsNone(condition({"aircraft": False, "android": False, "ios": False}))

    def test_record_time(self):
        self.assertEqual(record_time(None).time_status, "unconfirmed")
        sample = record_time(RecordTimes(samples=(5.0,), media_starts=(9.0,), media_ends=(12.0,)))
        self.assertEqual((sample.utc_s, sample.end_utc_s, sample.time_status, sample.ambiguous), (5.0, None, "confirmed", False))
        only_end = record_time(RecordTimes(media_ends=(12.0,)))
        self.assertEqual((only_end.utc_s, only_end.end_utc_s, only_end.time_status), (None, 12.0, "confirmed"))
        two = record_time(RecordTimes(samples=(5.0, 6.0)))
        self.assertEqual((two.utc_s, two.time_status, two.ambiguous), (None, "unconfirmed", True))

    def test_mask(self):
        self.assertEqual(mask("aircraft", "ABCDEFGHIJ"), "ABCD****IJ")
        self.assertEqual(mask("aircraft", "ABC"), "A**")
        self.assertEqual(mask("account", "a@b.c"), "a*@b.c")
        self.assertEqual(mask("account", "no-at-sign"), "no-a****gn")
        self.assertEqual(mask("device", "SM-N976B"), "SM-N976B")
        self.assertEqual(mask("app", "com.example.app"), "com.example.app")


if __name__ == "__main__":
    unittest.main()
