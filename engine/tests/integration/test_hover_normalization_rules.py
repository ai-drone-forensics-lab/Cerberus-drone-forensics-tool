"""Check HOVER rule selection using native parser and mapped-v4 records."""

from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.normalization.columns import COMMON_COLUMNS
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.normalization.validation import validate_normalized_record
from cerberus_engine.parsing.errors import freeze
from cerberus_engine.parsing.models import ParsedRecord, ParseExecution, ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.mapping.aircraft import COMMON_FIELDS, FOLLOW_SETTING
from plugins.hover_x1_pro.normalization import FIELD_COVERAGE, NORMALIZATION_VERSION, rules_for
from plugins.hover_x1_pro.plugin import get_plugins


_SOURCE_IDS = {}


def source_scope(row):
    input_id, file_id = _SOURCE_IDS[row["record_ref"]["record_id"]]
    return {"source_input_ref": input_id, "source_file_ref": file_id,
        "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
        "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
        "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}


def raw(path, value, *, semantics=None, kind=None, location=None, occurrence=0):
    return replace(field(path, value, location or {"kind": "text", "byte_offset": 10, "byte_length": 1},
                         kind=kind, context={"source_semantics": semantics or {}}), occurrence=occurrence)


def mapped(platform, profile, kind, sources, *, structure=None, locator=None, context=None):
    execution = ParseExecution(f"hover.x1_pro.{platform}.{profile}", "1", "hover_x1_pro", "0.2.0", "hover-raw-v1",
                               "cerberus-parsed-record-draft-v1", manufacturer="Hover", model="Hover X1 Pro")
    native = ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), kind, tuple(sources), locator or {"line_start": 1},
                          "hover-raw-v1", platform=platform, execution=execution,
                          context={"structure": structure or {}, **(context or {})})
    return map_native(native)


def map_native(native):
    mapper = RecordMapper(map_record, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="parser-test-1")
    result = mapper.map(native, MappingSource("test/source", "a" * 64))
    _SOURCE_IDS[result["record_ref"]["record_id"]] = (native.input_source_id.hex, native.file_ref.hex)
    validate_record(result)
    return result


def observation(row, common_field, index=0):
    return [item for item in row["observations"] if item["common_field"] == common_field][index]


def selected(row, common_field, index=0):
    rules = rules_for(row, observation(row, common_field, index))
    if len(rules) != 1:
        raise AssertionError((common_field, rules))
    return rules[0]


class HoverNormalizationRuleTests(unittest.TestCase):
    def test_aircraft_prefix_is_log_write_boottime_and_never_calendar_utc(self):
        row=mapped('aircraft','app_log','aircraft_message',
            (raw('__parsed.log.elapsed_token','5117.594',kind='string'),
             raw('__parsed.log.clock','2026-10-30 14:18:51',kind='string')),
            structure={'message_kind':'unselected_message'})
        obs=observation(row,'raw_boot_elapsed')
        self.assertEqual(obs['raw_value'],'5117.594')
        rule=selected(row,'raw_boot_elapsed')
        self.assertEqual(rule.parameters['source_unit'],'ms')
        self.assertEqual(rule.context['source_role'],'log_written_time')
        result=Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION).normalize(row,source_ref=source_scope(row))
        validate_normalized_record(result,row)
        records=result['normalization']['records']
        self.assertEqual(records[0]['values']['boot_elapsed_s'],5.117594)
        self.assertTrue(all('sample_time_utc_s' not in r['values'] for r in records))

    def test_all_54_actual_hover_keys_have_canonical_targets_without_on_ground(self):
        self.assertEqual(NORMALIZATION_VERSION, "hover-normalization-v25")
        self.assertEqual(set(FIELD_COVERAGE), set(COMMON_FIELDS))
        self.assertEqual(len(FIELD_COVERAGE), 54)
        self.assertNotIn("on_ground", FIELD_COVERAGE)
        for name, (table, column, _) in FIELD_COVERAGE.items():
            self.assertEqual((table, column), COMMON_COLUMNS[name])

    def test_identity_code_json_and_count_operations_keep_source_contracts(self):
        serial = mapped("aircraft", "serial", "key_value", (raw("hover", "SN0"),))
        identity = selected(serial, "aircraft_sn")
        self.assertEqual((identity.table, identity.column, identity.operation), ("aircraft", "serial_number", "text"))
        gps = mapped("aircraft", "ffc_sensor_gps", "ulog_sample", (raw("fix_type", 0), raw("num_sv", 0)),
                     locator={"dataset": "sensor_gps", "multi_id": 0, "row_index": 0})
        self.assertEqual(selected(gps, "raw_position_status").operation, "code")
        count = selected(gps, "raw_satellite_count")
        self.assertEqual(count.operation, "integer")
        self.assertEqual(dict(count.parameters), {"source_unit": "count", "minimum": 0})
        self.assertEqual(observation(gps, "raw_satellite_count")["raw_value"], 0)
        media = mapped("aircraft", "media_db", "sqlite_row", (raw("MEDIADATA.uuid", "id"), raw("MEDIADATA.type", 0)),
                       locator={"table": "MEDIADATA", "rowid": 1})
        self.assertEqual(selected(media, "media_id").operation, "identifier")
        self.assertEqual(selected(media, "media_type").operation, "code")

    def test_only_documented_rc_ulog_clock_gets_default_microseconds_and_boot_origin(self):
        rc = mapped("aircraft", "captain_rc_recv_info", "ulog_sample", (raw("timestamp", 2**53 + 1, kind="uint64"),),
                    locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 1})
        rule = selected(rc, "raw_boot_elapsed")
        self.assertEqual(rule.operation, "elapsed")
        self.assertEqual(dict(rule.parameters), {"source_unit": "us", "origin": "boot"})
        self.assertEqual(observation(rc, "raw_boot_elapsed")["raw_value"], str(2**53 + 1))
        self.assertNotIn("anchor", rule.parameters)
        other = deepcopy(rc)
        other["profile_id"] = "hover.x1_pro.aircraft.ffc_sensor_gps"
        other["record_ref"]["locator"]["dataset"] = "sensor_gps"
        ffc_rules = rules_for(other, observation(other, "raw_boot_elapsed"))
        self.assertEqual(len(ffc_rules), 1)
        self.assertEqual(ffc_rules[0].parameters["source_unit"], "us")
        self.assertIsNone(ffc_rules[0].parameters["origin"])
        self.assertTrue(ffc_rules[0].context["clock_sync_required"])

    def test_unknown_trajectory_units_epochs_and_sidecar_timezone_are_not_invented(self):
        sources = tuple(raw("__parsed.trajectory." + name, value) for name, value in
                        (("utc_time", 1792387095000), ("flight_time", 100), ("presentation_time", 200), ("flight_speed", 2.5)))
        row = mapped("aircraft", "trajectory", "trajectory_sample", sources)
        self.assertFalse(any(item["common_field"] == "horizontal_speed" for item in row["observations"]))
        for key in ("raw_sample_time", "raw_flight_elapsed", "raw_log_elapsed"):
            rule = selected(row, key)
            self.assertNotIn("source_unit", rule.parameters)
            self.assertNotIn("epoch", rule.parameters)
            self.assertNotIn("origin", rule.parameters)
        sidecar = mapped("aircraft", "video_sidecar", "sidecar_property", (raw("StartSystime", "2026-10-19 14:32:10.123"),))
        self.assertEqual(selected(sidecar, "media_starttime").operation, "time")
        self.assertNotIn("timezone", selected(sidecar, "media_starttime").parameters)

    def test_gps_needs_explicit_source_unit_and_crs_even_when_values_look_like_degrees(self):
        row = mapped("aircraft", "ffc_sensor_gps", "ulog_sample", (raw("lat", 37.5), raw("lon", 127.0)),
                     locator={"dataset": "sensor_gps", "multi_id": 0, "row_index": 0})
        for key in ("raw_latitude", "raw_longitude"):
            rule = selected(row, key)
            self.assertEqual(rule.operation, "coordinate")
            self.assertEqual(rule.parameters["source_unit"], "deg")
            self.assertEqual(rule.parameters["crs"], "GNSS_NATIVE_UNVERIFIED")
        confirmed = mapped("aircraft", "ffc_sensor_gps", "ulog_sample",
                           (raw("lat", 37.5, semantics={"source_unit": "deg", "crs": "EPSG:4326"}),),
                           locator={"dataset": "sensor_gps", "multi_id": 0, "row_index": 0})
        self.assertEqual(dict(selected(confirmed, "raw_latitude").parameters), {"source_unit": "deg", "crs": "EPSG:4326"})

    def test_altitude_and_local_z_have_separate_targets_without_first_sample_origin(self):
        gps = mapped("aircraft", "ffc_sensor_gps", "ulog_sample", (raw("height", 124.5),), locator={"dataset": "sensor_gps"})
        fusion = mapped("aircraft", "ffc_drone_fusion", "ulog_sample", (raw("position_x", 1.0), raw("position_y", 2.0),
                        raw("position_z", 3.0)), locator={"dataset": "drone_fusion"})
        height, local = selected(gps, "raw_altitude"), selected(fusion, "raw_position_z")
        self.assertEqual((height.column, height.operation), ("height_m", "height"))
        self.assertEqual((local.column, local.operation), ("position_z_m", "source_local"))
        self.assertNotIn("takeoff_height", height.parameters)
        self.assertNotIn("datum", height.parameters)
        for key in ("raw_position_x", "raw_position_y", "raw_position_z"):
            self.assertNotIn("origin", selected(fusion, key).parameters)
            self.assertNotIn("frame", selected(fusion, key).parameters)
        waypoint = mapped("aircraft", "waypoint", "waypoint", (raw("x", 1.0), raw("y", 2.0), raw("z", 3.0)))
        self.assertEqual(selected(waypoint, "raw_position_x").group, "waypoint")
        self.assertNotEqual(selected(waypoint, "raw_position_x").group, selected(fusion, "raw_position_x").group)

    def test_attitude_velocity_require_units_while_rc_preserves_native_channel_scales(self):
        fusion = mapped("aircraft", "ffc_drone_fusion", "ulog_sample", (raw("roll", 1.25), raw("velocity_x", 2.5)),
                        locator={"dataset": "drone_fusion"})
        self.assertEqual(selected(fusion, "roll").operation, "angle")
        self.assertEqual(selected(fusion, "velocity_x").operation, "speed")
        self.assertNotIn("source_unit", selected(fusion, "roll").parameters)
        self.assertNotIn("frame", selected(fusion, "velocity_x").parameters)
        rc = mapped("aircraft", "captain_rc_recv_info", "ulog_sample", (raw("raw_roll", 0.0), raw("convert_roll", 0.5),
                    raw("raw_pitch", 0.0), raw("convert_pitch", 0.5)), locator={"dataset": "RCRecvInfo"})
        raw_roll, converted_roll = selected(rc, "control_aileron", 0), selected(rc, "control_aileron", 1)
        self.assertEqual(raw_roll.operation, "native_control")
        self.assertEqual(dict(raw_roll.parameters), {"preservation": "native_control"})
        self.assertNotIn("scale", raw_roll.parameters)
        self.assertEqual(raw_roll.context["control_stage"], "raw")
        self.assertEqual(converted_roll.context["control_stage"], "converted")
        self.assertEqual(raw_roll.context["source_channel"], "raw_roll")
        self.assertEqual(converted_roll.context["source_channel"], "convert_roll")
        self.assertEqual(raw_roll.context["native_scale"], "source")
        self.assertEqual(raw_roll.group, selected(rc, "control_elevator", 0).group)
        self.assertEqual(converted_roll.group, selected(rc, "control_elevator", 1).group)
        self.assertNotEqual(raw_roll.group, converted_roll.group)
        self.assertEqual(raw_roll.context["event_role"], "control_input")

    def test_motor_channels_and_state_variants_remain_distinct_groups(self):
        motors = mapped("aircraft", "ffc_sensor_motor", "ulog_sample", (raw("motor_rpm_front_left", 0),
                        raw("motor_rpm_back_left", 1)), locator={"dataset": "sensor_motor"})
        first, second = selected(motors, "motor_rpm", 0), selected(motors, "motor_rpm", 1)
        self.assertEqual(first.operation, "json")
        self.assertEqual(dict(first.parameters), {"source_unit": "rpm", "structure_confirmed": True})
        self.assertEqual(first.context["source_channel"], "motor_rpm_front_left")
        self.assertNotEqual(first.group, second.group)
        states = mapped("aircraft", "captain_tracker_frame", "ulog_sample", (raw("tracking_valid", 0), raw("frame_state", 1)),
                        locator={"dataset": "TrackerFrame"})
        self.assertNotEqual(selected(states, "tracking_state", 0).group, selected(states, "tracking_state", 1).group)

    def test_stored_setting_and_capability_remain_separate_without_fabricated_control_event_role(self):
        setting = mapped("aircraft", "trajectory_settings", "config_property", (raw(FOLLOW_SETTING, False),))
        runtime = mapped("aircraft", "app_log", "aircraft_message",
                         (raw("heartbeat_info_response.can_dynamic_control.can_dynamic_control", False),),
                         structure={"wrapper": "[rpc]", "message_kind": "heartbeat_info_response"})
        first, second = selected(setting, "manual_control_enabled"), selected(runtime, "manual_control_enabled")
        self.assertEqual((first.operation, second.operation), ("boolean", "boolean"))
        self.assertNotEqual(first.group, second.group)
        self.assertIsNone(first.context["event_role"])
        self.assertIsNone(second.context["event_role"])

    def heartbeat_response(self, platform):
        body = "id:4 heartbeat_info_response{can_dynamic_control{can_dynamic_control:false}}"
        line = ("[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n" if platform == "aircraft" else
                f"12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {{{body}}}\n")
        row, = self.parse_logs(platform, (line,))
        return row

    def test_verified_heartbeat_rpc_capability_is_a_response_not_actual_control_input(self):
        for platform in ("aircraft", "ios"):
            with self.subTest(platform=platform):
                row = self.heartbeat_response(platform)
                before = deepcopy(row)
                rule = selected(row, "manual_control_enabled")
                self.assertEqual(rule.context["event_role"], "response")
                self.assertEqual(rule.context["capability_scope"], "runtime_capability")
                self.assertEqual(rule.context["rpc_message"], "heartbeat_info_response")
                self.assertEqual(rule.operation, "boolean")
                result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                    row, source_ref=source_scope(row))
                validate_normalized_record(result, row)
                record, = [item for item in result["normalization"]["records"]
                           if item["table"] == "control" and "manual_control_enabled" in item["values"]]
                self.assertEqual(record["values"]["event_role"], "response")
                self.assertEqual(record["values"]["manual_control_enabled"], 0)
                self.assertEqual(record["quality"]["manual_control_enabled"]["context"]["capability_scope"], "runtime_capability")
                self.assertIs(observation(row, "manual_control_enabled")["raw_value"], False)
                self.assertEqual(row, before)

    def test_heartbeat_capability_requires_exact_wrapper_direction_parent_support_and_byte_bounds(self):
        for platform in ("aircraft", "ios"):
            original = self.heartbeat_response(platform)
            for mutation in ("name", "direction", "parent", "support", "payload_outside_source", "payload_outside_record", "wrapper"):
                with self.subTest(platform=platform, mutation=mutation):
                    row = deepcopy(original)
                    fields = [part for section in ("fields", "captures", "auxiliary") for part in row["parsed_snapshot"][section]]
                    paths = {part["field_path"]: part for part in fields}
                    if mutation == "name":
                        paths["__parsed.rpc[0].message_name"]["value"] = "pre_heartbeat_info_response"
                    elif mutation == "direction":
                        paths["__parsed.rpc[0].direction"]["value"] = "request"
                    elif mutation == "parent":
                        paths["__parsed.rpc[0].parent_path"]["value"] = "not_the_response_parent"
                    elif mutation == "support":
                        paths["__parsed.rpc[0].support"]["value"] = "unsupported"
                    elif mutation == "payload_outside_source":
                        paths["__parsed.rpc[0].payload"]["locator"].update(byte_offset=0, byte_length=1)
                    elif mutation == "payload_outside_record":
                        paths["__parsed.rpc[0].payload"]["locator"].update(byte_offset=0, byte_length=100000)
                    else:
                        row["record_ref"]["structure"]["wrapper" if platform == "aircraft" else "message_kind"] = "request_wrapper"
                    rules = rules_for(row, observation(row, "manual_control_enabled"))
                    self.assertTrue(not rules or rules[0].context.get("event_role") is None)

    def test_android_and_notification_capabilities_do_not_gain_an_unobserved_rpc_response_role(self):
        from cerberus_engine.normalization.routing import CommonRecordRouter
        for platform, line in (("android", "2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.CanDynamicControl@a1 can_dynamic_control:false\n"),
                ("android", "2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.HeartBeatInfo@a1 can_dynamic_control{can_dynamic_control:false}\n"),
                ("ios", "12:00:00.123 INFO ble <H130PBEventPb 0xa>: {can_dynamic_control_event{can_dynamic_control:false}}\n")):
            row, = self.parse_logs(platform, (line,))
            self.assertIsNone(selected(row, "manual_control_enabled").context["event_role"])
            source = {"source_input_ref": uuid4().hex, "source_file_ref": uuid4().hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
                "profile_revision": row["profile_revision"], "snapshot_id": row["record_ref"]["snapshot_id"],
                "observation_id": None, "path": None}
            router = CommonRecordRouter(rules_for, run_id=uuid4(), version="capability-test")
            router.seal_evidence()
            routed = router.route(row, source_ref=source)
            controls = [item for item in routed.common_records if item["table"] == "control"]
            self.assertEqual(len(controls), 1)
            self.assertIsNone(controls[0]["values"]["event_role"])
            self.assertEqual(controls[0]["values"]["manual_control_enabled"], 0)
            self.assertFalse(routed.row["normalization"]["issues"])
        body = "id:4 heartbeat_info_response{can_dynamic_control{can_dynamic_control:false}}"
        android, = self.parse_logs("android", (
            f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.RpcResponse@a1 {body}\n",))
        self.assertFalse(any(item["common_field"] == "manual_control_enabled" for item in android["observations"]))

    def test_analytics_metadata_and_acquired_media_keep_their_original_roles(self):
        analytics = mapped("ios", "analytics", "analytics_row", (raw("ZZDataCache.type", 1),
                           raw("ZZDataCache.content.params.extra.latitude", 37.5), raw("ZZDataCache.content.params.extra.longitude", 127.0)))
        self.assertEqual(selected(analytics, "raw_latitude").group, "app_event")
        self.assertNotIn("crs", selected(analytics, "raw_latitude").parameters)
        acquired = mapped("ios", "acquired_media", "input_metadata", (raw("__parsed.acquired_media_name", "frame.jpg"),
                          raw("__parsed.acquired_media_path", "Library/LastFrame/frame.jpg"), raw("__parsed.acquired_media_type", "image/jpeg")),
                          structure={"media_role": "acquired_last_frame"})
        self.assertEqual(selected(acquired, "file_name").group, "acquired_preview_frame")
        stored = mapped("android", "stored_app", "app_metadata", (raw("app_identifier", "com.zerozerorobotics.hover"),
                        raw("version_name", "1.0"), raw("version_code", 0)))
        self.assertEqual(selected(stored, "app_version", 0).operation, "text")
        self.assertEqual(selected(stored, "app_version", 1).operation, "identifier")
        self.assertNotEqual(selected(stored, "app_version", 0).group, selected(stored, "app_version", 1).group)

    def parse_logs(self, platform, lines):
        registry = PluginRegistry()
        for specification in get_plugins():
            registry.register(specification)
        payload = "".join(lines).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.log"
            source_path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            member = TargetFile(uuid4(), uuid4(), "control_engine.log" if platform == "aircraft" else "Library/Caches/Logs/input.log",
                                "primary", True, source_path, digest, digest, source_platform=platform)
            if platform == "android":
                member = replace(member, logical_path="data/user/0/com.zerozerorobotics.hover/files/appLog/HoverX1/input.log")
            target = ParsingTarget(uuid4(), uuid4(), f"hover.x1_pro.{platform}.app_log", "1", "READY", (member,),
                                   manufacturer="Hover", device_model="Hover X1 Pro")
            result = ParserRunner(registry).run(target)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        mapper = RecordMapper(map_record, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="parser-test-1")
        rows = []
        for native in result.records:
            row = mapper.map(native, MappingSource("test/source", "a" * 64))
            _SOURCE_IDS[row["record_ref"]["record_id"]] = (native.input_source_id.hex, native.file_ref.hex)
            rows.append(row)
        for row in rows:
            validate_record(row)
        return rows

    def test_actual_mobile_samples_and_recording_epoch_proof_select_only_their_own_roles(self):
        body = "boot_timestamp:100 realtime_info{timestamp:1792387095000 position_e{type:POSITION_TYPE_GPS x:37.5 y:127.0} position_f{type:POSITION_TYPE_NED x:1 y:2 z:3} rc_cmd_raw{roll:0 pitch:1}}"
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                line = (f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.FlightRealtimeLog@a1 {body}\n"
                        if platform == "android" else f"12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {{{body}}}\n")
                parent, sample = self.parse_logs(platform, (line,))
                before = deepcopy(sample)
                for item in sample["observations"]:
                    self.assertEqual(len(rules_for(sample, item)), 1, item)
                self.assertEqual(selected(sample, "raw_sample_time").parameters["epoch"], "unix")
                self.assertEqual(selected(parent, "raw_boot_elapsed").parameters["source_unit"], "ms")
                self.assertEqual(selected(parent, "raw_boot_elapsed").parameters["origin"], "boot")
                self.assertEqual(selected(sample, "raw_position_x").parameters["frame"], "NED")
                self.assertNotIn("origin", selected(sample, "raw_position_x").parameters)
                self.assertEqual(sample, before)
                wrapper = "VideoRecording" if platform == "android" else "H130PBVideoRecording"
                recording = mapped(platform, "app_log", "android_message" if platform == "android" else "ios_message",
                                   (raw(wrapper + ".state", "RECORDING"), raw(wrapper + ".start_timestamp", 1792387095000)),
                                   structure={"message_kind": wrapper})
                rule = selected(recording, "media_starttime")
                self.assertEqual(dict(rule.parameters), {"source_unit": "ms", "epoch": "unix"})

    def test_native_ulog_controls_preserve_values_stages_and_float_types_without_scales(self):
        channels = (("raw_roll", -97.0), ("convert_roll", 2.9100000858306885),
                    ("raw_pitch", 100.0), ("convert_pitch", 3.0),
                    ("raw_thrust", -73.0), ("convert_thrust", -1.0950000286102295),
                    ("raw_yaw", -0.0), ("convert_yaw", 0.7382742762565613))
        row = mapped("aircraft", "captain_rc_recv_info", "ulog_sample",
                     (raw("timestamp", 1250000, kind="uint64"), *tuple(raw(name, value, kind="float32") for name, value in channels)),
                     locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 0})
        before = deepcopy(row)
        normalizer = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION)
        result = normalizer.normalize(row, source_ref=source_scope(row))
        validate_normalized_record(result, row)
        self.assertEqual(result["normalization"]["status"], "completed")
        controls = [item for item in result["normalization"]["records"] if item["table"] == "control"]
        self.assertEqual(len(controls), 2)
        expected = dict(channels)
        actual = {}
        for record in controls:
            self.assertEqual(record["values"]["event_role"], "control_input")
            for column, quality in record["quality"].items():
                channel = quality["context"]["source_channel"]
                actual[channel] = record["values"][column]
                self.assertIs(type(actual[channel]), float)
                self.assertEqual(quality["context"]["control_stage"], "converted" if channel.startswith("convert_") else "raw")
                self.assertEqual(quality["context"]["native_scale"], "source")
                self.assertEqual(quality["context"]["source_path"], channel)
                self.assertFalse({"scale", "range", "neutral", "axis_definition", "source_unit"} & quality["context"].keys())
        self.assertEqual(actual, expected)
        self.assertEqual(row, before)

    def test_aggregate_captain_native_control_uses_actual_dataset_without_changing_profile(self):
        row = mapped("aircraft", "captain_ulog", "ulog_sample", (raw("raw_roll", -97.0), raw("convert_roll", 2.91)),
                     locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 0})
        self.assertEqual(row["profile_id"], "hover.x1_pro.aircraft.captain_ulog")
        for index in (0, 1):
            rule = selected(row, "control_aileron", index)
            self.assertEqual(rule.operation, "native_control")
            self.assertEqual(rule.context["control_stage"], "converted" if index else "raw")
        wrong = deepcopy(row)
        wrong["record_ref"]["locator"]["dataset"] = "TrackerFrame"
        self.assertEqual(rules_for(wrong, observation(wrong, "control_aileron")), ())

    def test_actual_mobile_raw_controls_use_only_exact_registered_paths_and_native_values(self):
        body = "realtime_info{rc_cmd_raw{roll:-97 pitch:100 thrust:-73 yaw:-94}}"
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                line = (f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.FlightRealtimeLog@a1 {body}\n"
                        if platform == "android" else f"12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {{{body}}}\n")
                parent, sample = self.parse_logs(platform, (line,))
                raw_observations = {item["common_field"]: item for item in sample["observations"]}
                normalizer = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION)
                result = normalizer.normalize(sample, source_ref=source_scope(sample))
                validate_normalized_record(result, sample)
                controls = [item for item in result["normalization"]["records"] if item["table"] == "control"]
                self.assertEqual(len(controls), 1)
                self.assertEqual(result["normalization"]["status"], "completed")
                values = controls[0]["values"]
                for key in ("control_aileron", "control_elevator", "control_throttle", "control_rudder"):
                    self.assertEqual(values[key], raw_observations[key]["raw_value"])
                    self.assertIs(type(raw_observations[key]["raw_value"]), float if platform == "android" else int)
                    rule = selected(sample, key)
                    self.assertEqual(rule.operation, "native_control")
                    self.assertEqual(dict(rule.parameters), {"preservation": "native_control"})
                    self.assertEqual(rule.context["control_stage"], "raw")
                    self.assertEqual(rule.context["source_path"], raw_observations[key]["source_fields"][0]["field_path"])

    def test_native_control_cannot_be_selected_for_foreign_profiles_or_channel_aliases(self):
        row = mapped("aircraft", "captain_rc_recv_info", "ulog_sample", (raw("raw_roll", 0.0),),
                     locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 0})
        item = observation(row, "control_aileron")
        for mutation in ("profile_id", "profile_revision", "dataset", "source_path"):
            with self.subTest(mutation=mutation):
                changed, altered = deepcopy(row), deepcopy(item)
                if mutation == "source_path":
                    altered["source_fields"][0]["field_path"] = "raw_roll_angle"
                elif mutation == "dataset":
                    changed["record_ref"]["locator"]["dataset"] = "drone_fusion"
                else:
                    changed[mutation] = "2" if mutation == "profile_revision" else "other.x1_pro.aircraft.captain_rc_recv_info"
                self.assertEqual(rules_for(changed, altered), ())

    def test_native_control_rejects_boolean_strings_and_inexact_real_inputs(self):
        for value in (True, "1.0", 2**53 + 1):
            with self.subTest(value=value):
                row = mapped("aircraft", "captain_rc_recv_info", "ulog_sample", (raw("raw_roll", value),),
                             locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 0})
                result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                    row, source_ref=source_scope(row))
                validate_normalized_record(result, row)
                self.assertEqual({item["code"] for item in result["normalization"]["issues"]}, {"NORMALIZATION_VALUE_INVALID"})
                for record in result["normalization"]["records"]:
                    self.assertIsNone(record["values"]["control_aileron"])

    def test_boot_origin_is_known_without_inventing_the_mobile_clock_unit(self):
        for platform in ("android", "ios"):
            wrapper = "FlightRealtimeLog" if platform == "android" else "H130PBFlightRealtimeLog"
            recording = "VideoRecording" if platform == "android" else "H130PBVideoRecording"
            for message, kind, path in ((wrapper, "realtime_packet", wrapper + ".boot_timestamp"),
                    (recording, "android_message" if platform == "android" else "ios_message", recording + ".system_boot_time_ms")):
                row = mapped(platform, "app_log", kind, (raw(path, 1000),), structure={"message_kind": message})
                rule = selected(row, "raw_boot_elapsed")
                confirmed = path.endswith(".boot_timestamp")
                self.assertEqual(dict(rule.parameters), {"source_unit": "ms", "origin": "boot"} if confirmed else {})
                result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                    row, source_ref=source_scope(row))
                self.assertEqual({item["code"] for item in result["normalization"]["issues"]}, set() if confirmed else {"NORMALIZATION_TIME_BASIS_UNCONFIRMED"})

    def test_recording_counter_is_preserved_without_a_producer_clock_definition(self):
        for value, seconds in ((52354, 52.354), (0, 0.0)):
            row = mapped("android", "app_log", "android_message",
                         (raw("VideoRecording.system_boot_time_ms", value),),
                         structure={"message_kind": "VideoRecording"})
            before = deepcopy(row)
            result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                row, source_ref=source_scope(row))
            values = [item["values"] for item in result["normalization"]["records"]]
            self.assertTrue(any("boot_elapsed_s" in item and item["boot_elapsed_s"] is None for item in values))
            self.assertEqual({i["code"] for i in result["normalization"]["issues"]}, {"NORMALIZATION_TIME_BASIS_UNCONFIRMED"})
            self.assertEqual(row, before)

    def test_sidecar_ascii_padding_is_lexical_only_and_never_supplies_a_timezone(self):
        row = mapped("aircraft", "video_sidecar", "sidecar_property",
                     (raw("StartSystime", " \t2026-10-19 14:32:10.123\t "),))
        before = deepcopy(row)
        rule = selected(row, "media_starttime")
        self.assertEqual(dict(rule.parameters), {"source_unit": "calendar", "allow_ascii_padding": True})
        result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
            row, source_ref=source_scope(row))
        self.assertEqual({item["code"] for item in result["normalization"]["issues"]}, {"NORMALIZATION_TIME_BASIS_UNCONFIRMED"})
        self.assertEqual(row, before)

    def test_actual_supported_and_additional_rpcs_preserve_group_direction_and_payload_contract(self):
        messages = (("RpcRequest", 'id:7 set_time_utc_request{time_utc:0 time_zone:0 time_zone_str:""}'),
                    ("RpcRequest", "id:8 future_request{value:0}"), ("RpcResponse", "id:8 future_response:false"))
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform):
                lines = []
                for name, body in messages:
                    if platform == "aircraft":
                        lines.append("[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n")
                    elif platform == "android":
                        lines.append(f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.{name}@a1 {body}\n")
                    else:
                        lines.append(f"12:00:00.123 INFO ble <H130PB{name} 0xa>: {{{body}}}\n")
                first, extra, response = self.parse_logs(platform, lines)
                for row in (first, extra, response):
                    for item in row["observations"]:
                        self.assertEqual(len(rules_for(row, item)), 1, item)
                command, parameter = selected(extra, "request_command"), selected(extra, "request_parameters")
                self.assertEqual(command.group, parameter.group)
                self.assertEqual(parameter.operation, "json")
                self.assertEqual(parameter.context["event_role"], "request")
                result = selected(response, "request_result")
                self.assertEqual(result.operation, "scalar_result_text")
                self.assertEqual(dict(result.parameters), {"representation": "literal_scalar"})
                self.assertEqual(result.context["event_role"], "response")
                self.assertNotEqual(command.group, result.group)
                self.assertIs(observation(response, "request_result")["raw_value"], False)

    def test_boolean_and_integer_rpc_results_use_literal_text_without_success_labels(self):
        cases = (("false", "0", bool), ("true", "1", bool), ("0", "0", int),
                 ("-1", "-1", int), (str(2**80), str(2**80), int))
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform):
                lines = []
                for literal, expected, original_type in cases:
                    body = "id:1 future_response:" + literal
                    if platform == "aircraft":
                        lines.append("[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n")
                    elif platform == "android":
                        lines.append(f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.RpcResponse@a1 {body}\n")
                    else:
                        lines.append(f"12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {{{body}}}\n")
                rows = self.parse_logs(platform, lines)
                for row, (_, expected, original_type) in zip(rows, cases, strict=True):
                    before = deepcopy(row)
                    item = observation(row, "request_result")
                    rule = selected(row, "request_result")
                    self.assertEqual(rule.operation, "scalar_result_text")
                    self.assertEqual(dict(rule.parameters), {"representation": "literal_scalar"})
                    if expected == str(2**80):
                        self.assertEqual(item["raw_value_encoding"], "int_decimal")
                        self.assertEqual(item["raw_value"], str(2**80))
                    else:
                        self.assertIs(type(item["raw_value"]), original_type)
                    result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                        row, source_ref=source_scope(row))
                    validate_normalized_record(result, row)
                    record, = [item for item in result["normalization"]["records"] if item["table"] == "control"]
                    self.assertEqual(result["normalization"]["status"], "completed" if platform == "aircraft" else "partial")
                    self.assertEqual(record["values"]["request_result"], expected)
                    self.assertEqual(record["values"]["event_role"], "response")
                    quality = record["quality"]["request_result"]
                    self.assertEqual(quality["status"], "preserved")
                    self.assertEqual(quality["context"]["scalar_representation"], "literal_scalar")
                    self.assertEqual(quality["source_refs"][0]["observation_id"], item["observation_id"])
                    self.assertEqual(row, before)

    def test_strings_compounds_and_floats_use_only_their_approved_result_rules(self):
        cases = (("\"42\"", "text", "42"), ("{}", "compound_result_text", None),
                 ("{value:1}", "compound_result_text", None), ("[1,2]", "compound_result_text", None), ("1.5", "text", None))
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform):
                lines = []
                for literal, operation, expected in cases:
                    body = "id:1 future_response:" + literal
                    if platform == "aircraft":
                        lines.append("[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n")
                    elif platform == "android":
                        lines.append(f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.RpcResponse@a1 {body}\n")
                    else:
                        lines.append(f"12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {{{body}}}\n")
                for row, (_, operation, expected) in zip(self.parse_logs(platform, lines), cases, strict=True):
                    self.assertEqual(selected(row, "request_result").operation, operation)
                    result = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
                        row, source_ref=source_scope(row))
                    validate_normalized_record(result, row)
                    record, = [item for item in result["normalization"]["records"] if item["table"] == "control"]
                    if operation == "compound_result_text":
                        from cerberus_engine.normalization.response import compound_response
                        expected, _ = compound_response(observation(row, "request_result"))
                    self.assertEqual(record["values"]["request_result"], expected)
                    if expected is None:
                        self.assertEqual(result["normalization"]["status"], "partial")
                        self.assertEqual({issue["code"] for issue in result["normalization"]["issues"]}, {"NORMALIZATION_VALUE_INVALID"} if platform == "aircraft" else {"NORMALIZATION_VALUE_INVALID", "NORMALIZATION_TIME_BASIS_UNCONFIRMED"})
                    else:
                        self.assertEqual(result["normalization"]["status"], "completed" if platform == "aircraft" else "partial")
                        self.assertNotIn("scalar_representation", record["quality"]["request_result"]["context"])

    def test_scalar_result_selection_requires_the_actual_integer_or_boolean_source_representation(self):
        row, = self.parse_logs("ios", ("12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {id:1 future_response:false}\n",))
        original = observation(row, "request_result")
        for change in ("value", "type", "encoding"):
            altered = deepcopy(original)
            if change == "value":
                altered["raw_value"] = True
            elif change == "type":
                altered["raw_type"] = "int"
            else:
                altered["raw_value_encoding"] = "int_decimal"
            rules = rules_for(row, altered)
            self.assertEqual(len(rules), 1)
            self.assertEqual(rules[0].operation, "text")

    def test_mixed_rpc_descriptors_use_original_indices_when_android_additional_indices_restart(self):
        body = "id:7 start_recording_sync_request{} future_request{}"
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform):
                if platform == "aircraft":
                    line = "[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + body + "}\n"
                elif platform == "android":
                    line = f"2026-10-30 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.RpcRequest@a1 {body}\n"
                else:
                    line = f"12:00:00.123 INFO ble <H130PBRpcRequest 0xa>: {{{body}}}\n"
                row, = self.parse_logs(platform, (line,))
                first, second = selected(row, "request_command", 0), selected(row, "request_command", 1)
                self.assertEqual(first.group, "rpc.request.0")
                self.assertEqual(second.group, "rpc.request.1")
                self.assertEqual(selected(row, "request_parameters", 0).group, first.group)
                self.assertEqual(selected(row, "request_parameters", 1).group, second.group)

    def test_actual_published_warning_uses_its_event_source_and_json_contract(self):
        line = ("[1.0 2026-10-19 14:32:10] [I|Exception]: PublishToModules: "
                "{module_id:0 events{events{id:EVENT_ID_FORCE_LAND_STORAGE_FULL} events{id:EVENT_ID_HEARTBEAT}}}\n")
        row, = self.parse_logs("aircraft", (line,))
        rule = selected(row, "warning_event")
        self.assertEqual((rule.table, rule.column, rule.operation), ("behavior", "warning_events_json", "json"))
        self.assertEqual(rule.group, "published_warning.0")
        altered = deepcopy(observation(row, "warning_event"))
        altered["context_refs"] = []
        self.assertEqual(rules_for(row, altered), ())

    def test_foreign_profiles_kinds_roles_fields_and_unregistered_ground_are_rejected(self):
        good = mapped("aircraft", "serial", "key_value", (raw("hover", "SN0"),))
        item = observation(good, "aircraft_sn")
        for mutation in ("profile_id", "profile_revision", "platform", "record_kind", "field_path", "role", "common_field"):
            with self.subTest(mutation=mutation):
                row, altered = deepcopy(good), deepcopy(item)
                if mutation == "record_kind":
                    row["record_ref"][mutation] = "waypoint"
                elif mutation == "field_path":
                    altered["source_fields"][0][mutation] = "board"
                elif mutation == "role":
                    altered[mutation] = "aircraft_sample.aircraft_sn"
                elif mutation == "common_field":
                    altered[mutation] = "on_ground"
                else:
                    row[mutation] = {"profile_id": "other.x1_pro.aircraft.serial", "profile_revision": "2", "platform": "ios"}[mutation]
                self.assertEqual(rules_for(row, altered), ())

    def test_common_normalizer_smoke_preserves_input_and_reports_missing_basis(self):
        normalizer = Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION)
        source = {"source_input_ref": uuid4().hex, "source_file_ref": uuid4().hex}
        def scope(row):
            return {**source, "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
                "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        rc = mapped("aircraft", "captain_rc_recv_info", "ulog_sample", (raw("timestamp", 1250000, kind="uint64"),),
                    locator={"dataset": "RCRecvInfo", "multi_id": 0, "row_index": 0})
        before = deepcopy(rc)
        self.assertEqual(len(rules_for(freeze(rc), freeze(observation(rc, "raw_boot_elapsed")))), 1)
        result = normalizer.normalize(rc, source_ref=scope(rc))
        validate_normalized_record(result, rc)
        self.assertEqual(result["normalization"]["records"][0]["values"]["boot_elapsed_s"], 1.25)
        self.assertEqual(result["normalization"]["records"][0]["quality"]["boot_elapsed_s"]["time_basis"], "relative")
        self.assertNotIn("sample_time_utc_s", result["normalization"]["records"][0]["values"])
        self.assertEqual(rc, before)
        gps = mapped("aircraft", "ffc_sensor_gps", "ulog_sample", (raw("lat", 37.5), raw("lon", 127.0)),
                     locator={"dataset": "sensor_gps", "multi_id": 0, "row_index": 0})
        result = normalizer.normalize(gps, source_ref=scope(gps))
        validate_normalized_record(result, gps)
        self.assertEqual(result["normalization"]["status"], "completed")
        self.assertEqual(result["normalization"]["records"][0]["values"], {"latitude_deg": 37.5, "longitude_deg": 127.0})


if __name__ == "__main__":
    unittest.main()
