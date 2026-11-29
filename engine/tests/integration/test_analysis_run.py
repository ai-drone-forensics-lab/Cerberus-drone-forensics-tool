"""Analysis run on a COMMON DB built from the repository migrations.

Run row and base records, step 0 (acquisition), step 1 (record time) and step 2 (position check).
"""

import json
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
        self.assertEqual(set(json.loads(rules)), {"acquisition", "record_time", "position"})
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
        c.sample(run, new("g1"), 100.0)
        c.sample(run, new("g2"), 110.0)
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

        self.assertEqual(self.rows("SELECT source_record_id, utc_s, end_utc_s, time_status FROM norm_record "
                                   "WHERE source_record_id NOT LIKE 'g_' ORDER BY record_id"), [
            ("state", 104.0, None, "confirmed"),
            ("command", 105.5, None, "confirmed"),
            ("same", 106.0, None, "confirmed"),
            ("two", None, None, "unconfirmed"),
            ("late", 200.0, None, "confirmed"),
            ("untimed", None, None, "unconfirmed"),
        ])
        self.assertEqual((summary.time_confirmed, summary.time_ambiguous), (6, 1))
        self.assertEqual(json.loads(self.rows("SELECT rule_versions FROM analysis_run")[0][0])["record_time"], "0.3.0")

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


if __name__ == "__main__":
    unittest.main()
