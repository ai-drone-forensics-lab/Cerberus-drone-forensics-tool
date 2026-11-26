"""Exercise HOVER iOS profiles through the actual common runner."""

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.ios import get_profiles


class HoverIosTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.registry = PluginRegistry()
        for definition in get_profiles():
            self.registry.register(definition)
        self.runner = ParserRunner(self.registry)

    def run_data(self, data, profile="app_log", filename="sample.log"):
        path = self.folder / filename
        path.write_bytes(data)
        return self.run_path(path, profile)

    def run_path(self, path, profile):
        return self.runner.run(self.target(path, profile))

    def target(self, path, profile):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        source = TargetFile(uuid4(), uuid4(), "/Library/Caches/Logs/" + path.name,
                            "primary", True, path, digest, digest, source_platform="ios")
        return ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.ios." + profile, "1", "READY", (source,),
                             manufacturer="Hover", device_model="Hover X1 Pro")

    def stream_path(self, path, profile):
        records = []
        with self.runner.stream(self.target(path, profile)) as stream:
            records.extend(stream)
        return stream.result, records

    @staticmethod
    def values(record):
        return {item.field_path: item.value for item in record.fields if item.value_state in {"present", "null"}}

    def test_packet_and_all_samples_keep_parent_identity_and_original_types(self):
        raw = ("14:18:17.167 INFO FLIGHT_ANALYTICS_LOG ble <H130PBFlightRealtimeLog 0xabc>: {"
               "timestamp:1792387095955 boot_timestamp:169280 battery_info {percent:94voltage:8243power:2.49763temp:23}"
               "realtime_info {position_e {type:POSITION_TYPE_GPS x:37.5 y:126.5 z:12.5}"
               "gps_status:FC_GPS_GOODwater_flag:falsemotors_rpm:0motors_rpm:1rc_cmd_raw {}timestamp:100}"
               "realtime_info {position_e {type:POSITION_TYPE_GPS} timestamp:101rc_cmd_raw {thrust:0gimbal:0}}"
               "captain_info {idle {}}}")
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual([record.record_kind for record in result.records],
                         ["realtime_packet", "realtime_sample", "realtime_sample"])
        parent, first, second = result.records
        self.assertEqual(first.parent_record_id, parent.parsed_record_id)
        self.assertEqual(second.parent_record_id, parent.parsed_record_id)
        self.assertEqual((first.element_index, second.element_index), (0, 1))
        parent_values, values, second_values = map(self.values, result.records)
        self.assertEqual(parent_values["H130PBFlightRealtimeLog.battery_info.voltage"], 8243)
        self.assertEqual(values["H130PBFlightRealtimeLog.realtime_info[0].position_e.x"], 37.5)
        self.assertIs(values["H130PBFlightRealtimeLog.realtime_info[0].water_flag"], False)
        self.assertEqual(values["H130PBFlightRealtimeLog.realtime_info[0].motors_rpm[0]"], 0)
        self.assertEqual(values["H130PBFlightRealtimeLog.realtime_info[0].motors_rpm[1]"], 1)
        self.assertEqual(dict(values["H130PBFlightRealtimeLog.realtime_info[0].rc_cmd_raw"]), {})
        self.assertEqual(second_values["H130PBFlightRealtimeLog.realtime_info[1].rc_cmd_raw.thrust"], 0)
        self.assertNotIn("H130PBFlightRealtimeLog.realtime_info[1].position_e.x", second_values)
        self.assertNotIn("H130PBFlightRealtimeLog.timestamp", values)
        self.assertEqual(parent.context["structure"]["channel"], "ble")
        for record in result.records:
            for item in record.fields:
                if "byte_offset" in item.locator and item.context.get("raw_text") is not None:
                    a, n = item.locator["byte_offset"], item.locator["byte_length"]
                    self.assertEqual(raw.encode()[a:a+n].decode(), item.context["raw_text"])

    def test_header_properties_are_separate_from_real_bundle_identifier(self):
        raw = "设备型号: iPhone7Plus\n系统版本: 15.8.8\napp版本: 3.9.1\nbuild号: 1\n包名: Hover\n"
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 5)
        fields = {item.field_path: item.value for record in result.records for item in record.fields}
        self.assertEqual(fields["设备型号"], "iPhone7Plus")
        self.assertEqual(fields["包名"], "Hover")
        self.assertNotIn("app_id", fields)
        self.assertTrue(all(record.record_kind == "header_label" for record in result.records))

    def test_multiple_wrappers_and_rpc_ids_are_not_deduplicated(self):
        raw = ("12:00:00.123 INFO wifi <H130PBRpcRequest 0x1>: {id:5 takeoff_request{}} "
               "<H130PBRpcRequest 0x2>: {id:5 support_takeoff_request{}} "
               "<H130PBRpcResponse 0x3>: {id:5 abort_flight_new_response:false}\n")
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 3)
        values = list(map(self.values, result.records))
        self.assertEqual([value["__parsed.rpc[0].message_name"] for value in values],
                         ["takeoff_request", "support_takeoff_request", "abort_flight_new_response"])
        self.assertEqual([value["__parsed.rpc[0].support"] for value in values],
                         ["supported", "unsupported", "supported"])
        self.assertEqual(dict(values[0]["__parsed.rpc[0].payload"]), {})
        self.assertIs(values[2]["__parsed.rpc[0].payload"], False)
        self.assertEqual(values[1]["__parsed.additional_rpc[0].message_name"], "support_takeoff_request")
        clock = next(item for item in result.records[0].fields if item.field_path == "__parsed.log.clock")
        self.assertEqual(raw.encode()[clock.locator["byte_offset"]:clock.locator["byte_offset"] + clock.locator["byte_length"]], b"12:00:00.123")

    def test_state_ambiguity_is_preserved_and_no_branch_is_chosen(self):
        raw = "12:00:00.001 INFO <H130PBCaptainInfo 0x1>: {idle{} flying_traj {task:FOLLOW substate:WAITING}}"
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        values = self.values(result.records[0])
        self.assertEqual(values["__parsed.state_branches[0].name"], "idle")
        self.assertEqual(values["__parsed.state_branches[1].name"], "flying_traj")
        self.assertEqual(values["__parsed.state_branches[0].selection"], "ambiguous")
        self.assertEqual(values["__parsed.state_branches[1].selection"], "ambiguous")

    def test_field_roles_keep_home_and_clock_candidates_separate(self):
        raw = ("12:00:00.001 INFO <H130PBFlightRealtimeLog 0x1>: {home_pos {type:POSITION_TYPE_GPS x:37.5}}\n"
               "12:00:00.002 INFO <H130PBRpcRequest 0x2>: {set_time_utc_request {time_utc:100 time_zone:9 time_zone_str:\"Asia/Seoul\"}}\n"
               "12:00:00.003 INFO <H130PBRpcResponse 0x3>: {start_recording_sync_response {timestamp:100 monotonic_timestamp_ms:999}}")
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        fields = {item.field_path: item for record in result.records for item in record.fields}
        self.assertEqual(fields["H130PBFlightRealtimeLog.home_pos.x"].context["field_role"], "home_reference")
        self.assertEqual(fields["H130PBRpcRequest.set_time_utc_request.time_utc"].context["field_role"], "time_setting_request")
        self.assertEqual(fields["H130PBRpcResponse.start_recording_sync_response.timestamp"].context["field_role"], "recording_sync_response")
        self.assertEqual(fields["H130PBRpcRequest.set_time_utc_request.time_utc"].value, 100)
        self.assertNotIn("sample_time_utc_s", fields)

    def test_empty_realtime_array_has_a_packet_and_no_fabricated_samples(self):
        raw = "12:00:00.001 INFO <H130PBFlightRealtimeLog 0x1>: {timestamp:0 realtime_info:[]}"
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].record_kind, "realtime_packet")
        self.assertEqual(tuple(self.values(result.records[0])["H130PBFlightRealtimeLog.realtime_info"]), ())

    def test_unconfirmed_warning_meaning_is_not_a_source_read_failure(self):
        raw = ("12:00:00.001 INFO <H130PBFlightRealtimeLog 0x1>: "
               "{timestamp:0 exception {event {event:EVENT_ID_NOT_CLASSIFIED_FOR_IOS}}}")
        result = self.run_data(raw.encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        values = self.values(result.records[0])
        self.assertEqual(values["H130PBFlightRealtimeLog.exception.event.event"], "EVENT_ID_NOT_CLASSIFIED_FOR_IOS")
        self.assertEqual(values["__parsed.warning_class"], "unconfirmed")
        self.assertIn("WARNING_SEMANTICS_UNCONFIRMED", result.records[0].context["issues"])
        self.assertEqual(result.diagnostics, ())

    def test_truncated_wrapper_and_unverified_photo_do_not_succeed(self):
        for body in ("<H130PBFlightRealtimeLog 0x1>: {timestamp:0", "<H130PBPhotoInfo 0x1>: {file_name:\"x\"}"):
            result = self.run_data(("12:00:00.001 INFO " + body).encode())
            self.assertEqual(result.status, "FAILED")
            self.assertTrue(result.diagnostics)

    def test_preferences_preserve_bytes_and_independent_accounts(self):
        payload = {"UserInfoModel": b'{"email":"stored@example.invalid","other_email":"ignore"}',
                   "loginAccount": "different@example.invalid"}
        result = self.run_data(plistlib.dumps(payload, fmt=plistlib.FMT_BINARY), "preferences", "settings.plist")
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 2)
        values = {item.field_path: item.value for record in result.records for item in record.fields}
        self.assertEqual(values["UserInfoModel"], payload["UserInfoModel"])
        self.assertEqual(values["UserInfoModel.email"], "stored@example.invalid")
        self.assertEqual(values["loginAccount"], "different@example.invalid")
        self.assertNotIn("UserInfoModel.other_email", values)

    def test_invalid_embedded_preferences_keep_original_data_and_error(self):
        path = self.folder / "broken.plist"
        path.write_bytes(plistlib.dumps({"UserInfoModel": b'{"email":'}))
        result, records = self.stream_path(path, "preferences")
        self.assertEqual(result.status, "FAILED", result.diagnostics)
        self.assertEqual(result.produced_record_count, len(records))
        values = {item.field_path: item for record in records for item in record.fields}
        self.assertEqual(values["UserInfoModel"].value, b'{"email":')
        self.assertEqual(values["UserInfoModel.email"].value_state, "unreadable")
        self.assertIsNotNone(values["UserInfoModel.email"].diagnostic)

    def test_wrong_selected_plist_type_fails_with_the_original_value_preserved(self):
        path = self.folder / "wrong-type.plist"
        path.write_bytes(plistlib.dumps({"UserInfoModel": "not plist Data", "loginAccount": "stored@example.invalid"}))
        result, records = self.stream_path(path, "preferences")
        self.assertEqual(result.status, "FAILED", result.diagnostics)
        values = {item.field_path: item for record in records for item in record.fields}
        self.assertEqual(values["UserInfoModel"].value, "not plist Data")
        self.assertEqual(values["UserInfoModel"].diagnostic.code, "PARSE_TYPE_MISMATCH")
        self.assertEqual(values["loginAccount"].value, "stored@example.invalid")
        self.assertEqual(result.produced_record_count, 2)

    def test_container_identifier_is_read_from_the_actual_plist_key(self):
        result = self.run_data(plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}),
                               "container_metadata", "metadata.plist")
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(self.values(result.records[0])["MCMMetadataIdentifier"], "com.zerozerorobotics.hover")

    def test_header_values_do_not_cross_line_boundaries(self):
        result = self.run_data("设备型号:\r\n系统版本: 15.8.8\r\n".encode())
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(self.values(result.records[0])["系统版本"], "15.8.8")

    def test_malformed_analytics_json_keeps_the_source_column_and_diagnostic(self):
        path = self.folder / "Analytics.sqlite"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute('CREATE TABLE ZZDataCache(id INTEGER PRIMARY KEY,timeStamp TEXT,content TEXT,type INTEGER)')
            connection.execute('INSERT INTO ZZDataCache VALUES(1,?,?,0)', ("000001", '{"event":'))
        result, records = self.stream_path(path, "analytics")
        self.assertEqual(result.status, "FAILED", result.diagnostics)
        self.assertEqual(result.produced_record_count, 1)
        fields = {item.field_path: item for item in records[0].fields}
        self.assertEqual(fields["ZZDataCache.content"].value, '{"event":')
        self.assertEqual(fields["__parsed.analytics.content"].value_state, "unreadable")
        self.assertTrue(result.diagnostics)

    def test_analytics_types_select_only_their_documented_json_paths(self):
        path = self.folder / "Analytics.sqlite"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute('CREATE TABLE ZZDataCache(id INTEGER PRIMARY KEY,timeStamp TEXT,content TEXT,type INTEGER)')
            connection.executemany('INSERT INTO ZZDataCache VALUES(?,?,?,?)', (
                (1, "1792387000000", json.dumps({"attributes": {"drone_log": "[]", "pageName": "A", "page_name": "B"},
                                               "properties": {"device_id": "stored-device"}, "params": {"extra": {"latitude": 99}}}), 0),
                (2, "000001", json.dumps({"params": {"extra": {"latitude": 37.5, "longitude": 126.5, "droneVersion": "8.4.15"}},
                                          "properties": {"device_id": "not-selected"}}), 1),
            ))
        result = self.run_path(path, "analytics")
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(len(result.records), 2)
        first, second = map(self.values, result.records)
        self.assertEqual(first["ZZDataCache.timeStamp"], "1792387000000")
        self.assertEqual(first["ZZDataCache.content.attributes.pageName"], "A")
        self.assertEqual(first["ZZDataCache.content.attributes.page_name"], "B")
        self.assertEqual(tuple(first["__parsed.analytics.drone_log"]), ())
        self.assertNotIn("ZZDataCache.content.params.extra.latitude", first)
        self.assertEqual(second["ZZDataCache.timeStamp"], "000001")
        self.assertEqual(second["ZZDataCache.content.params.extra.latitude"], 37.5)
        self.assertNotIn("ZZDataCache.content.properties.device_id", second)
        self.assertEqual(Counter(record.record_kind for record in result.records), {"analytics_row": 2})
