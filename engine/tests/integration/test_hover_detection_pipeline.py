"""Select HOVER targets from registered sources before the common parser runs."""

from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.catalog import catalog_rules
from cerberus_engine.detection.profiles import select_profile
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.detection import parser_profiles
from plugins.hover_x1_pro.plugin import get_plugins

from test_hover_aircraft import captain_ulog, ffc_ulog


class HoverDetectionPipelineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.registry = PluginRegistry()
        for spec in get_plugins():
            self.registry.register(spec)

    def write(self, relative, data):
        path = self.folder / "input" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def run_input(self, platform):
        records = []
        with CaseSession(self.folder / "case", aircraft_model="Hover X1 Pro") as case:
            opened = open_inputs(case, **{platform: EvidenceInput(self.folder / "input")}).evidence[0]
            result, = detect_and_parse_inputs(case, [opened.input_source_id], self.registry, records.append)
            return result, records, opened.database_path

    def test_ulog_files_select_one_profile_and_emit_each_supported_topic(self):
        self.write("persist/hover.sn", b"board=TEST\nhover=SN-TEST\n")
        self.write("remote_fly/156/ffc_log/ffc_data_log.ulg", ffc_ulog())
        self.write("remote_fly/156/captain_log/captain.1.ulg", captain_ulog())
        result, records, database = self.run_input("aircraft")
        self.assertFalse(any(candidate.reason == "PROFILE_AMBIGUOUS" for candidate in result.detection.candidates))
        parsed = {outcome.target.profile_id: outcome for outcome in result.targets if outcome.result is not None}
        self.assertEqual(parsed["hover.x1_pro.aircraft.ffc_log"].result.status, "SUCCEEDED")
        self.assertEqual(parsed["hover.x1_pro.aircraft.captain_ulog"].result.status, "SUCCEEDED")
        self.assertEqual({record.locator["dataset"] for record in records if record.record_kind == "ulog_sample"},
                         {"sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain", "RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"})
        with closing(sqlite3.connect(database)) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_unverified_ulog_topic_keeps_raw_values_and_does_not_drop_other_topics(self):
        path = self.folder / "mixed.ulg"
        data = ffc_ulog(wrong_lat_type=True)
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        member = TargetFile(uuid4(), uuid4(), path.name, "primary", True, path, digest, digest, source_platform="aircraft")
        target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.aircraft.ffc_log", "1", "READY", (member,))
        result = ParserRunner(self.registry).run(target)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 5)
        raw, = [record for record in result.records if record.record_kind == "ulog_schema_unverified"]
        self.assertEqual(next(field.data_type for field in raw.fields if field.field_path == "lat"), "float32")
        self.assertEqual(sum(record.record_kind == "ulog_sample" for record in result.records), 4)
        self.assertTrue(any(item.code == "UNSUPPORTED_FORMAT" and item.severity == "warning" for item in result.diagnostics))

    def test_ios_detection_keeps_committed_wal_only_analytics_row(self):
        self.write(".com.apple.mobile_container_manager.metadata.plist", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        path = self.write("Library/Caches/ZZAnalytics/Analytics.sqlite", b"")
        with closing(sqlite3.connect(path)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE ZZDataCache(id INTEGER,timeStamp TEXT,content TEXT,type INTEGER)")
            source.commit()
            source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            source.execute("INSERT INTO ZZDataCache VALUES(1,'2026-10-19','{}',0)")
            source.commit()
            result, records, _ = self.run_input("ios")
            rows = [record for record in records if record.record_kind == "analytics_row"]
            self.assertEqual(len(rows), 1, [outcome.to_dict() for outcome in result.targets])
            self.assertEqual(next(field.value for field in rows[0].fields if field.field_path == "ZZDataCache.id"), 1)
            outcome = next(outcome for outcome in result.targets if outcome.target and outcome.target.profile_id == "hover.x1_pro.ios.analytics")
            self.assertEqual(outcome.result.status, "SUCCEEDED")
            self.assertIn("wal", {member.role for member in outcome.target.members})

    def test_app_messages_are_selected_by_structure_after_renaming(self):
        for platform, text in (
            ("android", b"2026-10-19 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.FlightRealtimeLog@a1 boot_timestamp:100 realtime_info{timestamp:1792387095000}\n"),
            ("ios", b"12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {boot_timestamp:100 realtime_info{timestamp:1792387095000}}\n"),
        ):
            with self.subTest(platform=platform):
                rules = {rule.key: rule for rule in catalog_rules()}
                key = "HOV07" if platform == "android" else "HOV09"
                probe = rules[key].probe(io.BytesIO(text), Path("unrelated.bin"))
                self.assertEqual(probe.status, "identified")
                self.assertNotEqual(rules[key].probe(io.BytesIO(b"not a Hover log"), Path("2026-10-19.log")).status, "identified")

    def test_registered_uppercase_wal_role_is_read_without_changing_source(self):
        path = self.folder / "analytics.sqlite"
        with closing(sqlite3.connect(path)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE ZZDataCache(id INTEGER,timeStamp TEXT,content TEXT,type INTEGER)")
            source.commit()
            source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            source.execute("INSERT INTO ZZDataCache VALUES(1,'2026-10-19','{}',0)")
            source.commit()
            files = []
            before = {}
            input_id = uuid4()
            for role, member in (("primary", path), ("WAL", Path(str(path) + "-wal"))):
                digest = hashlib.sha256(member.read_bytes()).hexdigest()
                before[member] = digest
                files.append(TargetFile(uuid4(), input_id, member.name, role, role == "primary", member, digest, digest, source_platform="ios"))
            target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.ios.analytics", "1", "READY", tuple(files), manufacturer="Hover", device_model="Hover X1 Pro")
            result = ParserRunner(self.registry).run(target)
            self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
            self.assertEqual(result.produced_record_count, 1)
            self.assertTrue(all(hashlib.sha256(member.read_bytes()).hexdigest() == digest for member, digest in before.items()))

    def test_renamed_ulog_uses_structural_selection_and_rejects_other_schema(self):
        available = available_profiles(self.registry)
        profiles = parser_profiles(self.registry, available)
        rules = {rule.key: rule for rule in catalog_rules()}
        for key, payload, expected in (("HOV01", ffc_ulog(), "ffc_log"), ("HOV02", captain_ulog(), "captain_ulog")):
            checked = rules[key].probe(io.BytesIO(payload), Path("unrelated.bin"))
            self.assertEqual(checked.status, "identified")
            chosen, issue, _ = select_profile(key, checked.version, "Hover X1 Pro", profiles, available,
                data_format=checked.format, format_variant=checked.details.get("format_variant"))
            self.assertIsNone(issue)
            self.assertEqual(chosen.key, "hover.x1_pro.aircraft." + expected)
        self.assertEqual(rules["HOV01"].probe(io.BytesIO(ffc_ulog(wrong_lat_type=True)), Path("ffc_data_log.ulg")).status,
                         "identified")
        self.assertNotEqual(rules["HOV02"].probe(io.BytesIO(ffc_ulog()), Path("captain.1.ulg")).status, "identified")

    def test_each_active_profile_binding_selects_exactly_one_loaded_parser(self):
        available = available_profiles(self.registry)
        profiles = parser_profiles(self.registry, available)
        unbound = {spec.profile_key for spec in self.registry.available() if not spec.detection_bindings}
        legacy = {"hover.x1_pro.aircraft." + name for name in (
            "package_info", "ffc_sensor_gps", "ffc_drone_fusion", "ffc_fusion_gps", "ffc_sensor_motor",
            "ffc_control_captain", "captain_rc_recv_info", "captain_tracker_frame", "captain_tracker_fusion_info")}
        self.assertEqual(unbound, legacy)
        for profile in profiles:
            with self.subTest(profile=profile.key, version=profile.format_version):
                chosen, issue, _ = select_profile(profile.artifact_key, profile.format_version, "Hover X1 Pro", profiles, available,
                    data_format=profile.data_format, format_variant=profile.format_variant)
                self.assertIsNone(issue)
                self.assertEqual(chosen.key, profile.key)
