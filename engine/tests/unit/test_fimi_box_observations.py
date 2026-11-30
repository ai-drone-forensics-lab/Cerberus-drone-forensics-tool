"""Keep BOX source streams and admitted clock ranges separate."""

import json
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from plugins.fimi_x8_se.scenario_box import ATTITUDE, IMU, NAV, PROFILE, common_box_clocks
from plugins.fimi_x8_se.scenario_observations import collect_observations
from test_fimi_scenario_observations import row


def box(sequence, tick, layout=NAV, **values):
    result = row(sequence, tick, "unused", {"ts": tick, **values}, platform="aircraft", utc=None)
    result["profile_id"] = PROFILE
    result["record_ref"]["structure"]["record_structure"] = layout
    result["normalization"] = {"records": []}
    return result


def proof(**changes):
    return {"clock_key": "accepted-flight", "utc_minus_boot_s": 100,
            "applied_boot_span_s": [1, 2], "basis_id": "basis", **changes}


class FimiBoxObservationTests(unittest.TestCase):
    def test_hash_and_range_are_required_for_common_clock(self):
        clocks = {("input", "one", "a"*64): [proof()]}
        rows = [box(0, 1000, lat=37, lon=126), box(1, 2000, lat=37, lon=126),
                box(2, 3000, lat=37, lon=126)]
        recording, = collect_observations(rows, box_clocks=clocks)["aircraft_recordings"]
        self.assertEqual([s["utc_s"] for s in recording["trajectory_samples"]], [101, 102, None])
        rows[0]["record_ref"]["source"]["source_sha256"] = "b"*64
        recording, = collect_observations(rows[:1], box_clocks=clocks)["aircraft_recordings"]
        self.assertIsNone(recording["trajectory_samples"][0]["utc_s"])

    def test_conflicting_common_clocks_do_not_release_utc(self):
        clocks = {("input", "one", "a"*64): [proof(), proof(utc_minus_boot_s=101)]}
        recording, = collect_observations([box(0, 1000, lat=37, lon=126)], box_clocks=clocks)["aircraft_recordings"]
        self.assertIsNone(recording["trajectory_samples"][0]["utc_s"])

    def test_control_frame_positions_never_enter_navigation(self):
        rows = [box(0, 0, lat=0, lon=1, home_dist=20.51),
                box(1, 500, ATTITUDE, lat=70, lon=150, rel_alt=6.91, roll=30, pitch=80),
                box(2, 1000, lat=0, lon=1.001, home_dist=21)]
        recording, = collect_observations(rows)["aircraft_recordings"]
        self.assertEqual(recording["position_samples"], 2)
        self.assertAlmostEqual(recording["path_m"], 111.1949266, places=4)
        self.assertEqual(recording["metrics"]["rel_alt"]["max"], 6.91)
        self.assertEqual(recording["attitude_height_reference"], "takeoff_relative")
        self.assertIsNone(recording["reported_height_m"])

    def test_tracking_codes_stay_raw_with_same_record_enable_context(self):
        rows = [box(0, 0, lat=37, lon=126, ai_vision_on=1, trk_status=1),
                box(1, 200, ai_vision_on=1, trk_status=20),
                box(2, 400, lat=37, lon=126, ai_vision_on=0, trk_status=20)]
        recording, = collect_observations(rows)["aircraft_recordings"]
        intervals = recording["raw_tracking_intervals"]["trk_status"]
        self.assertEqual([i["raw_code"] for i in intervals], [1, 20])
        self.assertTrue(all(i["label"] is None for i in intervals))
        self.assertEqual(recording["tracking_interpretation"]["status"], "unconfirmed")
        self.assertEqual(recording["position_samples"], 2)
        self.assertEqual(len(recording["tracking_samples"]), 3)
        self.assertEqual(recording["tracking_samples"][1]["ai_vision_on"], 1)
        self.assertEqual(recording["trajectory_samples"][-1]["values"]["ai_vision_on"], 0)

    def test_dual_imu_threshold_is_strict_and_missing_axes_are_not_zero(self):
        rows = [box(0, 0, IMU, acc1_x=3, acc1_y=4, acc1_z=0, acc2_x=6, acc2_y=0, acc2_z=0),
                box(1, 10, IMU, acc1_x=6, acc1_y=0, acc1_z=0, acc2_x=6, acc2_y=0, acc2_z=0),
                box(2, 20, IMU, acc1_x=6, acc1_y=0, acc2_x=6, acc2_y=0, acc2_z=0)]
        recording, = collect_observations(rows)["aircraft_recordings"]
        self.assertEqual(recording["imu"]["complete_dual_samples"], 2)
        self.assertEqual(recording["imu"]["dual_norm_over_5g_samples"], 1)
        self.assertEqual(recording["imu"]["impact_classification"], "not_performed")

    def test_clock_reader_ignores_replaced_common_runs(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/"common.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""CREATE TABLE common_run(common_run_id TEXT,run_status TEXT);
                    CREATE TABLE value_basis(common_run_id TEXT,basis_id TEXT,reference_key TEXT,time_basis TEXT,definition_json TEXT);
                    INSERT INTO common_run VALUES ('active','SUCCEEDED'),('old','REPLACED');""")
                definition = {"flight_correspondence": {"aircraft": {"identity": ["input", "one"], "sha256": "a"*64}},
                              "utc_minus_boot_s": 100, "clock_role": "app_receipt_alignment",
                              "clock_extent": {"applied_boot_span_s": [1, 2], "method": "within_observed_heartbeat_span"}}
                db.executemany("INSERT INTO value_basis VALUES (?,?,?,?,?)", [
                    (run, run, "clock", "UTC", json.dumps(definition)) for run in ("active", "old")])
            clocks = common_box_clocks(path)
            self.assertEqual(len(clocks[("input", "one", "a"*64)]), 1)
            self.assertEqual(clocks[("input", "one", "a"*64)][0]["basis_id"], "active")
