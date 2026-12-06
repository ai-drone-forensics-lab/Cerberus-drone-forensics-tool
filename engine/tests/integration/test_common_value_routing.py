"""Route verified mapped values to Common rows without normalizing direct cells."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper, canonical
from cerberus_engine.normalization.columns import COMMON_COLUMNS
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord, ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
from plugins.hover_x1_pro.plugin import get_plugins

import test_hover_aircraft as aircraft_fixtures
import test_normalization_common_schema as schema_fixtures


class CommonValueRoutingTests(unittest.TestCase):
    def test_source_rpc_omission_warning_keeps_raw_record_without_normalization_failure(self):
        payload = (b'[1 2026-09-14 19:05:06] [I|InterfaceWifi]: [rpc] Req:50 Rep:60 - '
                   b'data length too long: 6579, ignore print. spent time:251\n')
        row, = self.actual_hover("aircraft", "app_log", payload, "control_engine.log")
        self.assertEqual([item["common_field"] for item in row["observations"]], ["raw_boot_elapsed"])
        self.assertEqual(row["observations"][0]["raw_value"], "1")
        self.assertTrue(row["parsed_snapshot"]["errors"])
        self.assertTrue(all(item["severity"] == "warning" for item in row["parsed_snapshot"]["errors"]))
        for legacy in (False, True):
            original = deepcopy(row)
            if legacy:
                original["mapping_status"] = "upstream_error"
            with self.subTest(legacy=legacy):
                routed = self.router(original, rules_for).route(original, source_ref=self.source(original))
                self.assertEqual(routed.row["normalization"]["status"], "completed")
                self.assertEqual(self.values(routed.common_records), {"boot_elapsed_s": 0.001})
                self.assertEqual([item["table"] for item in routed.common_records], ["time_position"])
                self.assertEqual(dict(routed.counts), {"direct": 0, "normalized": 1, "excluded": 0})
                self.assert_original_unchanged(routed, original)
                db, _, _, _ = self.store_with_real_migration(routed)
                self.assertEqual(db.execute("SELECT boot_elapsed_s FROM time_position").fetchall(), [(0.001,)])
                self.assertEqual(db.execute("SELECT count(*) FROM control").fetchone(), (0,))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.case_id, self.input_id, self.file_id = uuid4(), uuid4(), uuid4()
        self.registry = PluginRegistry()
        for profile in get_plugins():
            self.registry.register(profile)

    def source(self, row):
        return {"source_input_ref": self.input_id.hex, "source_file_ref": self.file_id.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
                "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}

    def actual_hover(self, platform, profile, payload, logical):
        path = self.folder / (uuid4().hex + ".source")
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        target = ParsingTarget(uuid4(), self.case_id, f"hover.x1_pro.{platform}.{profile}", "1", "READY",
            (TargetFile(self.file_id, self.input_id, logical, "primary", True, path, digest, digest,
                        source_platform=platform),), manufacturer="Hover", device_model="Hover X1 Pro")
        parsed = ParserRunner(self.registry).run(target)
        self.assertEqual(parsed.status, "SUCCEEDED", parsed.diagnostics)
        mapper = RecordMapper(map_record, run_id=uuid4(), parser_version=PARSER_BUNDLE_VERSION,
                              mapping_version=MAPPING_VERSION)
        return tuple(mapper.map(record, MappingSource(logical, digest)) for record in parsed.records)

    def generic(self, values, specs):
        execution = ParseExecution("fixture.common.aircraft.routing", "1", "common-routing-fixture", "1",
            "routing-parser-v1", "parsed-v1", manufacturer="Fixture", model="Routing fixture")
        fields = tuple(ParsedField(key, value, data_type=type(value).__name__,
            value_state="null" if value is None else "present", locator={"row_index": 0, "column": key})
            for key, value in values.items())
        record = ParsedRecord(uuid4(), uuid4(), self.input_id, self.file_id, "state_sample", fields,
            {"row_index": 0}, execution.parser_ruleset_version, platform="aircraft", execution=execution)
        mapper = RecordMapper(lambda raw: MappingResult(tuple(ObservationDraft(item.field_path, item)
                              for item in raw.fields)), run_id=uuid4(), parser_version="routing-parser-v1",
                              mapping_version="routing-mapping-v1")
        row = mapper.map(record, MappingSource("fixtures/routing.dat", "a" * 64))

        def provider(_, observation):
            key = observation["common_field"]
            table, column = COMMON_COLUMNS[key]
            spec = specs[key]
            return (NormalizationRule(table, column, spec["operation"], parameters=spec.get("parameters", {}),
                group=spec.get("group", "default"), context=spec.get("context", {})),)

        return row, provider

    def router(self, row, provider, *, target_status="parsed"):
        router = CommonRecordRouter(provider, run_id=uuid4(), version=NORMALIZATION_VERSION, config={})
        router.register_evidence(row, self.source(row), target_status=target_status)
        router.seal_evidence()
        return router

    @staticmethod
    def values(records):
        return {key: value for record in records for key, value in record["values"].items()}

    def assert_original_unchanged(self, routed, original):
        self.assertEqual(canonical({**routed.row, "normalization": None}), canonical(original))

    def store_with_real_migration(self, routed):
        fixture = schema_fixtures.NormalizationCommonSchemaTests(
            "test_normalized_column_catalog_matches_approved_migration")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.case_id, fixture.input_id, fixture.file_id = self.case_id, self.input_id, self.file_id
        prepared = routed.row
        prepared["normalization"]["records"] = native(routed.common_records)
        prepared["normalization"]["bases"] = native(routed.common_bases)
        common_run, source_id, results = fixture.allocate_for_test(prepared)
        return fixture.db, common_run, source_id, results

    def test_actual_hover_serial_and_app_id_bypass_normalizer_and_preserve_v4(self):
        serial_rows = self.actual_hover("aircraft", "serial", b"hover=HOVER-ROUTING-001\nboard=BOARD\n",
                                        "persist/hover.sn")
        app_rows = self.actual_hover("ios", "container_metadata",
            plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}), "Library/metadata.plist")
        cases = [(row, "serial_number", "HOVER-ROUTING-001") for row in serial_rows if row["observations"]]
        cases += [(row, "app_id", "com.zerozerorobotics.hover") for row in app_rows if row["observations"]]
        self.assertEqual(len(cases), 2)
        for row, column, expected in cases:
            with self.subTest(column=column):
                before = deepcopy(row)
                router = self.router(row, rules_for)
                with patch.object(Normalizer, "normalize", side_effect=AssertionError("Direct values reached normalize")), \
                     patch.object(Normalizer, "_convert", side_effect=AssertionError("Direct values reached conversion")):
                    routed = router.route(row, source_ref=self.source(row), target_status="parsed")
                self.assertEqual(routed.row["normalization"]["records"], [])
                self.assertEqual(self.values(routed.direct_records)[column], expected)
                self.assertEqual(self.values(routed.common_records)[column], expected)
                self.assertEqual(dict(routed.counts), {"direct": 1, "normalized": 0, "excluded": 0})
                self.assertEqual(row, before)
                self.assert_original_unchanged(routed, before)
                db, common_run, source_id, _ = self.store_with_real_migration(routed)
                table = "aircraft" if column == "serial_number" else "app_info"
                stored = db.execute(f"SELECT {column},common_run_id,source_record_id FROM {table}").fetchone()
                self.assertEqual(stored, (expected, common_run, source_id))

    def route_rpc_with_clock_checks(self, row):
        expected = (["raw_boot_elapsed"] if row["platform"] == "aircraft"
                    else ["raw_sample_time", "raw_log_elapsed"])
        converted = []
        original_convert = Normalizer._convert

        def convert(normalizer, source_row, observation, rule, source, entries):
            # RPC values must remain direct; only independent clock observations may convert.
            self.assertIn(observation["common_field"], expected)
            converted.append(observation["common_field"])
            return original_convert(normalizer, source_row, observation, rule, source, entries)

        router = self.router(row, rules_for)
        with patch.object(Normalizer, "normalize", side_effect=AssertionError("RPC routing reached normalize")), \
             patch.object(Normalizer, "_convert", convert):
            routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        self.assertCountEqual(converted, expected)
        normalized = routed.row["normalization"]
        self.assertTrue(normalized["records"])
        self.assertTrue(all(item["table"] == "time_position" for item in normalized["records"]))
        if row["platform"] == "aircraft":
            self.assertEqual(normalized["status"], "completed")
            self.assertEqual(self.values(normalized["records"]), {"boot_elapsed_s": 0.001})
            self.assertEqual(normalized["issues"], [])
        else:
            # A clock token without a scoped date/timezone or anchor cannot invent UTC/elapsed time.
            self.assertEqual(normalized["status"], "partial")
            self.assertEqual(self.values(normalized["records"]),
                             {"sample_time_utc_s": None, "log_elapsed_s": None})
            self.assertEqual([item["code"] for item in normalized["issues"]],
                             ["NORMALIZATION_TIME_BASIS_UNCONFIRMED"] * 2)
            for item in normalized["records"]:
                self.assertTrue(all(q["status"] == "unavailable" for q in item["quality"].values()))
        controls = [item for item in routed.common_records if item["table"] == "control"]
        self.assertTrue(controls)
        self.assertTrue(all(q["context"]["handling"] == "direct"
                            for item in controls for q in item["quality"].values()))
        self.assert_original_unchanged(routed, row)
        return router, routed

    def test_actual_rpc_compounds_preserve_duplicates_bytes_and_arrays_in_common_text(self):
        body = r'id:1 future_response:{same:1 same:2 blobs:["\377\000",null] inner:{large:1208925819614629174706176}}'
        forbidden = {"source_field_ref", "locator", "name_locator", "component_path", "parent_path",
                     "type_basis", "field_status", "presence", "error_refs", "missing_members"}
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform):
                if platform == "aircraft":
                    line = "[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n"
                elif platform == "android":
                    line = "2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.RpcResponse@a1 " + body + "\n"
                else:
                    line = "12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {" + body + "}\n"
                logical = ("control_engine.log" if platform == "aircraft" else
                           "data/user/0/com.zerozerorobotics.hover/files/appLog/HoverX1/test.log" if platform == "android" else
                           "Library/Caches/Logs/test.log")
                row, = self.actual_hover(platform, "app_log", line.encode(), logical)
                before = deepcopy(row)
                router, routed = self.route_rpc_with_clock_checks(row)
                self.assertEqual(row, before)
                text = self.values(routed.common_records)["request_result"]
                payload = json.loads(text)
                self.assertEqual(payload["format_version"], "cerberus.request_result.v1")
                root = payload["payload"]
                self.assertEqual(root["node_kind"], "object")
                members = root["members"]
                self.assertEqual([(m["name"], m["occurrence"]) for m in members],
                                 [("same", 0), ("same", 1), ("blobs", 0), ("inner", 0)])
                self.assertEqual([m["node"]["value"] for m in members[:2]], [1, 2])
                blobs = members[2]["node"]
                self.assertEqual(blobs["node_kind"], "array")
                self.assertEqual(blobs["items"][0]["value_encoding"], "binary_base64")
                self.assertEqual(blobs["items"][0]["value"], "/wA=")
                self.assertEqual(blobs["items"][1]["node_kind"], "null")
                self.assertEqual(members[3]["node"]["members"][0]["node"]["value_encoding"], "int_decimal")

                def check(node):
                    if isinstance(node, dict):
                        self.assertFalse(forbidden & node.keys())
                        for item in node.values():
                            check(item)
                    elif isinstance(node, list):
                        for item in node:
                            check(item)

                check(payload)
                db, _, _, _ = self.store_with_real_migration(routed)
                self.assertEqual(db.execute("SELECT request_result,event_role FROM control").fetchone(), (text, "response"))
                altered = routed.row
                altered["normalization"]["status"] = (
                    "completed" if altered["normalization"]["status"] == "partial" else "partial")
                with self.assertRaises(ValueError):
                    router.validate(altered, source_ref=self.source(row), target_status="parsed")

    def test_request_json_preserves_duplicate_members_and_bytes_without_changing_plain_json(self):
        bodies = (r'id:1 future_request:{mode:6 state:{value:"AI_START" value:"IDLE"} data:"\377\000"}',
                  r'id:2 future_request:{mode:6 parameter0:0 parameter1:0}')
        lines = ["12:00:00.123 INFO ble <H130PBRpcRequest 0xa>: {" + body + "}\n" for body in bodies]
        rows = self.actual_hover("ios", "app_log", "".join(lines).encode(), "Library/Caches/Logs/request.log")
        for index, row in enumerate(rows):
            before = deepcopy(row)
            _, routed = self.route_rpc_with_clock_checks(row)
            self.assertEqual(row, before)
            parameters = self.values(routed.common_records)["request_parameters_json"]
            if index == 0:
                self.assertEqual(parameters["format_version"], "cerberus.request_parameters.v1")
                members = parameters["payload"]["members"]
                states = members[1]["node"]["members"]
                self.assertEqual([(item["name"], item["occurrence"], item["node"]["value"]) for item in states],
                                 [("value", 0, "AI_START"), ("value", 1, "IDLE")])
                self.assertEqual(members[2]["node"]["value_encoding"], "binary_base64")
                self.assertEqual(members[2]["node"]["value"], "/wA=")
            else:
                self.assertEqual(parameters, {"mode": 6, "parameter0": 0, "parameter1": 0})
            db, _, _, _ = self.store_with_real_migration(routed)
            stored, role = db.execute("SELECT request_parameters_json,event_role FROM control").fetchone()
            self.assertEqual(json.loads(stored), native(parameters))
            self.assertEqual(role, "request")

    def test_actual_rc_native_channels_bypass_conversion_but_microseconds_are_normalized(self):
        row, = self.actual_hover("aircraft", "captain_rc_recv_info", aircraft_fixtures.captain_ulog(),
                                  "captain_log/captain.1.ulg")
        before = deepcopy(row)
        router = self.router(row, rules_for)
        converted = []
        original_convert = Normalizer._convert

        def traced(normalizer, mapped, observation, *args, **kwargs):
            converted.append(observation["common_field"])
            return original_convert(normalizer, mapped, observation, *args, **kwargs)

        with patch.object(Normalizer, "_convert", new=traced):
            routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        self.assertEqual(converted, ["raw_boot_elapsed"])
        self.assertEqual(routed.counts["normalized"], 1)
        self.assertGreater(routed.counts["direct"], 4)
        self.assertEqual(routed.counts["excluded"], 0)
        self.assertEqual(self.values(routed.direct_records)["control_throttle"], -1.25)
        pending_values = self.values(routed.row["normalization"]["records"])
        self.assertEqual(pending_values, {"boot_elapsed_s": (2**53 + 1) / 1_000_000})
        timestamp, = (item for item in routed.row["observations"] if item["common_field"] == "raw_boot_elapsed")
        self.assertEqual(timestamp["raw_value_encoding"], "int_decimal")
        self.assertEqual(timestamp["raw_value"], str(2**53 + 1))
        self.assert_original_unchanged(routed, before)
        db, common_run, source_id, _ = self.store_with_real_migration(routed)
        self.assertEqual(db.execute("SELECT boot_elapsed_s,common_run_id,source_record_id FROM time_position").fetchone(),
                         ((2**53 + 1) / 1_000_000, common_run, source_id))
        channels = db.execute("SELECT control_throttle FROM control WHERE control_throttle IS NOT NULL").fetchall()
        self.assertGreaterEqual(len(channels), 2)
        self.assertEqual({value for value, in channels}, {-1.25})
        self.assertEqual(db.execute("SELECT COUNT(*) FROM source_record").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM common_run").fetchone()[0], 1)

    def test_mixed_behavior_merges_direct_and_pending_cells_before_ddl_storage(self):
        row, provider = self.generic({"flight_state": "flying", "roll": 0.5}, {
            "flight_state": {"operation": "code"},
            "roll": {"operation": "angle", "parameters": {"source_unit": "rad",
                "axis_definition": "body_x", "direction": "right_hand"}},
        })
        router = self.router(row, provider)
        converted = []
        original_convert = Normalizer._convert

        def traced(normalizer, mapped, observation, *args, **kwargs):
            converted.append(observation["common_field"])
            return original_convert(normalizer, mapped, observation, *args, **kwargs)

        with patch.object(Normalizer, "_convert", new=traced):
            routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        self.assertEqual(converted, ["roll"])
        self.assertEqual(dict(routed.counts), {"direct": 1, "normalized": 1, "excluded": 0})
        pending, = routed.row["normalization"]["records"]
        self.assertEqual(set(pending["values"]), {"roll_deg"})
        common, = routed.common_records
        self.assertEqual(common["values"]["flight_state"], "flying")
        self.assertAlmostEqual(common["values"]["roll_deg"], 28.64788975654116)
        self.assertEqual(common["result_id"], pending["result_id"])
        self.assert_original_unchanged(routed, row)
        db, common_run, source_id, _ = self.store_with_real_migration(routed)
        state, roll, stored_run, stored_source = db.execute(
            "SELECT flight_state,roll_deg,common_run_id,source_record_id FROM behavior").fetchone()
        self.assertEqual((state, stored_run, stored_source), ("flying", common_run, source_id))
        self.assertAlmostEqual(roll, 28.64788975654116)
        refs = {ref["record_id"] for quality in common["quality"].values() for ref in quality["source_refs"]}
        self.assertEqual(refs, {row["record_ref"]["record_id"]})

    def test_already_final_physical_values_use_direct_route_with_confirmed_bases(self):
        row, provider = self.generic({"raw_sample_time": 1735689600.125, "raw_latitude": 37.5,
                                      "raw_longitude": 127.0}, {
            "raw_sample_time": {"operation": "time", "parameters": {"source_unit": "s", "epoch": "unix"}, "group": "clock"},
            **{key: {"operation": "coordinate", "parameters": {"source_unit": "deg", "crs": "EPSG:4326"}, "group": "gps"}
               for key in ("raw_latitude", "raw_longitude")},
        })
        router = self.router(row, provider)
        with patch.object(Normalizer, "normalize", side_effect=AssertionError("Final physical values reached normalize")), \
             patch.object(Normalizer, "_convert", side_effect=AssertionError("Final physical values were converted")):
            routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        self.assertEqual(dict(routed.counts), {"direct": 3, "normalized": 0, "excluded": 0})
        self.assertEqual(routed.row["normalization"]["records"], [])
        self.assertEqual(self.values(routed.common_records), {"sample_time_utc_s": 1735689600.125,
                                                            "latitude_deg": 37.5, "longitude_deg": 127.0})
        self.assertEqual({basis["kind"] for basis in routed.common_bases}, {"time", "position"})
        db, _, _, _ = self.store_with_real_migration(routed)
        self.assertEqual(db.execute("SELECT sample_time_utc_s FROM time_position WHERE sample_time_utc_s IS NOT NULL").fetchone(),
                         (1735689600.125,))
        self.assertEqual(db.execute("SELECT latitude_deg,longitude_deg FROM time_position WHERE latitude_deg IS NOT NULL").fetchone(),
                         (37.5, 127.0))

    def test_direct_and_pending_slots_do_not_collide_on_result_id_or_occurrence(self):
        row, provider = self.generic({"flight_state": "flying", "roll": 0.5, "motor_state": "armed", "heading": 1.0}, {
            "flight_state": {"operation": "code", "group": "mixed"},
            "roll": {"operation": "angle", "parameters": {"source_unit": "rad"}, "group": "mixed"},
            "motor_state": {"operation": "code", "group": "direct_only"},
            "heading": {"operation": "angle", "parameters": {"source_unit": "rad"}, "group": "other_angle"},
        })
        router = self.router(row, provider)
        routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        pending = routed.row["normalization"]["records"]
        common = routed.common_records
        self.assertEqual(len(pending), 2)
        self.assertEqual(len(common), 3)
        self.assertEqual({record["occurrence"] for record in pending}, {0, 1})
        self.assertEqual({record["occurrence"] for record in common}, {0, 1, 2})
        self.assertEqual(len({record["result_id"] for record in common}), 3)
        self.assertEqual(dict(routed.counts), {"direct": 2, "normalized": 2, "excluded": 0})
        self.store_with_real_migration(routed)

    def test_tampered_direct_observation_is_excluded_without_conversion_fallback(self):
        rows = self.actual_hover("aircraft", "serial", b"hover=ORIGINAL\nboard=BOARD\n", "persist/hover.sn")
        row, = (item for item in rows if item["observations"])
        row["observations"][0]["raw_value"] = "TAMPERED"
        router = self.router(row, rules_for)
        with patch.object(Normalizer, "_convert", side_effect=AssertionError("Tampered value reached conversion")):
            routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        self.assertEqual(tuple(routed.direct_records), ())
        self.assertEqual(tuple(routed.common_records), ())
        self.assertEqual(dict(routed.counts), {"direct": 0, "normalized": 0, "excluded": 1})
        self.assertIn("NORMALIZATION_INPUT_MISMATCH", {issue["code"] for issue in routed.row["normalization"]["issues"]})

    def test_failed_target_cannot_publish_direct_values(self):
        rows = self.actual_hover("aircraft", "serial", b"hover=SOURCE\nboard=BOARD\n", "persist/hover.sn")
        row, = (item for item in rows if item["observations"])
        router = self.router(row, rules_for, target_status="failed")
        with patch.object(Normalizer, "_convert", side_effect=AssertionError("Failed target reached conversion")):
            routed = router.route(row, source_ref=self.source(row), target_status="failed")
        self.assertEqual(routed.row["normalization"]["status"], "failed")
        self.assertEqual(tuple(routed.common_records), ())
        self.assertEqual(tuple(routed.direct_records), ())
        self.assertEqual(dict(routed.counts), {"direct": 0, "normalized": 0, "excluded": 1})
        self.assert_original_unchanged(routed, row)

    def test_routed_result_is_frozen_and_row_access_returns_independent_copy(self):
        rows = self.actual_hover("aircraft", "serial", b"hover=SOURCE\nboard=BOARD\n", "persist/hover.sn")
        row, = (item for item in rows if item["observations"])
        routed = self.router(row, rules_for).route(row, source_ref=self.source(row), target_status="parsed")
        exposed = routed.row
        exposed["observations"][0]["raw_value"] = "CHANGED"
        self.assertEqual(routed.row["observations"][0]["raw_value"], "SOURCE")
        with self.assertRaises(TypeError):
            routed.direct_records[0]["values"]["serial_number"] = "CHANGED"
        with self.assertRaises(TypeError):
            routed.counts["direct"] = 0
        self.assert_original_unchanged(routed, row)

    def test_persisted_result_validation_rejects_changed_value_and_direct_cell_injection(self):
        row, provider = self.generic({"flight_state": "flying", "roll": 0.5}, {
            "flight_state": {"operation": "code"},
            "roll": {"operation": "angle", "parameters": {"source_unit": "rad"}},
        })
        router = self.router(row, provider)
        routed = router.route(row, source_ref=self.source(row), target_status="parsed")
        validated = router.validate(routed.row, source_ref=self.source(row), target_status="parsed")
        self.assertEqual(native(validated.common_records), native(routed.common_records))
        self.assertEqual(router.accounting(routed.row, source_ref=self.source(row), target_status="parsed"),
                         {"direct": 1, "normalized": 1, "excluded": 0})
        changed_value = routed.row
        changed_value["normalization"]["records"][0]["values"]["roll_deg"] = 999.0
        with self.assertRaises(ValueError):
            router.validate(changed_value, source_ref=self.source(row), target_status="parsed")
        injected_direct = routed.row
        injected_direct["normalization"]["records"][0]["values"]["flight_state"] = "flying"
        with self.assertRaises(ValueError):
            router.validate(injected_direct, source_ref=self.source(row), target_status="parsed")

    def test_identity_speed_and_explicit_unit_scale_one_bypass_conversion(self):
        row, provider = self.generic({"horizontal_speed": 2.5, "velocity_z": -1.25, "control_aileron": 0.25}, {
            "horizontal_speed": {"operation": "speed", "parameters": {"source_unit": "m_s"}},
            "velocity_z": {"operation": "speed", "parameters": {"source_unit": "m_s", "frame": "NEU", "direction": "up"}},
            "control_aileron": {"operation": "number", "parameters": {"source_unit": "fixture_native", "scale": 1},
                "context": {"event_role": "control_input"}},
        })
        router = self.router(row, provider)
        with patch.object(Normalizer, "_convert", side_effect=AssertionError("An identity reached conversion")):
            routed = router.route(row, source_ref=self.source(row))
        values = self.values(routed.common_records)
        self.assertEqual((values["horizontal_speed_m_s"], values["velocity_z_m_s"], values["control_aileron"]),
                         (2.5, -1.25, 0.25))
        self.assertEqual(dict(routed.counts), {"direct": 3, "normalized": 0, "excluded": 0})
        self.assertEqual(routed.row["normalization"]["records"], [])
        self.store_with_real_migration(routed)

    def test_conflicting_coordinate_sentinel_is_excluded_without_partial_position(self):
        row, provider = self.generic({"raw_latitude": 0, "raw_longitude": 0}, {
            "raw_latitude": {"operation": "coordinate", "parameters": {
                "source_unit": "deg", "crs": "EPSG:4326", "zero_pair_is_not_recorded": True}},
            "raw_longitude": {"operation": "coordinate", "parameters": {"source_unit": "deg", "crs": "EPSG:4326"}},
        })
        router = self.router(row, provider)
        with patch.object(Normalizer, "_convert", side_effect=AssertionError("A rejected direct pair reached conversion")):
            routed = router.route(row, source_ref=self.source(row))
        self.assertEqual(tuple(routed.common_records), ())
        self.assertEqual({issue["code"] for issue in routed.row["normalization"]["issues"]},
                         {"NORMALIZATION_PAIR_INCOMPLETE"})
        self.assertEqual(dict(routed.counts), {"direct": 0, "normalized": 0, "excluded": 2})

    def test_direct_path_still_rejects_boolean_and_inexact_real_values(self):
        for value in (True, 2**53 + 1):
            with self.subTest(value=value):
                row, provider = self.generic({"control_aileron": value}, {
                    "control_aileron": {"operation": "number", "parameters": {"source_unit": "fixture_native", "scale": 1},
                        "context": {"event_role": "control_input"}},
                })
                router = self.router(row, provider)
                with patch.object(Normalizer, "_convert", side_effect=AssertionError("An invalid direct value reached conversion")):
                    routed = router.route(row, source_ref=self.source(row))
                self.assertEqual(tuple(routed.common_records), ())
                self.assertEqual(dict(routed.counts), {"direct": 0, "normalized": 0, "excluded": 1})
                self.assertEqual({issue["code"] for issue in routed.row["normalization"]["issues"]},
                                 {"NORMALIZATION_VALUE_INVALID"})
                self.assert_original_unchanged(routed, row)


if __name__ == "__main__":
    unittest.main()
