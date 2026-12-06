"""Separate flights while retaining source sessions and replayable evidence."""

from contextlib import closing
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from uuid import uuid4

import test_hover_mapping_aircraft as aircraft_fixture
import test_hover_mapping_mobile as mobile_fixture
import test_hover_mapping_pipeline as pipeline_fixture
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.routing import CommonRecordRouter
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.loading.pipeline import run_prepared_pipeline
from plugins.hover_x1_pro.sessions import HoverSessionResolver


ROOT = Path(__file__).resolve().parents[3]


def packet(platform, state, timestamp, boot, *, sample=True):
    body = f"timestamp:{timestamp} boot_timestamp:{boot} captain_info{{{state}{{}}}} flight_mode{{type:FOLLOW}}"
    if sample:
        body += (f" realtime_info{{timestamp:{timestamp} gps_status:FC_GPS_GOOD "
                 "position_e{type:POSITION_TYPE_GPS x:37.5 y:127.5 z:120} roll:0.1}")
    return (mobile_fixture.android("FlightRealtimeLog", body) if platform == "android"
            else mobile_fixture.ios("FlightRealtimeLog", body))


def source_ref(row, record):
    return {"source_input_ref": str(record.input_source_id), "source_file_ref": str(record.file_ref),
        "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
        "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
        "snapshot_id": None, "observation_id": None, "path": None}


class HoverSessionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = mobile_fixture.HoverMobileMappingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def mapped(self, platform, content):
        records = self.fixture.parse(platform, "app_log", content)
        return records, self.map_records(records)

    def map_records(self, records):
        mapper = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test")
        return [(row, source_ref(row, record)) for record in records
                for row in (mapper.map(record, self.fixture.sources[record.file_ref]),)]

    @staticmethod
    def resolver(pairs, *, failed=False):
        resolver = HoverSessionResolver()
        for row, source in pairs:
            resolver.register_evidence(row, source, target_status="failed" if failed else "parsed")
        resolver.seal_evidence()
        return resolver

    def test_two_flights_in_one_file_and_parent_sample_link_for_both_mobile_platforms(self):
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                states = ("idle", "taking_off", "flying_manual", "landing", "idle",
                          "pre_takeoff", "taking_off", "flying_manual", "idle")
                _, pairs = self.mapped(platform, "".join(packet(platform, state, 1792387095000 + i * 1000,
                    1000 + i * 1000) for i, state in enumerate(states)))
                resolver = self.resolver(pairs)
                assignments = {row["record_ref"]["record_id"]: resolver.resolve(row) for row, _ in pairs}
                flights = {item["session_key"] for item in assignments.values() if item["scope_kind"] == "flight"}
                self.assertEqual(len(flights), 2)
                for row, _ in pairs:
                    item = assignments[row["record_ref"]["record_id"]]
                    if item["scope_kind"] == "flight":
                        self.assertTrue(item["start_boundary_observed"])
                        self.assertTrue(item["end_boundary_observed"])
                    parent = row["record_ref"]["parent_record_id"]
                    if parent:
                        self.assertEqual(item["session_key"], assignments[parent]["session_key"])

    def test_repeated_mapping_run_preserves_keys_and_raw_records(self):
        records, pairs = self.mapped("ios", packet("ios", "taking_off", 1792387095000, 1000))
        before = [record.to_dict() for record in records]
        first, second = self.resolver(pairs), self.resolver(self.map_records(records))
        self.assertEqual([first.resolve(row)["session_key"] for row, _ in pairs],
                         [second.resolve(row)["session_key"] for row, _ in pairs])
        self.assertEqual([record.to_dict() for record in records], before)

    def test_boot_reset_splits_active_flight_without_a_time_gap_heuristic(self):
        records, pairs = self.mapped("ios", packet("ios", "flying_manual", 1792387095000, 100000)
            + packet("ios", "flying_manual", 1792387096000, 1000))
        resolver = self.resolver(pairs)
        packets = [row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_packet"]
        first, second = [resolver.resolve(row) for row in packets]
        self.assertNotEqual(first["session_key"], second["session_key"])
        self.assertIsNotNone(second["clock_reset_ref"])
        rerun = self.resolver(self.map_records(records))
        self.assertEqual(second["session_key"], rerun.resolve(packets[1])["session_key"])

    def test_duplicate_older_packet_keeps_its_original_flight_without_closing_current_flight(self):
        first = packet("android", "flying_manual", 1792387095000, 1000)
        _, pairs = self.mapped("android", first + packet("android", "idle", 1792387096000, 2000)
            + packet("android", "flying_manual", 1792387097000, 3000) + first
            + packet("android", "flying_manual", 1792387098000, 4000))
        resolver = self.resolver(pairs)
        keys = [resolver.resolve(row)["session_key"] for row, _ in pairs
                if row["record_ref"]["record_kind"] == "realtime_packet"]
        self.assertEqual(keys[0], keys[3])
        self.assertEqual(keys[2], keys[4])
        self.assertNotEqual(keys[0], keys[2])

    def test_idle_input_has_source_session_and_is_never_claimed_as_a_flight(self):
        _, pairs = self.mapped("ios", packet("ios", "idle", 1792387095000, 1000))
        resolver = self.resolver(pairs)
        for row, _ in pairs:
            item = resolver.resolve(row)
            self.assertEqual(item["scope_kind"], "source_session")
            self.assertFalse(item["start_boundary_observed"])
            self.assertEqual(item["reason_code"], "FLIGHT_BOUNDARY_NOT_OBSERVED")

    def test_archive_members_share_source_session_and_other_archives_or_inputs_do_not(self):
        input_id = uuid4()
        pairs = []
        for number, path in enumerate(("sda/remote_fly/160.zip.contents/ffc_log/ffc.ulg",
                "sda/remote_fly/160.zip!/captain_log/trajectory_wp.csv", "sda/remote_fly/156.zip/gps_log.ubx",
                "sda/remote_fly/160.zip/ffc.ulg")):
            record = replace(aircraft_fixture.record("waypoint", (aircraft_fixture.raw("x", 1),), profile="waypoint"),
                             input_source_id=uuid4() if number == 3 else input_id)
            mapper = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test")
            row = mapper.map(record, MappingSource(path, "a" * 64))
            pairs.append((row, source_ref(row, record)))
        resolver = self.resolver(pairs)
        keys = [resolver.resolve(row)["session_key"] for row, _ in pairs]
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0], keys[2])
        self.assertNotEqual(keys[0], keys[3])

    def test_failed_target_cannot_supply_session_evidence(self):
        _, pairs = self.mapped("ios", packet("ios", "taking_off", 1792387095000, 1000))
        resolver = self.resolver(pairs, failed=True)
        self.assertTrue(all(resolver.resolve(row) is None for row, _ in pairs))

    def test_historical_sample_uses_its_observed_flight_not_the_current_packet_flight(self):
        current = packet("android", "flying_manual", 1792387097000, 3000).replace(
            "realtime_info{timestamp:1792387097000", "realtime_info{timestamp:1792387095000")
        _, pairs = self.mapped("android", packet("android", "flying_manual", 1792387095000, 1000)
            + packet("android", "idle", 1792387096000, 2000) + current)
        resolver = self.resolver(pairs)
        packets = [row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_packet"]
        samples = [row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_sample"]
        self.assertNotEqual(resolver.resolve(packets[0])["session_key"], resolver.resolve(packets[2])["session_key"])
        self.assertEqual(resolver.resolve(samples[-1])["session_key"], resolver.resolve(packets[0])["session_key"])

    def test_sample_before_observed_timeline_cannot_extend_current_source_session(self):
        for platform in ("android", "ios"):
            now = 1792558835000
            content = packet(platform, "idle", now, 13000).replace(
                f"realtime_info{{timestamp:{now}", f"realtime_info{{timestamp:{now-86400000}")
            _, pairs = self.mapped(platform, content)
            resolver = self.resolver(pairs)
            parent = next(row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_packet")
            sample = next(row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_sample")
            found = resolver.resolve(sample)
            self.assertNotEqual(found["session_key"], resolver.resolve(parent)["session_key"])
            self.assertEqual(found["scope_kind"], "historical_sample_batch")
            self.assertEqual(found["reason_code"], "SAMPLE_CLOCK_STATE_UNCONFIRMED")

    def test_response_snapshot_cannot_open_a_flight_between_idle_packets(self):
        for platform in ("android", "ios"):
            response = (mobile_fixture.android("RpcResponse",
                "get_flight_status_response{flying_traj{}}") if platform == "android" else
                mobile_fixture.ios("RpcResponse",
                "heartbeat_info_response{captain_info{flying_traj{}}}"))
            _, pairs = self.mapped(platform,
                packet(platform, "idle", 1792558835000, 13000) + response
                + packet(platform, "idle", 1792558836000, 14000))
            resolver = self.resolver(pairs)
            replies = [row for row, _ in pairs if "RpcResponse" in
                       row["record_ref"].get("structure", {}).get("message_kind", "")]
            self.assertTrue(replies)
            for row in replies:
                self.assertTrue(any(o["common_field"] == "flight_state" for o in row["observations"]))
                self.assertEqual(resolver.resolve(row)["scope_kind"], "source_session")

    def test_mixed_day_samples_in_one_unconfirmed_batch_have_separate_keys(self):
        for platform in ("android", "ios"):
            now = 1792558835000
            content = packet(platform, "idle", now, 13000).replace(
                f"realtime_info{{timestamp:{now}", f"realtime_info{{timestamp:{now-86400000}")
            content = content.replace(" realtime_info{",
                f" realtime_info{{timestamp:{now-500} roll:0.2}} realtime_info{{", 1)
            _, pairs = self.mapped(platform, content)
            resolver = self.resolver(pairs)
            samples = [row for row, _ in pairs if row["record_ref"]["record_kind"] == "realtime_sample"]
            self.assertEqual(len(samples), 2)
            assignments = [resolver.resolve(row) for row in samples]
            self.assertEqual(len({a["session_key"] for a in assignments}), 2)
            self.assertEqual(len({a["sample_epoch_day"] for a in assignments}), 2)

    def test_source_session_identity_ignores_uuid_text_format(self):
        _, pairs = self.mapped("ios", packet("ios", "idle", 1792387095000, 1000))
        alternate = deepcopy(pairs)
        for row, source in alternate:
            source["source_input_ref"] = source["source_input_ref"].replace("-", "").upper()
            source["source_file_ref"] = source["source_file_ref"].replace("-", "").upper()
        first, second = self.resolver(pairs), self.resolver(alternate)
        self.assertEqual(first.resolve(pairs[0][0])["session_key"], second.resolve(alternate[0][0])["session_key"])

    def test_router_attaches_keys_to_direct_and_normalized_rows_and_rejects_forged_key(self):
        _, pairs = self.mapped("ios", packet("ios", "flying_manual", 1792387095000, 1000))
        before = deepcopy(pairs)
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="session-test")
        for row, source in pairs:
            router.register_evidence(row, source)
        router.seal_evidence()
        found = set()
        for row, source in pairs:
            result = router.route(row, source_ref=source)
            for item in result.common_records:
                if "session_key" in item["links"]:
                    found.add(item["links"]["session_key"])
                    self.assertTrue(item["links"]["session_key"].startswith("hover:flight:"))
                    self.assertTrue(all(quality["context"]["session"]["session_key"] == item["links"]["session_key"]
                                        for quality in item["quality"].values()))
            if result.row["normalization"]["records"]:
                altered = deepcopy(result.row)
                altered["normalization"]["records"][0]["links"]["session_key"] = "forged"
                with self.assertRaises(ValueError):
                    router.validate(altered, source_ref=source)
        self.assertEqual(len(found), 1)
        self.assertEqual(pairs, before)

    def test_full_pipeline_persists_two_flights_and_reuses_keys_after_a_new_parse_attempt(self):
        fixture = pipeline_fixture.HoverMappingPipelineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        states = ("idle", "taking_off", "flying_manual", "idle", "taking_off", "flying_manual", "idle")
        payload = "".join(packet("ios", state, 1792387095000 + i * 1000, 1000 + i * 1000)
                          for i, state in enumerate(states)).encode()
        target = fixture.register("app_log", payload)
        original_hash = hashlib.sha256(target.files[0].work_path.read_bytes()).hexdigest()
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(target,))
        keys = []
        for attempt in range(2):
            result = run_prepared_pipeline(prepared, fixture.root / f"session-{attempt}", platform="ios",
                migration_path=ROOT / "database/common/migrations/0001_init.sql")
            self.assertEqual(result["mapped"]["outcomes"][0].result.status, "SUCCEEDED")
            with closing(sqlite3.connect(result["common_db"])) as db:
                flights = {row[0] for row in db.execute(
                    "SELECT DISTINCT session_key FROM behavior WHERE flight_state='flying_manual'")}
                self.assertEqual(len(flights), 2)
                keys.append(flights)
                self.assertTrue(all(key.startswith("hover:flight:") for key in flights))
                self.assertEqual(db.execute("SELECT count(*) FROM time_position WHERE session_key IS NULL").fetchone()[0], 0)
                position_keys = {row[0] for row in db.execute("SELECT DISTINCT session_key FROM time_position")}
                self.assertTrue(flights <= position_keys)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(hashlib.sha256(target.files[0].work_path.read_bytes()).hexdigest(), original_hash)
