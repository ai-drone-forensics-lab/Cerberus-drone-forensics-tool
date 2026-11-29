"""Run the public HOVER entry point with registered Evidence targets."""

import json
import math
from contextlib import closing
from pathlib import Path
import plistlib
import sqlite3
from types import SimpleNamespace
import unittest

import test_hover_mapping_pipeline as fixture_module
from plugins.hover_x1_pro.loading.pipeline import run_prepared_pipeline
from plugins.hover_x1_pro.plugin import get_pipeline


ROOT = Path(__file__).resolve().parents[3]


class HoverPipelineCompletionTests(unittest.TestCase):
    def fixture(self):
        fixture = fixture_module.HoverMappingPipelineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_registered_profile_is_loaded_without_caller_registry_and_saved_to_common(self):
        fixture = self.fixture()
        target = fixture.register("container_metadata", plistlib.dumps({
            "MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(target,))
        result = get_pipeline()(prepared, fixture.root / "pipeline", platform="ios",
            migration_path=ROOT / "database/common/migrations/0001_init.sql")
        self.assertEqual(result["mapped"]["outcomes"][0].result.status, "SUCCEEDED")
        self.assertEqual(result["normalized"]["manifest"]["normalization_status_counts"], {"completed": 1})
        with closing(sqlite3.connect(result["common_db"])) as db:
            self.assertEqual(db.execute("SELECT app_id FROM app_info").fetchall(), [("com.zerozerorobotics.hover",)])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_default_mobile_profile_supplies_declared_trajectory_units(self):
        fixture = self.fixture()
        target = fixture.register("app_log", (
            "12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {boot_timestamp:1200 "
            "realtime_info {timestamp:1792387095000 position_e {type:POSITION_TYPE_GPS x:37.5 y:127.1} "
            "roll:0.5 horizontal_vel:2.5 vertical_vel:1.25}}\n").encode())
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(target,))
        result = run_prepared_pipeline(prepared, fixture.root / "pipeline", platform="ios",
            migration_path=ROOT / "database/common/migrations/0001_init.sql")
        with closing(sqlite3.connect(result["common_db"])) as db:
            self.assertEqual(db.execute("SELECT sample_time_utc_s FROM time_position WHERE sample_time_utc_s IS NOT NULL").fetchone(), (1792387095.0,))
            self.assertEqual(db.execute("SELECT boot_elapsed_s FROM time_position WHERE boot_elapsed_s IS NOT NULL").fetchone(), (1.2,))
            roll, horizontal, vertical = db.execute("SELECT roll_deg,horizontal_speed_m_s,vertical_speed_m_s FROM behavior WHERE roll_deg IS NOT NULL").fetchone()
            self.assertAlmostEqual(roll, math.degrees(0.5))
            self.assertEqual((horizontal, vertical), (2.5, -1.25))

    def test_unknown_optional_clock_keeps_raw_value_and_does_not_block_other_targets(self):
        fixture = self.fixture()
        uncertain = fixture.register("app_log", b"12:00:00.123 INFO ble <H130PBVideoRecording 0x1>: {system_boot_time_ms:1234}\n")
        known = fixture.register("container_metadata", plistlib.dumps({
            "MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(uncertain, known))
        result = run_prepared_pipeline(prepared, fixture.root / "pipeline", platform="ios",
            migration_path=ROOT / "database/common/migrations/0001_init.sql")
        self.assertTrue(all(outcome.result.status == "SUCCEEDED" for outcome in result["mapped"]["outcomes"]))
        rows = [json.loads(line) for line in result["mapped"]["mapped_path"].read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(field.get("value") == 1234 for row in rows
            for section in ("fields", "captures", "auxiliary") for field in row["parsed_snapshot"][section]))
        with closing(sqlite3.connect(result["common_db"])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM app_info").fetchone()[0], 1)
        self.assertEqual(result["normalized"]["manifest"]["normalization_status_counts"].get("failed", 0), 0)
