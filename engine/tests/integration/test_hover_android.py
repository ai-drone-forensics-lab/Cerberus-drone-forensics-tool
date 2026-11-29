"""HOVER Android rules run through the shared parser with synthetic sources."""

import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.android import get_profiles


PACKAGE = "com.zerozerorobotics.hover"
LOGICAL_LOG = f"data/user/0/{PACKAGE}/files/appLog/HoverX1/2026-10-30_android_mx.log"


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def mmkv(*entries):
    body = b"\x01"
    for key, value in entries:
        key, value = key.encode(), value.encode()
        inner = varint(len(value)) + value
        body += varint(len(key)) + key + varint(len(inner)) + inner
    return struct.pack("<I", len(body)) + body + b"padding"


def wrapper(name, body, *, clock="2026-10-30 12:00:00.1", channel=None):
    encoded = f"# cn.zerozero.proto.h130.{name}@aAb2 {body}"
    if channel:
        encoded = channel + " [" + encoded + "]"
    return f"{clock} child DEBUG CUSTOM FLIGHT_ANALYTICS_LOG {encoded}\n"


class HoverAndroidTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.registry = PluginRegistry()
        for specification in get_profiles():
            self.registry.register(specification)

    def file(self, content, *, role="primary", logical_path=LOGICAL_LOG):
        if isinstance(content, str):
            content = content.encode("utf-8")
        path = self.folder / (uuid4().hex + ".bin")
        path.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        return TargetFile(uuid4(), self.input_id, logical_path, role, True, path, digest, digest,
                          source_platform="android")

    def run_profile(self, name, content, *, logical_path=LOGICAL_LOG, companions=()):
        self.input_id = uuid4()
        source = self.file(content, logical_path=logical_path)
        files = [source]
        for role, companion_path, payload in companions:
            files.append(self.file(payload, role=role, logical_path=companion_path))
        target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.android." + name, "1", "READY", tuple(files),
                               manufacturer="Hover", device_model="Hover X1 Pro")
        return ParserRunner(self.registry).run(target), source.path.read_bytes()

    @staticmethod
    def fields(record):
        return {item.field_path: item for item in record.fields}

    def test_profile_catalog_has_no_cross_platform_ids(self):
        self.assertEqual({item.profile_key for item in get_profiles()}, {
            "hover.x1_pro.android.app_log", "hover.x1_pro.android.mmkv_account",
            "hover.x1_pro.android.stored_app", "hover.x1_pro.android.stored_device",
            "hover.x1_pro.android.acquisition_package",
        })
        self.assertEqual(sum(len(item.detection_bindings) for item in get_profiles()), 5)

    def test_realtime_packets_samples_arrays_and_missing_values_stay_separate(self):
        text = wrapper("FlightRealtimeLog", """timestamp: 123 battery_info { percent: 0 power: -0.0 }
captain_info { idle {} } realtime_info { position_e { type: POSITION_TYPE_GPS x: 37.0 y: 127.0 z: 5.0 }
motors_rpm: 0 motors_rpm: 2 motors_rpm: 0 motors_rpm: 4 rc_cmd_raw {} water_flag: false }
realtime_info { timestamp: 125 motors_rpm: [] rc_cmd_raw { roll: 0 } } wifi_signal_strength: 3""", channel="Ble")
        result, raw = self.run_profile("app_log", text)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual([item.record_kind for item in result.records], ["realtime_packet", "realtime_sample", "realtime_sample"])
        packet, first, second = result.records
        packet_fields, first_fields, second_fields = map(self.fields, result.records)
        self.assertEqual(packet_fields["FlightRealtimeLog.timestamp"].value, 123)
        self.assertEqual(packet_fields["FlightRealtimeLog.wifi_signal_strength"].value, 3)
        self.assertFalse(any(".realtime_info[" in key for key in packet_fields))
        self.assertNotIn("FlightRealtimeLog.timestamp", first_fields)
        self.assertEqual(first_fields["FlightRealtimeLog.realtime_info[0].timestamp"].value_state, "absent")
        self.assertEqual(first_fields["FlightRealtimeLog.realtime_info[0].rc_cmd_raw"].value, {})
        self.assertIs(first_fields["FlightRealtimeLog.realtime_info[0].water_flag"].value, False)
        self.assertEqual([first_fields[f"FlightRealtimeLog.realtime_info[0].motors_rpm[{i}]"].value for i in range(4)], [0, 2, 0, 4])
        self.assertEqual(second_fields["FlightRealtimeLog.realtime_info[1].motors_rpm"].value, ())
        self.assertEqual(first.parent_record_id, packet.parsed_record_id)
        self.assertEqual(second.parent_record_id, packet.parsed_record_id)
        self.assertEqual([first.element_index, second.element_index], [0, 1])
        self.assertEqual(packet.context["structure"]["channel"], "Ble")
        self.assertEqual(packet.context["structure"]["namespace"], "cn.zerozero.proto.h130")
        for record in result.records:
            for item in record.fields:
                if "byte_offset" in item.locator:
                    offset, size = item.locator["byte_offset"], item.locator["byte_length"]
                    self.assertGreaterEqual(offset, 0)
                    self.assertLessEqual(offset + size, len(raw))
        self.assertEqual(first.execution.profile_id, "hover.x1_pro.android.app_log")

    def test_empty_realtime_array_creates_no_sample(self):
        result, _ = self.run_profile("app_log", wrapper("FlightRealtimeLog", "timestamp: 0 realtime_info: []", channel="WiFi"))
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        fields = self.fields(result.records[0])
        self.assertEqual(fields["FlightRealtimeLog.realtime_info"].value, ())

    def test_state_selection_preserves_ambiguous_and_unknown_branches(self):
        text = wrapper("CaptainInfo", "idle {} flying_manual {}")
        text += wrapper("CaptainInfo", "future_state {}", clock="2026-10-30 12:00:00.12")
        text += wrapper("CanDynamicControl", "can_dynamic_control: false", clock="2026-10-30 12:00:00.123")
        result, _ = self.run_profile("app_log", text)
        self.assertEqual(result.status, "SUCCEEDED")
        first, second, third = map(self.fields, result.records)
        self.assertEqual(first["__parsed.state_branches[0].selection"].value, "ambiguous")
        self.assertEqual(first["__parsed.state_branches[1].selection"].value, "ambiguous")
        self.assertEqual(second["__parsed.state_branches[0].selection"].value, "unsupported")
        self.assertIs(third["CanDynamicControl.can_dynamic_control"].value, False)

    def test_rpc_identity_direction_empty_payload_and_additional_messages(self):
        text = wrapper("RpcRequest", 'id: 7 set_time_utc_request { time_utc: 123 time_zone: 9 time_zone_str: "UTC+9" }')
        text += wrapper("RpcRequest", "id: 7 start_recording_sync_request {}")
        text += wrapper("RpcRequest", "id: 7 takeoff_request { enabled: false mode: HOVER mode: FOLLOW }")
        result, _ = self.run_profile("app_log", text)
        self.assertEqual(result.status, "SUCCEEDED")
        first, second, third = map(self.fields, result.records)
        self.assertEqual(first["__parsed.rpc[0].message_name"].value, "set_time_utc_request")
        self.assertEqual(first["__parsed.rpc[0].direction"].value, "request")
        self.assertEqual(second["__parsed.rpc[0].payload"].value, {})
        self.assertEqual(third["__parsed.rpc[0].support"].value, "unsupported")
        self.assertEqual(third["__parsed.additional_rpc[0].message_name"].value, "takeoff_request")
        self.assertEqual(third["__parsed.additional_rpc[0].payload"].value,
                         (("enabled", False), ("mode", "HOVER"), ("mode", "FOLLOW")))
        self.assertNotIn("RpcRequest.takeoff_request.enabled", third)
        self.assertEqual([self.fields(item)["RpcRequest.id"].value for item in result.records], [7, 7, 7])

    def test_base_application_is_an_exact_module_and_dumpsys_is_optional(self):
        payload = json.dumps({"os": "Android", "osVersion": "16", "phoneModel": "phone", "phoneBrand": "brand",
                              "phoneHardware": "chip", "versionName": "3.10.0", "versionCode": 326})
        text = "2026-10-30 12:00:00.1 main INFO CUSTOM BaseApplication " + payload + "\n"
        text += "2026-10-30 12:00:00.2 main INFO CUSTOM OtherModule message BaseApplication " + payload + "\n"
        result, _ = self.run_profile("app_log", text)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        fields = self.fields(result.records[0])
        self.assertEqual(fields["BaseApplication.versionCode"].value, 326)
        self.assertEqual(fields["BaseApplication.phoneModel"].value, "phone")
        self.assertEqual(fields["__parsed.android.package_id"].value, PACKAGE)
        self.assertNotEqual(result.records[0].execution.model, "phone")

    def test_event_matches_preserve_occurrences_without_claiming_warning_meaning(self):
        text = "2026-10-30 12:00:00.1 child ERROR D_P "
        text += "DroneErrorMsg flightExceptionEvent event: ONE DroneErrorMsg flightExceptionEvent event: TWO\n"
        result, _ = self.run_profile("app_log", text)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual([self.fields(item)["__parsed.event_code"].value for item in result.records], ["ONE", "TWO"])
        self.assertTrue(all(self.fields(item)["__parsed.warning_class"].value == "unconfirmed" for item in result.records))

    def test_mmkv_keeps_inner_strings_source_ranges_and_exact_email_path(self):
        value = json.dumps({"userInfo": {"email": "e@example.invalid"}, "email": "wrong@example.invalid"})
        payload = mmkv(("KEY_LATEST_LOGIN_ACCOUNT", ""), ("KEY_LOGIN_INFO", value),
                       ("KEY_LATEST_LOGIN_ACCOUNT", "second@example.invalid"), ("OTHER", "ignored"))
        result, raw = self.run_profile("mmkv_account", payload, logical_path=f"data/user/0/{PACKAGE}/files/mmkv/mmkv.default")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 3)
        first, second, third = map(self.fields, result.records)
        self.assertEqual(first["KEY_LATEST_LOGIN_ACCOUNT"].value, "")
        self.assertNotIn("KEY_LOGIN_INFO", second)
        self.assertEqual(second["KEY_LOGIN_INFO.userInfo.email"].value, "e@example.invalid")
        self.assertEqual(third["KEY_LATEST_LOGIN_ACCOUNT"].value, "second@example.invalid")
        self.assertNotIn("__parsed.mmkv.raw_value", second)
        selected = second["KEY_LOGIN_INFO.userInfo.email"]
        container = selected.locator["container_locator"]
        offset, size = container["byte_offset"], container["byte_length"]
        self.assertEqual(json.loads(raw[offset:offset + size].decode("utf-8"))["userInfo"]["email"], selected.value)
        self.assertIs(result.records[1].context["crc_verified"], False)
        self.assertEqual(result.records[1].context["deletion_state"], "not_interpreted")

    def test_mmkv_invalid_inner_length_is_not_recovered_from_padding(self):
        data = mmkv(("KEY_LATEST_LOGIN_ACCOUNT", "text"))
        data = data.replace(b"\x04text", b"\x05text", 1)
        result, _ = self.run_profile("mmkv_account", data)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.diagnostics[-1].code, "PARSE_TRUNCATED_RECORD")

    def test_stored_app_preserves_version_code_type_and_package_identity(self):
        for code in (42, "42"):
            payload = json.dumps({"app_identifier": PACKAGE, "version_name": "3.11.0", "version_code": code})
            result, _ = self.run_profile("stored_app", payload,
                logical_path=f"data/user/0/{PACKAGE}/files/.crashlytics.v3/{PACKAGE}/open-sessions/session/native/app.json")
            self.assertEqual(result.status, "SUCCEEDED")
            self.assertEqual(self.fields(result.records[0])["version_code"].value, code)
        result, _ = self.run_profile("stored_app", '{"app_identifier":"other","version_name":"1","version_code":1}')
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.diagnostics[-1].code, "PARSE_PROFILE_MISMATCH")

    def test_device_metadata_requires_verified_same_session_app(self):
        prefix = f"data/user/0/{PACKAGE}/files/.crashlytics.v3/{PACKAGE}/open-sessions/session/native/"
        device = '{"build_model":"phone","build_manufacturer":"maker","is_emulator":false,"state":0}'
        app = json.dumps({"app_identifier": PACKAGE})
        result, _ = self.run_profile("stored_device", device, logical_path=prefix + "device.json",
                                    companions=(("session_app", prefix + "app.json", app),))
        self.assertEqual(result.status, "SUCCEEDED")
        fields = self.fields(result.records[0])
        self.assertEqual(fields["build_model"].value, "phone")
        self.assertIs(fields["is_emulator"].value, False)
        self.assertEqual(fields["state"].value, 0)
        self.assertNotIn("motor_state", fields)
        wrong, _ = self.run_profile("stored_device", device, logical_path=prefix + "device.json",
            companions=(("session_app", prefix.replace("/session/", "/other/") + "app.json", app),))
        self.assertEqual(wrong.status, "FAILED")
        self.assertEqual(wrong.diagnostics[-1].code, "PARSE_PROFILE_MISMATCH")
        duplicate, _ = self.run_profile("stored_device", device, logical_path=prefix + "device.json",
            companions=(("session_app", prefix + "app.json", '{"app_identifier":"other","app_identifier":"' + PACKAGE + '"}'),))
        self.assertEqual(duplicate.status, "FAILED")

    def test_optional_package_profile_does_not_read_other_packages(self):
        text = f"Package [{PACKAGE}] (abc):\n  versionCode=334 minSdk=26\n  versionName=3.11.0\n"
        text += "Package [other] (def):\n  versionCode=999\n  versionName=9\n"
        result, _ = self.run_profile("acquisition_package", text,
                                    logical_path="metadata/dumpsys_package_com.zerozerorobotics.hover.txt")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(self.fields(result.records[0])["Package.versionCode"].value, 334)
        self.assertEqual(self.fields(result.records[0])["Package.versionName"].value, "3.11.0")

    def test_broken_wrapper_body_fails_without_substituting_values(self):
        result, _ = self.run_profile("app_log", wrapper("FlightRealtimeLog", "realtime_info { timestamp: 1"))
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.diagnostics[-1].code, "PARSE_INVALID_RECORD")

    def test_namespace_proof_does_not_reinterpret_literal_filename_characters(self):
        payload = '{"app_identifier":"' + PACKAGE + '","version_name":"1","version_code":1}'
        for path in (f"not-a-root!data/user/0/{PACKAGE}/app.json", f"data\\user\\0\\{PACKAGE}\\app.json"):
            with self.subTest(path=path):
                result, _ = self.run_profile("stored_app", payload, logical_path=path)
                self.assertEqual(result.status, "SUCCEEDED")
                self.assertNotIn("__parsed.android.package_id", self.fields(result.records[0]))

    def test_quoted_wrapper_text_is_not_another_source_message(self):
        body = 'id: 1 other_request { note: "# cn.zerozero.proto.h130.FlightRealtimeLog@ab timestamp: 2" }'
        result, _ = self.run_profile("app_log", wrapper("RpcRequest", body))
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(self.fields(result.records[0])["__parsed.additional_rpc[0].message_name"].value, "other_request")

    def test_selected_wrong_type_keeps_source_value_and_a_field_error(self):
        self.input_id = uuid4()
        source = self.file(wrapper("RpcResponse", 'get_gps_status_info_response { raw: "\\265b" }'))
        target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.android.app_log", "1", "READY", (source,))
        emitted = []
        with ParserRunner(self.registry).stream(target) as records:
            emitted.extend(records)
        self.assertEqual(records.result.status, "FAILED")
        selected = self.fields(emitted[0])["RpcResponse.get_gps_status_info_response"]
        self.assertEqual(selected.value_state, "unreadable")
        self.assertEqual(selected.diagnostic.code, "PARSE_INVALID_TYPE")
        self.assertEqual(selected.context["source_value"]["raw"], b"\xb5b")

    def test_duplicate_selected_properties_keep_occurrences_and_ambiguous_parents(self):
        result, _ = self.run_profile("app_log", wrapper("FlightRealtimeLog", "timestamp: 1 timestamp: 2 captain_info { idle {} } captain_info { landing {} }"))
        self.assertEqual(result.status, "SUCCEEDED")
        fields = result.records[0].fields
        timestamps = [item for item in fields if item.field_path == "FlightRealtimeLog.timestamp"]
        self.assertEqual([(item.occurrence, item.value) for item in timestamps], [(0, 1), (1, 2)])
        branches = [item.value for item in fields if item.field_path.endswith(".selection")]
        self.assertEqual(branches, ["ambiguous", "ambiguous"])


if __name__ == "__main__":
    unittest.main()
