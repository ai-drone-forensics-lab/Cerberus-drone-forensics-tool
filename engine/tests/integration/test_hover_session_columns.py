"""Preserve readable source identities across every session-bearing result table."""

from contextlib import closing
import sqlite3
from types import SimpleNamespace
import unittest
from uuid import uuid4

import test_hover_mapping_aircraft as aircraft
import test_hover_mapping_mobile as mobile
import test_hover_mapping_pipeline as pipeline
import test_hover_sessions as sessions
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.loading.pipeline import run_prepared_pipeline
from plugins.hover_x1_pro.normalization import rules_for


class HoverSessionColumnTests(unittest.TestCase):
    def test_transition_states_do_not_claim_ground_contact(self):
        fixture = sessions.HoverSessionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for platform in ("android", "ios"):
            _, pairs = fixture.mapped(platform, sessions.packet(platform, "landing", 1792387095000, 1000))
            observed = [observation for row, _ in pairs for observation in row["observations"]
                        if observation["common_field"] == "flight_state"]
            self.assertTrue(observed)
            for row, _ in pairs:
                for observation in row["observations"]:
                    if observation["common_field"] == "flight_state":
                        self.assertFalse(any(rule.column == "on_ground" for rule in rules_for(row, observation)))

    def test_archive_key_names_the_original_recording_session(self):
        record = aircraft.record("waypoint", (aircraft.raw("x", 1.0),), profile="waypoint")
        row = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test").map(
            record, MappingSource("sda/remote_fly/160.zip.contents/captain_log/trajectory_wp.csv", "a" * 64))
        resolver = sessions.HoverSessionTests.resolver([(row, sessions.source_ref(row, record))])
        assignment = resolver.resolve(row)
        self.assertIn(":remote_fly/160:", assignment["session_key"])
        self.assertEqual(assignment["scope_kind"], "source_session")

    def test_all_four_common_tables_receive_the_same_observed_flight_key(self):
        fixture = pipeline.HoverMappingPipelineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        payload = (sessions.packet("ios", "idle", 1792387094000, 1000)
            + sessions.packet("ios", "flying_manual", 1792387095000, 2000)
            + mobile.ios("RpcRequest", "id:7 takeoff_request{}")
            + mobile.ios("VideoRecording", 'file_name:"media-1" video_file_name:"clip.mp4" '
                         'start_timestamp:1792387095955 state:RECORDING')
            + sessions.packet("ios", "flying_manual", 1792387096000, 3000)
            + sessions.packet("ios", "idle", 1792387097000, 4000)).encode()
        target = fixture.register("app_log", payload)
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(target,))
        result = run_prepared_pipeline(prepared, fixture.root / "session-columns", platform="ios",
            migration_path=pipeline.ROOT / "database/common/migrations/0001_init.sql")
        self.assertEqual(result["mapped"]["outcomes"][0].result.status, "SUCCEEDED")
        expected = None
        with closing(sqlite3.connect(result["common_db"])) as db:
            for table in ("time_position", "behavior", "control", "media"):
                with self.subTest(table=table):
                    self.assertGreater(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                    self.assertEqual(db.execute(
                        f"SELECT count(*) FROM {table} WHERE session_key IS NULL OR session_key=''"
                    ).fetchone()[0], 0)
                    keys = {row[0] for row in db.execute(
                        f"SELECT DISTINCT session_key FROM {table} WHERE session_key LIKE 'hover:flight:%'")}
                    self.assertEqual(len(keys), 1)
                    if expected is None:
                        expected = keys
                    self.assertEqual(keys, expected)
                    self.assertTrue(all(".log:" in key for key in keys))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            states = db.execute("SELECT flight_state, on_ground FROM behavior WHERE flight_state IS NOT NULL").fetchall()
            self.assertTrue(states)
            self.assertIn(("idle", 1), states)
            self.assertIn(("flying_manual", 0), states)
            self.assertFalse(db.execute(
                "SELECT 1 FROM behavior WHERE flight_state IS NULL AND on_ground IS NOT NULL").fetchall())
