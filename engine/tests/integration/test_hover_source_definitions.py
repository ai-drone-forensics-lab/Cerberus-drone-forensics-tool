"""Check scoped producer definitions using actual HOVER parser and mapper calls."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper, canonical
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION
from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
from plugins.hover_x1_pro.plugin import get_plugins
from plugins.hover_x1_pro.normalization.source_definitions import (SourceDefinitionRequest, bind_hover_mapper,
    build_normalization_config, prepare_hover_definitions, verify_source_bytes, _reviewed_producer)

import test_hover_aircraft as aircraft_fixtures


VERSION = b"deb version: 8.0.503\n[captain2]: 002b445bb reviewed build\n[ffc]: 192605056 reviewed build\n"
BINARY = bytes(range(256)) * 2


class HoverSourceDefinitionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.input_id, self.case_id = uuid4(), uuid4()
        self.registry = PluginRegistry()
        for specification in get_plugins():
            self.registry.register(specification)
        self.review_lookup = patch("plugins.hover_x1_pro.normalization.source_definitions._reviewed_producer", side_effect=self.fixture_review)
        self.review_lookup.start()
        self.addCleanup(self.review_lookup.stop)

    @staticmethod
    def fixture_review(kind, binary_sha256, producer_commit, deb_version):
        expected = {"waypoint_navigation": ("002b445bb", {"waypoint_writer": (0, 32), "boot_clock": (32, 32), "yaw_formula": (64, 32)}),
                    "sensor_gps_nav_pvt": ("192605056", {"sensor_gps_converter": (96, 32)})}
        if kind not in expected or (binary_sha256, producer_commit, deb_version) != (
                hashlib.sha256(BINARY).hexdigest(), expected[kind][0], "8.0.503"):
            return None
        return {name: {"byte_offset": offset, "byte_length": length,
                       "sha256": hashlib.sha256(BINARY[offset:offset + length]).hexdigest()}
                for name, (offset, length) in expected[kind][1].items()}

    def parse(self, profile="waypoint", payload=b"t,x,y,z,yaw\n125,1.0,2.0,-3.0,0.5\n", *, all_records=False):
        file_id = uuid4()
        path = self.folder / file_id.hex
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        logical = "captain_log/trajectory_wp.csv" if profile == "waypoint" else "ffc_log/ffc_data_log.ulg"
        member = TargetFile(file_id, self.input_id, logical, "primary", True, path, digest, digest,
                            source_platform="aircraft")
        target = ParsingTarget(uuid4(), self.case_id, "hover.x1_pro.aircraft." + profile, "1", "READY", (member,),
                               manufacturer="Hover", device_model="Hover X1 Pro")
        parsed = ParserRunner(self.registry).run(target)
        self.assertEqual(parsed.status, "SUCCEEDED", parsed.diagnostics)
        if all_records:
            return target, member, payload, parsed.records
        native, = parsed.records
        return target, member, payload, native

    def evidence(self, target, member, content, *, group="registered-container-145", session_group=None):
        target_source = verify_source_bytes(input_source_id=self.input_id, file_id=member.file_entry_id,
            registered_sha256=member.sha256, content=content, logical_path=member.logical_path,
            source_group=group)
        # Synthetic binary ranges exercise identity binding, not firmware semantics.
        producer = verify_source_bytes(input_source_id=self.input_id, file_id=uuid4(),
            registered_sha256=hashlib.sha256(BINARY).hexdigest(), content=BINARY,
            logical_path="system/application/producer", kind="producer_binary",
            spans={"waypoint_writer": (0, 32), "boot_clock": (32, 32), "yaw_formula": (64, 32),
                   "sensor_gps_converter": (96, 32)})
        installed = verify_source_bytes(input_source_id=self.input_id, file_id=uuid4(),
            registered_sha256=hashlib.sha256(VERSION).hexdigest(), content=VERSION,
            logical_path="system/hover.version", kind="installed_version")
        session = verify_source_bytes(input_source_id=self.input_id, file_id=uuid4(),
            registered_sha256=hashlib.sha256(VERSION).hexdigest(), content=VERSION,
            logical_path="session/bin/hover.version", kind="session_version",
            source_group=session_group if session_group is not None else group)
        waypoint = target.profile_key.endswith(".waypoint")
        claim = SourceDefinitionRequest("waypoint_navigation" if waypoint else "sensor_gps_nav_pvt",
            str(target.target_id), str(member.file_entry_id), producer.file_id, installed.file_id, session.file_id,
            "002b445bb" if waypoint else "192605056")
        return (target_source, producer, installed, session), claim

    def definitions(self, target, member, content):
        sources, claim = self.evidence(target, member, content)
        return prepare_hover_definitions((target,), sources, (claim,))

    def map(self, definitions, record, member):
        mapper = RecordMapper(bind_hover_mapper(definitions), run_id=uuid4(), parser_version=PARSER_BUNDLE_VERSION,
                              mapping_version=MAPPING_VERSION)
        return mapper.map(record, MappingSource(member.logical_path, member.sha256))

    def source(self, row, member):
        return {"source_input_ref": str(self.input_id), "source_file_ref": str(member.file_entry_id),
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
                "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}

    def route(self, row, member, config):
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION, config=config)
        source = self.source(row, member)
        router.register_evidence(row, source)
        router.seal_evidence()
        return router.route(row, source_ref=source, target_status="parsed")

    def test_verified_waypoint_adds_clock_and_source_role_without_changing_raw_record(self):
        target, member, payload, record = self.parse()
        before = record.to_dict()
        definitions = self.definitions(target, member, payload)
        row = self.map(definitions, record, member)
        self.assertEqual(record.to_dict(), before)
        self.assertEqual({item["common_field"] for item in row["observations"]},
                         {"raw_boot_elapsed", "raw_position_x", "raw_position_y", "raw_position_z", "yaw"})
        for item in row["observations"]:
            metadata = item["source_semantics"]
            self.assertEqual(metadata["source_role"], "recorded_navigation_sample")
            self.assertEqual(metadata["source_definition"]["target_source"]["source_sha256"], member.sha256)
            self.assertEqual(metadata["source_definition_id"], definitions.definitions[0].metadata["source_definition_id"])
        clock, = (item for item in row["observations"] if item["common_field"] == "raw_boot_elapsed")
        self.assertEqual(clock["raw_value"], 125)
        self.assertEqual(clock["source_fields"][0]["field_path"], "t")

    def test_unverified_context_and_missing_membership_do_not_enable_the_new_clock(self):
        target, member, payload, record = self.parse()
        empty = prepare_hover_definitions((target,), (), ())
        record = replace(record, context={**record.context, "source_definition_id": "forged", "confirmed": True})
        row = self.map(empty, record, member)
        self.assertNotIn("raw_boot_elapsed", {item["common_field"] for item in row["observations"]})
        self.assertTrue(all(item["source_semantics"]["source_role"] == "waypoint" for item in row["observations"]))
        self.assertIn("MAPPING_ON_HOLD", {item["code"] for item in row["issues"]})
        self.assertIn("t", {item["field_path"] for section in ("fields", "captures", "auxiliary")
                            for item in row["parsed_snapshot"][section]})
        definitions = self.definitions(target, member, payload)
        for changed in (replace(record, target_id=uuid4()), replace(record, file_ref=uuid4()),
                        replace(record, input_source_id=uuid4()),
                        replace(record, execution=replace(record.execution, profile_revision="2"))):
            result = bind_hover_mapper(definitions)(changed)
            self.assertNotIn("raw_boot_elapsed", {item.common_field for item in result.observations})

    def test_scoped_waypoint_config_converts_only_confirmed_clock_and_yaw_bases(self):
        target, member, payload, record = self.parse()
        definitions = self.definitions(target, member, payload)
        row = self.map(definitions, record, member)
        before = deepcopy(row)
        config = build_normalization_config(definitions, ((row, self.source(row, member)),))
        self.assertEqual(len(config["overrides"]), 2)
        self.assertEqual({item["source_field"] for item in config["overrides"]}, {"t", "yaw"})
        for item in config["overrides"]:
            self.assertEqual(item["source_sha256"], member.sha256)
            self.assertEqual(item["scope"]["record_seq_first"], row["record_seq"])
            self.assertEqual(item["scope"]["record_seq_last"], row["record_seq"])
            self.assertEqual(item["evidence_refs"][0]["source_file_ref"], str(member.file_entry_id))
            self.assertTrue(item["evidence_refs"][0]["path"].startswith("/observations/"))
        routed = self.route(row, member, config)
        values = {key: value for result in routed.common_records for key, value in result["values"].items()}
        self.assertEqual(values["boot_elapsed_s"], .125)
        self.assertAlmostEqual(values["yaw_deg"], math.degrees(.5))
        self.assertEqual(values["position_x_m"], 1.0)
        self.assertEqual(routed.row["normalization"]["status"], "completed")
        self.assertEqual(row, before)

    def test_gps_units_are_scoped_without_inventing_crs_datum_or_takeoff_origin(self):
        target, member, payload, record = self.parse("ffc_sensor_gps", aircraft_fixtures.ffc_ulog())
        definitions = self.definitions(target, member, payload)
        row = self.map(definitions, record, member)
        config = build_normalization_config(definitions, ((row, self.source(row, member)),))
        self.assertEqual(len(config["overrides"]), 4)
        self.assertEqual(len({item["scope"]["segment_key"] for item in config["overrides"]}), 1)
        for item in config["overrides"]:
            self.assertFalse({"crs", "origin", "datum", "takeoff_height", "frame"} & set(item["parameters"]))
        routed = self.route(row, member, config)
        values = {key: value for result in routed.common_records for key, value in result["values"].items()}
        self.assertEqual(values["vertical_speed_m_s"], -2.5)
        self.assertEqual(values["latitude_deg"], 37.5)
        self.assertEqual(values["longitude_deg"], 127.0)
        self.assertIsNone(values["height_m"])
        self.assertEqual(routed.row["normalization"]["status"], "partial")

    def test_aggregate_ffc_definition_preserves_profile_and_scopes_gps_units_by_dataset(self):
        target, member, payload, records = self.parse("ffc_log", aircraft_fixtures.ffc_ulog(), all_records=True)
        definitions = self.definitions(target, member, payload)
        self.assertEqual(definitions.definitions[0].profile_id, "hover.x1_pro.aircraft.ffc_log")
        rows = [self.map(definitions, record, member) for record in records]
        config = build_normalization_config(definitions, ((row, self.source(row, member)) for row in rows))
        self.assertEqual(len(config["overrides"]), 4)
        self.assertEqual({item["profile_id"] for item in config["overrides"]}, {target.profile_key})
        gps, = (row for row in rows if row["record_ref"]["locator"]["dataset"] == "sensor_gps")
        self.assertEqual({item["scope"]["record_seq_first"] for item in config["overrides"]}, {gps["record_seq"]})
        routed = self.route(gps, member, config)
        values = {key: value for result in routed.common_records for key, value in result["values"].items()}
        self.assertEqual(values["vertical_speed_m_s"], -2.5)
        self.assertEqual(values["latitude_deg"], 37.5)

    def test_byte_verification_rejects_wrong_hash_and_out_of_bounds_binary_ranges(self):
        with self.assertRaises(ValueError):
            verify_source_bytes(input_source_id=self.input_id, file_id=uuid4(), registered_sha256="0" * 64,
                                content=b"changed", logical_path="source")
        for bounds in ((-1, 1), (0, 513), (True, 1), (0, 0)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                verify_source_bytes(input_source_id=self.input_id, file_id=uuid4(),
                    registered_sha256=hashlib.sha256(BINARY).hexdigest(), content=BINARY,
                    logical_path="binary", kind="producer_binary", spans={"clock": bounds})

    def test_producer_claim_requires_actual_session_build_commit_and_target_hash(self):
        target, member, payload, _ = self.parse()
        sources, claim = self.evidence(target, member, payload)
        for changed_claim in (replace(claim, target_id=str(uuid4())),
                              replace(claim, producer_commit="abcdef01"),
                              replace(claim, source_file_id=str(uuid4()))):
            with self.assertRaises(ValueError):
                prepare_hover_definitions((target,), sources, (changed_claim,))
        other_group, claim = self.evidence(target, member, payload, session_group="different-container")
        with self.assertRaises(ValueError):
            prepare_hover_definitions((target,), other_group, (claim,))
        changed_target = replace(target, files=(replace(member, content_hash_snapshot="0" * 64),))
        with self.assertRaises(ValueError):
            prepare_hover_definitions((changed_target,), sources, (claim,))
        with self.assertRaises(ValueError):
            prepare_hover_definitions((target,), sources, (claim, claim))
        with self.assertRaises(ValueError):
            prepare_hover_definitions((target,), ({"confirmed": True},), ())

    def test_mapping_metadata_cannot_approve_itself_or_another_input_for_normalization(self):
        target, member, payload, record = self.parse()
        definitions = self.definitions(target, member, payload)
        row = self.map(definitions, record, member)
        source = self.source(row, member)
        empty = prepare_hover_definitions((target,), (), ())
        with self.assertRaises(ValueError):
            build_normalization_config(empty, ((row, source),))
        for field in ("source_file_ref", "source_input_ref"):
            with self.assertRaises(ValueError):
                build_normalization_config(definitions, ((row, {**source, field: str(uuid4())}),))
        changed = deepcopy(row)
        changed["record_ref"]["source"]["source_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            build_normalization_config(definitions, ((changed, source),))
        changed = deepcopy(row)
        changed["observations"][0]["source_semantics"]["source_definition"]["producer_commit"] = "fake"
        with self.assertRaises(ValueError):
            build_normalization_config(definitions, ((changed, source),))

    def test_frozen_evidence_and_pure_preparation_do_not_read_files_or_databases(self):
        target, member, payload, record = self.parse()
        with patch("builtins.open", side_effect=AssertionError("Preparation attempted file I/O")), \
             patch("sqlite3.connect", side_effect=AssertionError("Preparation attempted DB I/O")):
            sources, claim = self.evidence(target, member, payload)
            definitions = prepare_hover_definitions((target,), sources, (claim,))
            result = bind_hover_mapper(definitions)(record)
        self.assertEqual(len(result.observations), 5)
        with self.assertRaises(TypeError):
            definitions.definitions[0].metadata["producer_commit"] = "changed"
        with self.assertRaises(TypeError):
            sources[1].spans["waypoint_writer"]["byte_offset"] = 999

    def test_config_builder_preserves_base_config_and_rejects_duplicate_rows(self):
        target, member, payload, record = self.parse()
        definitions = self.definitions(target, member, payload)
        row = self.map(definitions, record, member)
        source = self.source(row, member)
        base = {"overrides": []}
        config = build_normalization_config(definitions, ((row, source),), base_config=base)
        self.assertEqual(base, {"overrides": []})
        self.assertEqual(len(config["overrides"]), 2)
        with self.assertRaises(ValueError):
            build_normalization_config(definitions, ((row, source), (row, source)))
        before = canonical(row)
        build_normalization_config(definitions, ((row, source),))
        self.assertEqual(canonical(row), before)

    def test_csv_clock_type_and_duplicate_fields_cannot_bypass_verified_definition(self):
        target, member, payload, record = self.parse()
        definitions = self.definitions(target, member, payload)
        time, = (item for item in record.fields if item.field_path == "t")
        for wrong in (replace(time, value="125", data_type="string"), replace(time, value=True, data_type="bool")):
            changed = replace(record, fields=tuple(wrong if item.field_id == time.field_id else item for item in record.fields))
            result = bind_hover_mapper(definitions)(changed)
            self.assertNotIn("raw_boot_elapsed", {item.common_field for item in result.observations})
        duplicate = replace(record, fields=(*record.fields, replace(time, occurrence=1, field_id=uuid4())))
        result = bind_hover_mapper(definitions)(duplicate)
        self.assertNotIn("raw_boot_elapsed", {item.common_field for item in result.observations})
        issue, = (item for item in result.issues if item.common_field == "raw_boot_elapsed")
        self.assertEqual((issue.code, issue.severity), ("MAPPING_CONDITION_NOT_MET", "warning"))

    def test_real_review_lookup_rejects_unknown_producer_even_with_matching_version_claims(self):
        self.review_lookup.stop()
        target, member, payload, _ = self.parse()
        sources, claim = self.evidence(target, member, payload)
        with self.assertRaisesRegex(ValueError, "have not been reviewed"):
            prepare_hover_definitions((target,), sources, (claim,))
        self.assertIsNone(_reviewed_producer("waypoint_navigation", "0" * 64, "002b445bb", "8.0.503"))
        self.assertIsNone(_reviewed_producer("waypoint_navigation",
            "d2c6c308131a0f5141096fe4fd1c4e7865bac5a990401fb56c3a3dfddbc4e456", "002b445bc", "8.0.503"))
        self.assertIsNone(_reviewed_producer("waypoint_navigation",
            "d2c6c308131a0f5141096fe4fd1c4e7865bac5a990401fb56c3a3dfddbc4e456", "002b445bb", "8.0.504"))
        gps = _reviewed_producer("sensor_gps_nav_pvt",
            "8bf88873e3e93099ea8d71b4cd71e0be6d6dca24ac05f579274537cbeef930e2", "192605056", "8.0.503")
        self.assertEqual(gps["sensor_gps_converter"]["byte_offset"], 398349)
        self.assertEqual(gps["sensor_gps_converter"]["byte_length"], 832)

    def test_reviewed_producer_range_names_do_not_allow_different_byte_ranges(self):
        target, member, payload, _ = self.parse()
        sources, claim = self.evidence(target, member, payload)
        wrong_ranges = verify_source_bytes(input_source_id=self.input_id, file_id=sources[1].file_id,
            registered_sha256=hashlib.sha256(BINARY).hexdigest(), content=BINARY,
            logical_path="system/application/producer", kind="producer_binary",
            spans={"waypoint_writer": (1, 32), "boot_clock": (32, 32), "yaw_formula": (64, 32)})
        with self.assertRaisesRegex(ValueError, "have not been reviewed"):
            prepare_hover_definitions((target,), (sources[0], wrong_ranges, *sources[2:]), (claim,))

    def test_multiple_csv_rows_keep_basis_identity_and_definition_consistent(self):
        target, member, payload, records = self.parse(
            payload=b"t,x,y,z,yaw\n125,1.0,2.0,-3.0,0.5\n250,2.0,3.0,-4.0,0.75\n", all_records=True)
        definitions = self.definitions(target, member, payload)
        mapper = RecordMapper(bind_hover_mapper(definitions), run_id=uuid4(), parser_version=PARSER_BUNDLE_VERSION,
                              mapping_version=MAPPING_VERSION)
        rows = tuple(mapper.map(record, MappingSource(member.logical_path, member.sha256)) for record in records)
        self.assertEqual([row["record_seq"] for row in rows], [0, 1])
        config = build_normalization_config(definitions, ((row, self.source(row, member)) for row in rows))
        segments = {item["scope"]["segment_key"] for item in config["overrides"]}
        self.assertEqual(len(segments), 2)
        for row in rows:
            row_segments = {item["scope"]["segment_key"] for item in config["overrides"]
                            if item["scope"]["record_seq_first"] == row["record_seq"]}
            self.assertEqual(len(row_segments), 1)
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION, config=config)
        for row in rows:
            router.register_evidence(row, self.source(row, member))
        router.seal_evidence()
        bases, clocks = {}, []
        for row in rows:
            routed = router.route(row, source_ref=self.source(row, member), target_status="parsed")
            clocks.extend(result["values"]["boot_elapsed_s"] for result in routed.common_records
                          if "boot_elapsed_s" in result["values"])
            for basis in routed.common_bases:
                identifier = basis["basis_ref"]
                encoded = canonical(native(basis))
                if identifier in bases:
                    self.assertEqual(bases[identifier], encoded, "One basis identity has conflicting record scopes")
                bases[identifier] = encoded
        self.assertEqual(clocks, [.125, .25])
        self.assertEqual(len(bases), 3)


if __name__ == "__main__":
    unittest.main()
