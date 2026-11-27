"""Exercise mobile mapping against immutable records from the common runner."""

from dataclasses import replace
from contextlib import closing
import hashlib
import json
from pathlib import Path
import plistlib
import sqlite3
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.parsing.models import MISSING, ParsedField, ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping_mobile import ANDROID_DISPOSITIONS, IOS_DISPOSITIONS, map_mobile
from plugins.hover_x1_pro.plugin import get_plugins


PACKAGE = "com.zerozerorobotics.hover"
_MOBILE_KEYS = {
    "aircraft_sn", "device_model", "app_id", "app_version", "account_email", "raw_sample_time",
    "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed", "raw_latitude", "raw_longitude",
    "raw_altitude", "raw_position_x", "raw_position_y", "raw_position_z", "raw_position_status",
    "raw_satellite_count", "flight_mode", "flight_state", "flight_substate", "flight_task", "motor_state",
    "roll", "pitch", "yaw", "heading", "horizontal_speed", "vertical_speed", "velocity_x", "velocity_y",
    "velocity_z", "motor_rpm", "tracking_state", "target_detection_state", "target_bbox", "warning_event",
    "request_command", "request_parameters", "request_result", "command_state", "flight_action", "control_source",
    "control_aileron", "control_elevator", "control_throttle", "control_rudder", "manual_control_enabled",
    "gesture_control_available", "media_id", "file_name", "file_path", "media_type", "media_starttime", "media_endtime",
}


def android(name, body, module="CUSTOM"):
    return f"2026-10-30 12:00:00.123 child DEBUG {module} # cn.zerozero.proto.h130.{name}@a1 {body}\n"


def ios(name, body):
    return f"12:00:00.123 INFO ble <H130PB{name} 0xa>: {{{body}}}\n"


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def mmkv(entries):
    data = b"\x01"
    for key, value in entries:
        key, value = key.encode(), value.encode()
        inner = varint(len(value)) + value
        data += varint(len(key)) + key + varint(len(inner)) + inner
    return struct.pack("<I", len(data)) + data


class HoverMobileMappingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        registry = PluginRegistry()
        for profile in get_plugins():
            registry.register(profile)
        self.runner = ParserRunner(registry)
        self.sources = {}

    def parse(self, platform, profile, content, *, logical_path=None, companions=()):
        logical_path = logical_path or (f"data/user/0/{PACKAGE}/files/appLog/HoverX1/input.log" if platform == "android"
                                        else "Library/Caches/Logs/input.log")
        if isinstance(content, str):
            content = content.encode()
        input_id = uuid4()
        files = []
        for role, logical, data in (("primary", logical_path, content), *companions):
            path = self.folder / (uuid4().hex + ".bin")
            path.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            files.append(TargetFile(uuid4(), input_id, logical, role, True, path, digest, digest,
                                    source_platform=platform))
            self.sources[files[-1].file_entry_id] = MappingSource(logical, digest)
        target = ParsingTarget(uuid4(), uuid4(), f"hover.x1_pro.{platform}.{profile}", "1", "READY", tuple(files),
                               manufacturer="Hover", device_model="Hover X1 Pro")
        result = self.runner.run(target)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        return result.records

    def log(self, platform, name, body):
        return self.parse(platform, "app_log", android(name, body) if platform == "android" else ios(name, body))

    @staticmethod
    def observations(record, key=None):
        result = map_mobile(record)
        return tuple(item for item in result.observations if key is None or item.common_field == key)

    def test_catalog_explicitly_accounts_for_all_actual_54_keys(self):
        self.assertEqual(len(_MOBILE_KEYS), 54)
        for dispositions in (ANDROID_DISPOSITIONS, IOS_DISPOSITIONS):
            self.assertEqual(set(dispositions), _MOBILE_KEYS)
            self.assertTrue(all(dispositions.values()))
            for unsupported in ("raw_flight_elapsed", "motor_state", "target_bbox", "media_endtime"):
                self.assertIn("MAPPING_NO_RULE", dispositions[unsupported])

    def test_sample_fields_preserve_values_and_types_and_never_copy_packet_values(self):
        body = ("timestamp:1792387095000 boot_timestamp:100 flight_mode{type:FLIGHT_MODE_HOVER} captain_info{idle{}} "
                "realtime_info{timestamp:102 position_e{type:POSITION_TYPE_GPS x:37.5 y:127.5 z:-0.0} "
                "position_f{type:POSITION_TYPE_NED x:0 y:2 z:3} gps_status:FC_GPS_GOOD roll:1 pitch:2 yaw:3 "
                "heading:0 horizontal_vel:0 vertical_vel:-0.0 velocity_x:1 velocity_y:2 velocity_z:3 "
                "motors_rpm:0 motors_rpm:2 rc_cmd_raw{control_source_type:SOURCE_MANUAL roll:0 pitch:2 thrust:3 yaw:4}} "
                "realtime_info{motors_rpm:[]}")
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                parent, first, second = self.log(platform, "FlightRealtimeLog", body)
                before = first.to_dict()
                observed = self.observations(first)
                self.assertEqual(first.to_dict(), before)
                self.assertEqual(len(self.observations(first, "motor_rpm")), 2)
                self.assertEqual([item.source.value for item in self.observations(first, "motor_rpm")], [0, 2])
                self.assertEqual(self.observations(second, "motor_rpm")[0].source.value, ())
                self.assertFalse(self.observations(second, "raw_sample_time"))
                self.assertFalse(self.observations(first, "raw_boot_elapsed"))
                self.assertFalse(self.observations(first, "flight_mode"))
                self.assertFalse(self.observations(first, "flight_state"))
                self.assertEqual(self.observations(parent, "raw_boot_elapsed")[0].source.value, 100)
                self.assertEqual(self.observations(parent, "flight_state")[0].source.value, "idle")
                for observation in observed:
                    self.assertIn(observation.source, first.fields)
                    self.assertIs(observation.source.value, next(item.value for item in first.fields
                        if item.field_id == observation.source.field_id))
                control = self.observations(first, "control_aileron")[0]
                self.assertIs(type(control.source.value), float if platform == "android" else int)
                self.assertEqual(control.source_semantics["control_channel"], "raw")
                self.assertTrue(all(item.context_fields[0].value == "POSITION_TYPE_GPS"
                    for item in self.observations(first, "raw_latitude")))

    def test_position_conditions_are_local_and_ambiguous_conditions_are_held(self):
        body = ("realtime_info{position_e{x:1} position_f{type:POSITION_TYPE_GPS x:2}} "
                "realtime_info{position_e{type:POSITION_TYPE_GPS x:3}}")
        for platform in ("android", "ios"):
            parent, first, second = self.log(platform, "FlightRealtimeLog", body)
            result = map_mobile(first)
            self.assertFalse(any(item.common_field in {"raw_latitude", "raw_position_x"} for item in result.observations))
            self.assertEqual({issue.code for issue in result.issues},
                             {"MAPPING_ON_HOLD", "MAPPING_CONDITION_NOT_MET"}
                             | ({"MAPPING_SOURCE_MISSING"} if platform == "android" else set()))
            self.assertEqual(self.observations(second, "raw_latitude")[0].source.value, 3.0 if platform == "android" else 3)
            type_field = next(item for item in second.fields if item.field_path.endswith("position_e.type"))
            duplicate = replace(type_field, occurrence=1, field_id=uuid4())
            self.assertFalse(self.observations(replace(second, fields=second.fields + (duplicate,)), "raw_latitude"))

    def test_state_selection_and_independent_substate_do_not_pick_the_first_branch(self):
        for platform in ("android", "ios"):
            record, = self.log(platform, "CaptainInfo", "idle{} flying_traj{substate:S1 task:T1}")
            result = map_mobile(record)
            self.assertFalse(self.observations(record, "flight_state"))
            self.assertEqual(self.observations(record, "flight_substate")[0].source.value, "S1")
            self.assertEqual(self.observations(record, "flight_task")[0].source.value, "T1")
            self.assertTrue(any(item.common_field == "flight_state" and item.code == "MAPPING_ON_HOLD"
                                for item in result.issues))

    def test_supported_and_additional_rpc_keep_complete_payloads_ids_and_false_responses(self):
        for platform in ("android", "ios"):
            request, = self.log(platform, "RpcRequest", "id:7 start_recording_sync_request{}")
            result = map_mobile(request)
            command = self.observations(request, "request_command")
            payload = self.observations(request, "request_parameters")
            self.assertEqual(len(command), 1)
            self.assertEqual(command[0].source.value, "start_recording_sync_request")
            self.assertEqual(dict(payload[0].source.value), {})
            self.assertIn(7, [item.value for item in command[0].context_fields])
            self.assertEqual(command[0].source_semantics["rpc_direction"], "request")
            extra, = self.log(platform, "RpcRequest", "id:8 future_request{value:0 inner{}}")
            self.assertEqual(len(self.observations(extra, "request_command")), 1)
            self.assertEqual(self.observations(extra, "request_command")[0].source.value, "future_request")
            self.assertEqual(self.observations(extra, "request_parameters")[0].source.value["value"], 0)
            response, = self.log(platform, "RpcResponse", "id:8 future_response:false")
            self.assertFalse(self.observations(response, "request_command"))
            self.assertIs(self.observations(response, "request_result")[0].source.value, False)
            mismatch, = self.log(platform, "RpcRequest", "id:9 future_response{}")
            self.assertFalse(self.observations(mismatch, "request_command"))
            self.assertFalse(self.observations(mismatch, "request_result"))

    def test_mixed_and_repeated_rpc_entries_use_original_locations_not_helper_indices(self):
        for platform in ("android", "ios"):
            record, = self.log(platform, "RpcRequest", "id:7 start_recording_sync_request{} "
                               "future_request{v:1} future_request{v:2}")
            commands = self.observations(record, "request_command")
            payloads = self.observations(record, "request_parameters")
            self.assertEqual([item.source.value for item in commands],
                             ["start_recording_sync_request", "future_request", "future_request"])
            self.assertEqual([item.source.value["v"] for item in payloads if "v" in item.source.value], [1, 2])
            self.assertNotEqual(commands[1].source.locator, commands[2].source.locator)

    def test_duplicate_supported_payload_blocks_only_its_group_and_retains_command(self):
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                record, = self.log(platform, "RpcRequest", "id:7 set_time_utc_request{"
                    "time_utc:1 time_utc:2 time_zone:0 time_zone_str:\"UTC\"}")
                result = map_mobile(record)
                self.assertEqual(len(self.observations(record, "request_command")), 1)
                self.assertFalse(self.observations(record, "request_parameters"))
                issue, = (item for item in result.issues if item.common_field == "request_parameters")
                self.assertEqual((issue.code, issue.severity), ("MAPPING_CONDITION_NOT_MET", "warning"))
                self.assertEqual(len(issue.sources), 2)
                self.assertEqual({item.value for item in issue.sources}, {1, 2})
                self.assertTrue(all(any(source is original for original in record.fields) for source in issue.sources))
                mapper = RecordMapper(map_mobile, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="test")
                row = mapper.map(record, self.sources[record.file_ref])
                validate_record(row)
                self.assertEqual(row["mapping_status"], "partial")
                self.assertFalse(any(item["common_field"] == "request_parameters" for item in row["observations"]))

    def test_repeated_supported_payloads_stay_separate_and_only_bad_group_is_withheld(self):
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                record, = self.log(platform, "RpcRequest", "id:7 "
                    "set_time_utc_request{time_utc:1 time_zone:0} "
                    "set_time_utc_request{time_utc:2 time_zone:3 time_zone:4}")
                commands = self.observations(record, "request_command")
                parameters = self.observations(record, "request_parameters")
                self.assertEqual(len(commands), 2)
                self.assertEqual([item.source.value for item in parameters], [1, 0])
                self.assertTrue(all(commands[0].source in item.context_fields for item in parameters))
                issues = [item for item in map_mobile(record).issues if item.code == "MAPPING_CONDITION_NOT_MET"]
                self.assertEqual(len(issues), 1)
                self.assertEqual({item.value for item in issues[0].sources}, {3, 4})

    def test_recording_parents_separate_ids_names_and_valid_starts_without_backfill(self):
        for platform in ("android", "ios"):
            record, = self.log(platform, "VideoRecording", 'file_name:"media-1" video_file_name:"clip.mp4" '
                               'start_timestamp:1792387095955 system_boot_time_ms:100 state:RECORDING')
            self.assertEqual(self.observations(record, "media_id")[0].source.value, "media-1")
            self.assertEqual(self.observations(record, "file_name")[0].source.value, "clip.mp4")
            self.assertEqual(self.observations(record, "media_starttime")[0].source.value, 1792387095955)
            self.assertEqual(self.observations(record, "raw_boot_elapsed")[0].source.value, 100)
            done, = self.log(platform, "VideoRecording", "start_timestamp:1792387095955 state:RECORDING_DONE")
            self.assertFalse(self.observations(done, "media_starttime"))
            self.assertFalse(self.observations(done, "media_endtime"))
            self.assertFalse(self.observations(done, "media_id"))
            zero, = self.log(platform, "VideoRecording", "start_timestamp:0 state:RECORDING")
            self.assertFalse(self.observations(zero, "media_starttime"))

    def test_android_metadata_roles_and_build_code_remain_distinct(self):
        payload = json.dumps({"app_identifier": PACKAGE, "version_name": "3.9.1", "version_code": "1100"})
        stored, = self.parse("android", "stored_app", payload)
        self.assertEqual(len(self.observations(stored, "app_id")), 2)
        versions = self.observations(stored, "app_version")
        self.assertEqual({item.source.value for item in versions}, {"3.9.1", "1100"})
        self.assertEqual(next(item.role for item in versions if item.source.value == "1100"), "stored_app_build_code.app_version")
        self.assertEqual(next(item.source.data_type for item in versions if item.source.value == "1100"), "string")
        body = '2026-10-30 12:00:00.1 child DEBUG CUSTOM BaseApplication {"phoneModel":"Phone","versionName":"1.0"}\n'
        logged = self.parse("android", "app_log", body)
        metadata = next(item for item in logged if item.record_kind == "app_metadata")
        self.assertEqual(self.observations(metadata, "device_model")[0].source.value, "Phone")
        self.assertEqual(self.observations(metadata, "app_version")[0].source.value, "1.0")
        device_path = f"data/user/0/{PACKAGE}/files/.com.google.firebase.crashlytics.files.v2:com.zerozerorobotics.hover/open-sessions/session/native/device.json"
        device, = self.parse("android", "stored_device", json.dumps({"build_model": "CrashPhone"}),
            logical_path=device_path, companions=(("session_app", device_path.replace("device.json", "app.json"),
                json.dumps({"app_identifier": PACKAGE}).encode()),))
        observation, = self.observations(device, "device_model")
        self.assertEqual(observation.source.value, "CrashPhone")
        self.assertEqual(observation.source_semantics["record_role"], "stored_crash_session_device")
        no_proof = replace(device, context={"record_role": "stored_crash_session_device"})
        self.assertFalse(self.observations(no_proof, "device_model"))

    def test_mmkv_maps_only_embedded_email_not_login_account_text(self):
        entries = (("KEY_LATEST_LOGIN_ACCOUNT", "account-text"),
                   ("KEY_LOGIN_INFO", json.dumps({"userInfo": {"email": "user@example.test"}})))
        first, second = self.parse("android", "mmkv_account", mmkv(entries))
        self.assertFalse(self.observations(first, "account_email"))
        self.assertEqual(self.observations(second, "account_email")[0].source.value, "user@example.test")
        self.assertNotIn("KEY_LOGIN_INFO", {item.field_path for item in second.fields})

    def test_ios_headers_preferences_and_container_identifier_have_separate_roles(self):
        headers = self.parse("ios", "app_log", "设备型号: iPhone\napp版本: 3.9.1\n包名: Hover\n")
        model, version, display = headers
        self.assertEqual(self.observations(model, "device_model")[0].source.value, "iPhone")
        self.assertEqual(self.observations(version, "app_version")[0].source.value, "3.9.1")
        self.assertFalse(self.observations(display, "app_id"))
        preferences = self.parse("ios", "preferences", plistlib.dumps({"UserInfoModel": b'{"email":"a@example.test"}',
                                                                      "loginAccount": "other-account"}))
        emails = [item for record in preferences for item in self.observations(record, "account_email")]
        self.assertEqual([item.source.value for item in emails], ["a@example.test"])
        container, = self.parse("ios", "container_metadata", plistlib.dumps({"MCMMetadataIdentifier": PACKAGE}))
        self.assertEqual(self.observations(container, "app_id")[0].source.value, PACKAGE)

    def test_analytics_type_controls_sources_and_location_is_an_app_event(self):
        path = self.folder / "analytics.db"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE ZZDataCache(id INTEGER PRIMARY KEY, timeStamp REAL, content TEXT, type INTEGER)")
            connection.executemany("INSERT INTO ZZDataCache VALUES(?,?,?,?)", (
                (1, 1.0, json.dumps({"attributes": {"sn": "type0"}, "properties": {"app_version": "v0"}}), 0),
                (2, 2.0, json.dumps({"params": {"extra": {"sn": "type1", "email": "b@example.test",
                    "latitude": "37.1", "longitude": 127.1}}}), 1),
                (3, 3.0, "{}", 9),
            ))
        records = self.parse("ios", "analytics", path.read_bytes())
        first, second, unknown = records
        self.assertEqual(self.observations(first, "aircraft_sn")[0].source.value, "type0")
        self.assertEqual(self.observations(first, "app_version")[0].source.value, "v0")
        self.assertFalse(self.observations(first, "raw_latitude"))
        latitude, = self.observations(second, "raw_latitude")
        self.assertEqual(latitude.source.value, "37.1")
        self.assertEqual(latitude.role, "app_event.raw_latitude")
        self.assertEqual(latitude.source_semantics["position_scope"], "app_event")
        self.assertEqual(latitude.context_fields[0].value, 1)
        self.assertFalse(self.observations(second, "raw_sample_time"))
        self.assertFalse(map_mobile(unknown).observations)
        self.assertEqual(map_mobile(unknown).issues[0].code, "MAPPING_NO_RULE")

    def test_acquired_media_has_no_manufactured_id_or_capture_time(self):
        for platform, path in (("android", f"data/user/0/{PACKAGE}/cache/thumb/HOVER_thumb.jpg"),
                               ("ios", "Library/LastFrame/frame.jpg")):
            record, = self.parse(platform, "acquired_media", b"\xff\xd8\xff\x00", logical_path=path)
            result = map_mobile(record)
            self.assertEqual({item.common_field for item in result.observations}, {"file_name", "file_path", "media_type"})
            self.assertEqual(self.observations(record, "file_path")[0].source.value, path)
            self.assertEqual(self.observations(record, "media_type")[0].source.value, "image/jpeg")
            self.assertTrue(all(item.role.startswith("acquired_") for item in result.observations))

    def test_null_missing_and_unreadable_fields_never_replace_independent_values(self):
        record, = self.log("ios", "FlightRealtimeLog", "boot_timestamp:1 flight_mode{type:MODE}")
        boot = next(item for item in record.fields if item.field_path.endswith("boot_timestamp"))
        mode = next(item for item in record.fields if item.field_path.endswith("flight_mode.type"))
        explicit = replace(boot, value=None, value_state="null")
        missing = replace(boot, value=MISSING, value_state="absent")
        error = replace(boot, value=MISSING, value_state="unreadable",
                        diagnostic=Diagnostic("PARSE_INVALID_TYPE", "invalid", "test", scope="field"))
        null_record = replace(record, fields=(explicit, mode))
        self.assertIs(self.observations(null_record, "raw_boot_elapsed")[0].source.value, None)
        for source in (missing, error):
            changed = replace(record, fields=(source, mode))
            self.assertFalse(self.observations(changed, "raw_boot_elapsed"))
            self.assertEqual(self.observations(changed, "flight_mode")[0].source.value, "MODE")
            code = "MAPPING_SOURCE_MISSING" if source is missing else "MAPPING_UPSTREAM_ERROR"
            self.assertTrue(any(issue.code == code and issue.sources == (source,) for issue in map_mobile(changed).issues))
        warning = replace(boot, diagnostic=Diagnostic("PARSE_MISSING_FIELD", "optional field missing", "test",
                                                     severity="warning", scope="field"))
        warned = replace(record, fields=(warning, mode))
        self.assertIs(self.observations(warned, "raw_boot_elapsed")[0].source, warning)
        self.assertFalse(any(issue.code == "MAPPING_UPSTREAM_ERROR" for issue in map_mobile(warned).issues))
        with self.assertRaises(TypeError):
            null_record.context["new"] = "bad"
        with self.assertRaises(TypeError):
            self.observations(null_record, "raw_boot_elapsed")[0].source_semantics["new"] = "bad"

    def test_mobile_warning_meaning_is_not_inferred_from_aircraft_code_names(self):
        for platform in ("android", "ios"):
            record, = self.log(platform, "FlightRealtimeLog", "exception{event{event:LOW_BATTERY}}")
            self.assertFalse(self.observations(record, "warning_event"))
            self.assertTrue(any(item.code == "MAPPING_ON_HOLD" for item in map_mobile(record).issues))
            normal, = self.log(platform, "FlightRealtimeLog", "boot_timestamp:1")
            self.assertFalse(any(item.common_field == "warning_event" for item in map_mobile(normal).issues))

    def test_profile_and_platform_must_agree_and_optional_dumpsys_is_not_required(self):
        record, = self.log("ios", "CaptainInfo", "idle{}")
        self.assertFalse(map_mobile(replace(record, platform="android")).observations)
        self.assertFalse(map_mobile(replace(record, execution=None)).observations)
        optional, = self.parse("android", "acquisition_package", f"Package [{PACKAGE}] (abc):\n  versionName=1\n  versionCode=1\n")
        self.assertFalse(map_mobile(optional).observations)
        self.assertEqual(map_mobile(optional).issues[0].code, "MAPPING_ON_HOLD")

    def test_v4_snapshot_source_links_parent_and_rule_ids_validate(self):
        records = self.log("ios", "FlightRealtimeLog", "boot_timestamp:10 realtime_info{timestamp:12 "
            "position_e{type:POSITION_TYPE_GPS x:-0.0} rc_cmd_raw{roll:0}}")
        mapper = RecordMapper(map_mobile, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="test")
        rows = []
        for record in records:
            row = mapper.map(record, self.sources[record.file_ref])
            validate_record(row)
            rows.append(row)
        self.assertEqual(rows[1]["record_ref"]["parent_record_id"], rows[0]["record_ref"]["record_id"])
        latitude = next(item for item in rows[1]["observations"] if item["common_field"] == "raw_latitude")
        self.assertEqual(latitude["mapping_condition_id"], "x1_pro.ios.app_log.H130PBFlightRealtimeLog")
        self.assertEqual(latitude["mapping_rule_id"], "x1_pro.ios.app_log.H130PBFlightRealtimeLog.raw_latitude")
        self.assertEqual(latitude["context_refs"][0]["value"], "POSITION_TYPE_GPS")
        self.assertIsNone(rows[1]["normalization"])
        self.assertFalse(rows[1]["analysis_observations"])

    def test_missing_optional_rpc_id_does_not_block_an_independent_command(self):
        record, = self.log("android", "RpcRequest", "start_recording_sync_request{}")
        mapper = RecordMapper(map_mobile, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="test")
        row = mapper.map(record, self.sources[record.file_ref])
        validate_record(row)
        command = next(item for item in row["observations"] if item["common_field"] == "request_command")
        self.assertEqual(command["raw_value"], "start_recording_sync_request")
        self.assertFalse(any(item["field_path"] == "RpcRequest.id" for item in command["context_refs"]))


if __name__ == "__main__":
    unittest.main()
