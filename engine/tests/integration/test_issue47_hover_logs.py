import json
from io import BytesIO
from pathlib import Path
import unittest

from engine.src.cerberus_engine.detection.hover_logs import (
    hover_aircraft_log_check, hover_android_log_check, hover_ios_log_check,
)


_AIRCRAFT = "[60.5 2026-01-02 13:14:15] [I|fixture]: "
_ANDROID = "2026-01-02 13:14:15.1 child INFO TEST "
_IOS = "13:14:15.001 INFO Test.fixture: "


class HoverLogProbeTests(unittest.TestCase):
    def assert_log(self, check, text, structure, path="fixture.log"):
        result = check(BytesIO(text.encode()), Path(path))
        self.assertEqual((result.format, result.version, result.status), ("text", None, "identified"))
        self.assertEqual(result.details["matched_structure"], structure)
        self.assertNotIn("format_variant", result.details)

    def assert_unknown(self, check, text, path="fixture.log"):
        result = check(BytesIO(text.encode()), Path(path))
        self.assertEqual((result.format, result.status), (None, "unknown"))

    def test_aircraft_requires_a_supported_message(self):
        self.assert_log(hover_aircraft_log_check, _AIRCRAFT + "Enter Mission: FIXTURE\n",
                        "aircraft_mission_event")
        self.assert_log(hover_aircraft_log_check,
                        _AIRCRAFT + "[rpc] Req: 1 Rep: 2 - {\nresponse_code: 2\n}. spent time:3\n",
                        "aircraft_rpc")
        self.assert_log(hover_aircraft_log_check, _AIRCRAFT + "StartVideo\n", "aircraft_recording_state",
                        "camera_service_log/camera_service.log")
        for body in (
            "Information unrelated to HOVER",
            "[rpc] Req: 1 - { response_code: 2",
            "[rpc] Req: 1 - { response_code: 2 }. unexpected",
            "[det(cls score xyxywh)] track-type: 1, 0.9, 1, 2",
        ):
            with self.subTest(body=body):
                self.assert_unknown(hover_aircraft_log_check, _AIRCRAFT + body + "\n")
        self.assert_unknown(hover_aircraft_log_check, _AIRCRAFT + "StartVideo\n", "camera_service.log")

    def test_android_validates_transport_wrappers_and_message_types(self):
        wrapper = _ANDROID + "flight Ble [# cn.zerozero.proto.h130.FlightRealtimeLog@abcd99\n"
        self.assert_log(hover_android_log_check,
                        wrapper + "timestamp: 42\nbattery_info { percent: 15 }\n"
                        "realtime_info: [{ heading: -1.25 }, { heading: 1 }]]\n", "FlightRealtimeLog")
        for body in (
            "unknown_property: 42]",
            "timestamp: '123']",
            "timestamp: [42]]",
            "timestamp: 10\nrealtime_info: [{ heading: 1 },, { heading: 2 }]]",
            "timestamp: 10\nbattery_info { percent: 15",
        ):
            with self.subTest(body=body):
                self.assert_unknown(hover_android_log_check, wrapper + body + "\n")
        self.assert_unknown(hover_android_log_check, _ANDROID + 'message: "'
                            '# cn.zerozero.proto.h130.CanDynamicControl@abcd can_dynamic_control: true"\n')
        self.assert_unknown(hover_android_log_check, _ANDROID + "# cn.other.proto.h130.CanDynamicControl@42\n"
                            "can_dynamic_control: true\n")

    def test_android_base_application_requires_path_and_typed_json(self):
        path = "files/appLog/HoverX1/2026-01-02_android_mx.log"
        base = {"os": "Android", "osVersion": "fixture", "phoneModel": "fixture", "phoneBrand": "fixture",
                "phoneHardware": "fixture", "versionName": "1.0", "versionCode": 1}
        prefix = _ANDROID + "BaseApplication "
        self.assert_log(hover_android_log_check, prefix + json.dumps(base) + "\n", "BaseApplication", path)
        self.assert_unknown(hover_android_log_check, prefix + json.dumps(base) + "\n")
        self.assert_unknown(hover_android_log_check, prefix + json.dumps({**base, "versionCode": True}) + "\n", path)
        self.assert_unknown(hover_android_log_check, prefix + '{"os": "Android"}\n', path)

    def test_ios_validates_h130pb_wrappers_and_message_types(self):
        wrapper = _IOS + "Bluetooth response: success(<H130PBRpcResponse 0x42AF>: "
        self.assert_log(hover_ios_log_check,
                        wrapper + "{ id: 1\nget_activate_state_response { manufacture_info { sn: 'fixture' }}}\n)\n",
                        "H130PBRpcResponse")
        self.assert_log(hover_ios_log_check,
                        _IOS + "<H130PBFlightRealtimeLog 0x42>: { timestamp: 42battery_info { percent: 80}}\n",
                        "H130PBFlightRealtimeLog")
        for body in (
            "{ id: 1 }",
            "{ get_activate_state_response { manufacture_info { sn: false } } }",
            "{ get_activate_state_response { manufacture_info { sn: 'fixture' } }",
        ):
            with self.subTest(body=body):
                self.assert_unknown(hover_ios_log_check, wrapper + body + "\n")
        self.assert_unknown(hover_ios_log_check, _IOS + "<H130PBPhoto 0x42>: { file_name: 'fixture' }\n")
        self.assert_unknown(hover_ios_log_check,
                            "99:14:15.001 malformed <H130PBCaptainInfo 0x42>: { idle {} }\n")

    def test_probe_stops_after_first_verified_record_and_skips_overlong_blocks(self):
        matched = (_IOS + "<H130PBCaptainInfo 0x42>: { idle {} }\n").encode()
        trailer = (_IOS + "diagnostic\n").encode() * 100_000
        probe = hover_ios_log_check(BytesIO(matched + trailer), Path("fixture.log"))
        self.assertEqual(probe.status, "identified")
        self.assertLessEqual(probe.details["sampled_bytes"], 16384)

        overlong = (_IOS + "x" * 150_000 + "\n").encode()
        probe = hover_ios_log_check(BytesIO(overlong + matched), Path("fixture.log"))
        self.assertEqual(probe.status, "identified")
