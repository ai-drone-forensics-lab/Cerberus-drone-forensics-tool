"""Analysis run on a COMMON DB built from the repository migrations.

Run row and base records, step 0 (acquisition), step 1 (record time), step 2 (position check),
step 3 (sessions, identifiers) and step 6 (tracks).
"""

import hashlib
import json
import math
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "engine" / "src"))

from cerberus_engine.analysis import AnalysisError, run_analysis  # noqa: E402
from cerberus_engine.analysis.acquisition import condition  # noqa: E402
from cerberus_engine.analysis.common_db import RecordTimes  # noqa: E402
from cerberus_engine.analysis.identity import mask  # noqa: E402
from cerberus_engine.analysis.record_time import record_time  # noqa: E402

INPUT_A, INPUT_B, INPUT_C, INPUT_D, FILE_1, FILE_2, FILE_3, FILE_4, CASE = (
    bytes([n]) * 16 for n in (1, 2, 4, 7, 3, 5, 6, 8, 9))
LOCATION = '{"record_locator":{"line":1},"fields":[{"field_path":"t"}]}'
PLUGIN = "potensic_atom2"
BASES = {   # (basis_kind, variant) -> unit, time_basis, coordinate_frame
    ("time", "UTC"): ("s", "UTC", None), ("time", "relative"): ("s", "relative", None),
    ("position", "WGS84"): ("deg", None, "WGS84"), ("position", "NEU"): ("m", None, "NEU"),
    ("position", "NEU2"): ("m", None, "NEU"), ("height", "takeoff"): ("m", None, None),
    ("position", "GNSS_NATIVE"): ("deg", None, "GNSS_NATIVE"), ("position", "SOURCE_LOCAL"): ("m", None, "SOURCE_LOCAL"),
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

    def _basis(self, run_id, kind="time", variant="UTC"):
        basis_id = f"{run_id}.{kind}.{variant}"
        unit, time_basis, frame = BASES[(kind, variant)]
        self.db.execute(
            """INSERT OR IGNORE INTO value_basis (basis_id, common_run_id, basis_kind, basis_key, unit, time_basis,
                   coordinate_frame, definition_json) VALUES (?, ?, ?, ?, ?, ?, ?, '{"description":"test"}')""",
            (basis_id, run_id, kind, variant, unit, time_basis, frame),
        )
        return basis_id

    def sample(self, run_id, record_id, utc_s=None, occurrence=0, *, role=None, lat=None, lon=None, x=None, y=None,
               height=None, height_ref=None, status=None, key=None, elapsed=None, frame=None):
        """One time_position row. elapsed is (column, seconds); frame names the position basis."""
        columns = {"boot_elapsed_s": None, "log_elapsed_s": None, "flight_elapsed_s": None}
        if elapsed is not None:
            columns[elapsed[0]] = elapsed[1]
        timed = utc_s is not None or elapsed is not None
        time_basis = self._basis(run_id, "time", "UTC" if utc_s is not None else "relative") if timed else None
        placed = lat is not None or x is not None or y is not None
        pos_basis = self._basis(run_id, "position", frame or ("WGS84" if lat is not None else "NEU")) if placed else None
        height_basis = self._basis(run_id, "height", "takeoff") if height is not None else None
        self.db.execute(
            """INSERT INTO time_position (common_run_id, source_record_id, occurrence, observation_role,
                   evidence_file_id, source_location, quality_json, session_key, time_basis_id, pos_basis_id,
                   height_basis_id, sample_time_utc_s, boot_elapsed_s, log_elapsed_s, flight_elapsed_s, latitude_deg,
                   longitude_deg, height_m, height_ref, position_x_m, position_y_m, position_status)
               VALUES (?, ?, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, role, self._file[record_id], LOCATION, key, time_basis, pos_basis,
             height_basis, utc_s, columns["boot_elapsed_s"], columns["log_elapsed_s"], columns["flight_elapsed_s"],
             lat, lon, height, height_ref, x, y, status),
        )

    def behavior(self, run_id, record_id, *, occurrence=0, on_ground=None, flight_state=None, motor_state=None,
                 utc_s=None, key=None):
        self.db.execute(
            """INSERT INTO behavior (common_run_id, source_record_id, occurrence, evidence_file_id, source_location,
                   quality_json, session_key, time_basis_id, sample_time_utc_s, on_ground, flight_state, motor_state)
               VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, self._file[record_id], LOCATION, key,
             self._basis(run_id) if utc_s is not None else None, utc_s, on_ground, flight_state, motor_state),
        )

    def control(self, run_id, record_id, utc_s=None, *, occurrence=0, key=None, command=None):
        self.db.execute(
            """INSERT INTO control (common_run_id, source_record_id, occurrence, evidence_file_id, source_location,
                   quality_json, session_key, time_basis_id, event_time_utc_s, request_command)
               VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)""",
            (run_id, record_id, occurrence, self._file[record_id], LOCATION, key,
             self._basis(run_id) if utc_s is not None else None, utc_s, command),
        )

    def media(self, run_id, record_id, start, end, occurrence=0):
        timed = start is not None or end is not None
        self.db.execute(
            """INSERT INTO media (common_run_id, source_record_id, occurrence, evidence_file_id, source_location,
                   quality_json, time_basis_id, media_start_utc_s, media_end_utc_s) VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?)""",
            (run_id, record_id, occurrence, self._file[record_id], LOCATION, self._basis(run_id) if timed else None,
             start, end),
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


class AnalysisRunTest(EngineCase):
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
        self.assertEqual((status, finished, version, sha_length, previous), ("done", 1, "0.2.0", 64, None))
        self.assertEqual(json.loads(scope), {"inputs": [INPUT_A.hex(), INPUT_B.hex()],
                                             "common_runs": ["run-aircraft", "run-android"]})
        self.assertEqual(set(json.loads(rules)), {"acquisition", "record_time", "position", "session", "identity",
                                                  "track"})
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
        self.assertEqual((summary.sessions, summary.identities, summary.track_points), ({}, {}, 0))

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
        self.assertEqual(json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])["record_time"], "0.3.0")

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
            ("B", "ATOM 2", None, None, None, "boot_elapsed_s=5.0", "boot_elapsed_s=9.0", "unconfirmed", "aircraft_only"),
        ])
        self.assertEqual([[b["kind"] for b in json.loads(row[10])] for row in sessions],
                         [["key_start", "key_start", "key_end", "key_end"], ["key_start", "key_end"],
                          ["key_start", "key_end"]])
        self.assertEqual(json.loads(sessions[2][10]), [{"kind": "key_start", "utc_s": None, "record_id": ids["b1"]},
                                                       {"kind": "key_end", "utc_s": None, "record_id": ids["b2"]}])
        video, keyed, boot = (row[0] for row in sessions)
        self.assertEqual(self.members(), {"v1": video, "v2": video, "v3": video, "k1": keyed, "k2": keyed, "k3": keyed,
                                          "b1": boot, "b2": boot, "x1": None, "x2": None})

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

        sessions = self.rows("SELECT session_id, start_utc_s, end_utc_s, duration_s, start_raw, end_raw, time_status "
                             "FROM flight_session ORDER BY start_raw")
        self.assertEqual([row[1:] for row in sessions],
                         [(None, None, None, "boot_elapsed_s=2.0", "boot_elapsed_s=4.0", "unconfirmed"),
                          (None, None, None, "boot_elapsed_s=6.0", "boot_elapsed_s=7.0", "unconfirmed")])
        first, second = sessions[0][0], sessions[1][0]
        self.assertEqual(self.members(), {"b0": None, "b1": first, "b2": first, "b3": first, "b4": None, "b5": second,
                                          "b6": second})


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
        self.assertEqual(bounds, {"lat": [37.0, 37.009], "lon": [127.0, 127.0], "alt_m": [0.0, 6.0],
                                  "height_ref": "relative", "observation_role": "Gps",
                                  "other_streams": [{"pos_kind": "vio", "observation_role": "Vio", "records": 1}]})
        self.assertAlmostEqual(mean_lat, sum(lats) / len(lats), places=12)
        self.assertAlmostEqual(m_per_deg, math.pi * 6_371_000 / 180, places=9)
        self.assertEqual(axis["lon"], 0.0)                                    # one longitude: no width
        self.assertAlmostEqual(axis["lat"], 0.009 * math.pi * 6_371_000 / 180, places=6)
        self.assertEqual(axis["alt"], 6.0)
        self.assertEqual(summary.track_points, 9)
        self.assertEqual(self.rows("SELECT count(*) FROM norm_record WHERE alt_record_id IS NOT NULL"), [(0,)])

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


class StepRuleTest(unittest.TestCase):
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
