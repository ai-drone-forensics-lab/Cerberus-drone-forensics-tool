"""Run HOVER aircraft profiles through the shared parser on synthetic evidence."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsedField, ParsingTarget, ReadRecord, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.decoder import DecoderContext
from plugins.hover_x1_pro.parsing.aircraft import EOF_NUL_POLICY, MEDIA_COLUMNS, SIDECAR_KEYS, ULOG_FIELDS, _aircraft_log, get_profiles


def ulog_message(kind, payload):
    return struct.pack("<H", len(payload)) + kind.encode("ascii") + payload


def ffc_ulog(*, wrong_lat_type=False, missing_lat=False):
    data = bytearray(b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 100))
    formats, subscriptions, samples = [], [], []
    codes = {"uint64": ("uint64_t", "Q"), "uint8": ("uint8_t", "B"), "uint16": ("uint16_t", "H"),
             "int8": ("int8_t", "b"), "float32": ("float", "f"), "float64": ("double", "d")}
    for message_id, name in enumerate(("sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"), 1):
        schema = dict(ULOG_FIELDS[name])
        if name == "sensor_gps" and wrong_lat_type:
            schema["lat"] = "float32"
        if name == "sensor_gps" and missing_lat:
            del schema["lat"]
        definition = name + ":" + ";".join(codes[kind][0] + " " + field for field, kind in schema.items()) + ";"
        formats.append(ulog_message("F", definition.encode("ascii")))
        subscriptions.append(ulog_message("A", struct.pack("<BH", 0, message_id) + name.encode("ascii")))
        values = []
        for field, kind in schema.items():
            value = ((2 ** 53 + 1) if field == "timestamp" else
                     37.5 if field == "lat" else 127.0 if field == "lon" else
                     -5.0 if field == "position_z" else 2.5 if field == "veld" else
                     1.25 if kind.startswith("float") else 0)
            values.append(value)
        payload = struct.pack("<H", message_id) + struct.pack("<" + "".join(codes[kind][1] for kind in schema.values()), *values)
        samples.append(ulog_message("D", payload))
    for part in (*formats, *subscriptions, *samples):
        data.extend(part)
    return bytes(data)


def captain_ulog():
    data = bytearray(b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 100))
    formats, subscriptions, samples = [], [], []
    codes = {"uint64": ("uint64_t", "Q"), "int32": ("int32_t", "i"), "int8": ("int8_t", "b"),
             "float32": ("float", "f")}
    for message_id, name in enumerate(("RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"), 1):
        if name == "TrackerFusionInfo":
            definition = "TrackerFusionInfo:uint64_t timestamp;float[15] roi_bboxes;int16_t roi_targets_count;"
            payload = struct.pack("<HQ15fh", message_id, 100, *range(-7, 8), 3)
        else:
            schema = ULOG_FIELDS[name]
            definition = name + ":" + ";".join(codes[kind][0] + " " + field for field, kind in schema.items()) + ";"
            values = [(2 ** 53 + 1) if field == "timestamp" else -1.25 if kind == "float32" else 0
                      for field, kind in schema.items()]
            payload = struct.pack("<H", message_id) + struct.pack("<" + "".join(codes[kind][1] for kind in schema.values()), *values)
        formats.append(ulog_message("F", definition.encode("ascii")))
        subscriptions.append(ulog_message("A", struct.pack("<BH", 0, message_id) + name.encode("ascii")))
        samples.append(ulog_message("D", payload))
    for part in (*formats, *subscriptions, *samples):
        data.extend(part)
    return bytes(data)


class HoverAircraftTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.registry = PluginRegistry()
        for specification in get_profiles():
            self.registry.register(specification)
        self.runner = ParserRunner(self.registry)

    def run_bytes(self, profile, payload, *, name="record.bin", provisional=False):
        path = self.directory / (str(uuid4()) + ".bin")
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        file = TargetFile(uuid4(), uuid4(), "/" + name, "primary", True, path, digest, digest,
                          source_platform="aircraft")
        target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.aircraft." + profile, "1", "READY", (file,))
        if provisional:
            records = []
            with self.runner.stream(target) as stream:
                records.extend(stream)
            return stream.result, tuple(records)
        return self.runner.run(target)

    @staticmethod
    def values(record):
        return {item.field_path: item.value for item in record.fields if item.value_state in {"present", "null"}}

    def test_ulog_all_five_datasets_preserve_types_clock_and_axes(self):
        records = []
        for dataset in ("sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"):
            result = self.run_bytes("ffc_" + dataset, ffc_ulog())
            self.assertEqual(result.status, "SUCCEEDED")
            self.assertEqual(len(result.records), 1)
            records.extend(result.records)
        gps, fusion, *_ = records
        gps_fields = {item.field_path: item for item in gps.fields}
        self.assertEqual(gps_fields["timestamp"].value, 2 ** 53 + 1)
        self.assertEqual(gps_fields["lat"].data_type, "float64")
        self.assertEqual(gps_fields["height"].data_type, "float32")
        self.assertEqual(gps_fields["veld"].value, 2.5)
        self.assertEqual(self.values(fusion)["position_z"], -5.0)
        self.assertEqual(gps.locator["dataset"], "sensor_gps")
        self.assertNotIn("byte_offset", gps.locator)

    def test_ulog_schema_and_missing_datasets_are_not_successful_zero_results(self):
        for payload, expected in ((ffc_ulog(wrong_lat_type=True), "UNSUPPORTED_FORMAT"),
                                  (ffc_ulog(missing_lat=True), "PARSE_MISSING_FIELD"),
                                  (b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 100), "PARSE_MISSING_DATASET")):
            with self.subTest(expected=expected):
                result = self.run_bytes("ffc_sensor_gps", payload)
                self.assertEqual(result.status, "FAILED")
                self.assertEqual(result.diagnostics[-1].code, expected)
                self.assertEqual(result.produced_record_count, 0)

    def test_captain_datasets_keep_raw_channels_integer_flags_and_scalar_bbox_array(self):
        results = [self.run_bytes(name, captain_ulog()) for name in (
            "captain_rc_recv_info", "captain_tracker_frame", "captain_tracker_fusion_info")]
        self.assertTrue(all(item.status == "SUCCEEDED" for item in results))
        self.assertEqual([len(item.records) for item in results], [1, 1, 1])
        receiver = self.values(results[0].records[0])
        self.assertEqual(receiver["raw_thrust"], -1.25)
        self.assertEqual(receiver["convert_thrust"], -1.25)
        frame = {item.field_path: item for item in results[1].records[0].fields}
        self.assertEqual((frame["tracking_valid"].data_type, frame["tracking_valid"].value), ("int8", 0))
        fusion = self.values(results[2].records[0])
        self.assertEqual([fusion[f"roi_bboxes[{i}]"] for i in range(15)], list(range(-7, 8)))
        self.assertEqual(fusion["roi_targets_count"], 3)
        self.assertNotIn("bbox", fusion)

    def test_serial_keys_are_individual_original_occurrences(self):
        payload = b"hover=X1=A\nboard=board-1\nhover=X2\n"
        result = self.run_bytes("serial", payload, name="hover.sn")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual([record.fields[0].value for record in result.records], ["X1=A", "board-1", "X2"])
        self.assertEqual([record.fields[0].occurrence for record in result.records], [0, 0, 1])
        for record in result.records:
            location = record.fields[0].locator
            self.assertEqual(payload[location["byte_offset"]:location["byte_offset"] + location["byte_length"]].decode(), record.fields[0].value)

    def test_sidecar_strings_numeric_auxiliary_and_errors_remain_separate(self):
        values = {name: "raw" for name in SIDECAR_KEYS}
        values.update(VideoPath="/media/clip.MP4", StartSystime="2026-10-14 13:05:06.123", VideoWidth=" 1920 ",
                      VideoHeight="bad", VideoFPS="6e1", Duration=" 1234 ms ", TotalFrameCount="0")
        payload = "\n".join(name + ":" + value for name, value in values.items()).encode()
        result, records = self.run_bytes("video_sidecar", payload, provisional=True)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(len(records), 27)
        self.assertEqual(result.produced_record_count, 27)
        rows = {record.fields[0].field_path: record for record in records}
        self.assertEqual(self.values(rows["VideoWidth"])["VideoWidth"], " 1920 ")
        self.assertEqual(self.values(rows["VideoWidth"])["__parsed.VideoWidth.value"], 1920)
        self.assertEqual(self.values(rows["VideoFPS"])["__parsed.VideoFPS.value"], 60.0)
        self.assertEqual(self.values(rows["Duration"])["__parsed.Duration.value"], 1234)
        self.assertEqual(self.values(rows["Duration"])["__parsed.Duration.unit"], "ms")
        self.assertEqual(self.values(rows["VideoPath"])["__parsed.video_path_basename"], "clip.MP4")
        bad = next(item for item in rows["VideoHeight"].fields if item.field_path == "__parsed.VideoHeight.value")
        self.assertEqual(bad.value_state, "unreadable")
        self.assertEqual(bad.diagnostic.code, "INVALID_NUMERIC_TOKEN")

    def test_empty_basename_and_unsupported_duration_preserve_originals(self):
        result, records = self.run_bytes("video_sidecar", b"VideoPath:/media/\nStartSystime:clock\nDuration:5s\n", provisional=True)
        self.assertEqual(result.status, "FAILED")
        basename = records[0].fields[1]
        self.assertEqual((basename.field_path, basename.value_state), ("__parsed.video_path_basename", "absent"))
        self.assertEqual(self.values(records[-1])["Duration"], "5s")
        self.assertEqual(records[-1].fields[1].value_state, "unreadable")

    def test_waypoint_types_raw_cells_and_strict_header_conditions(self):
        result = self.run_bytes("waypoint", b"t,x,y,z,yaw\n 001 ,1.5,-0,3e1,0\n")
        self.assertEqual(result.status, "SUCCEEDED")
        row = self.values(result.records[0])
        self.assertEqual((row["t"], row["x"], row["z"]), (1, 1.5, 30.0))
        t = next(item for item in result.records[0].fields if item.field_path == "t")
        self.assertEqual(t.context["raw_text"], " 001 ")
        self.assertEqual(row["__parsed.record_role"], "waypoint")
        for payload in (b"1,2,3,4,5\n", b"t,x,x,z,yaw\n1,2,3,4,5\n", b"t,x,y,z,yaw\n1,2,3,4\n"):
            with self.subTest(payload=payload):
                self.assertEqual(self.run_bytes("waypoint", payload).status, "FAILED")

    def test_blank_waypoint_coordinates_are_missing_without_hiding_invalid_numbers(self):
        result = self.run_bytes("waypoint", b"t,x,y,z,yaw\n1,, \t,3,0\n")
        self.assertEqual(result.status, "SUCCEEDED")
        fields = {item.field_path: item for item in result.records[0].fields}
        self.assertEqual(fields["x"].value_state, "absent")
        self.assertEqual(fields["y"].value_state, "absent")
        self.assertEqual(fields["x"].context["raw_text"], "")
        self.assertEqual(fields["y"].context["raw_text"], " \t")
        self.assertEqual(fields["z"].value, 3.0)
        invalid = self.run_bytes("waypoint", b"t,x,y,z,yaw\n1,invalid,2,3,0\n")
        self.assertEqual(invalid.status, "FAILED")

    def test_media_trajectory_does_not_use_waypoint_rules(self):
        payload = b"utc_time,presentation_time,flight_time,altitude,source,gps_status,latitude,longitude,flight_speed,flight_distance\n1000,1,2,3,gnss,good,37.5,127,4,5\n"
        result = self.run_bytes("trajectory", payload)
        self.assertEqual(result.status, "SUCCEEDED")
        values = self.values(result.records[0])
        self.assertEqual(values["utc_time"], "1000")
        self.assertEqual(values["__parsed.trajectory.utc_time"], 1000)
        self.assertEqual(values["source"], "gnss")
        self.assertEqual(values["__parsed.record_role"], "aircraft_sample")
        self.assertNotIn("t", values)

    def test_media_sqlite_preserves_blob_null_and_large_identifiers(self):
        path = self.directory / "media.sqlite"
        connection = sqlite3.connect(path)
        columns = ",".join('"' + name + '"' for name in MEDIA_COLUMNS)
        connection.execute("CREATE TABLE MEDIADATA (" + columns + ")")
        values = [None] * len(MEDIA_COLUMNS)
        for name, value in {"uuid": "uuid-original", "cameradata": b"\x00\xff", "sid": 2 ** 60 + 1,
                            "gid": 2 ** 60 + 2, "createtime": 1700000000, "dtf": 0}.items():
            values[MEDIA_COLUMNS.index(name)] = value
        connection.execute("INSERT INTO MEDIADATA VALUES(" + ",".join("?" for _ in values) + ")", values)
        connection.execute("CREATE TABLE MEDIATOTAL(video,picture,userid)")
        connection.execute("INSERT INTO MEDIATOTAL VALUES(74,2,'NO_USER')")
        connection.commit()
        connection.close()
        result = self.run_bytes("media_db", path.read_bytes())
        self.assertEqual(result.status, "SUCCEEDED")
        media, total = result.records
        observed = self.values(media)
        self.assertEqual(observed["MEDIADATA.cameradata"], b"\x00\xff")
        self.assertEqual(observed["MEDIADATA.sid"], 2 ** 60 + 1)
        self.assertIsNone(observed["MEDIADATA.userid"])
        self.assertEqual(observed["MEDIADATA.dtf"], 0)
        self.assertEqual(observed["__parsed.media_time_semantics"], "unconfirmed")
        self.assertEqual(self.values(total)["MEDIATOTAL.video"], 74)

    def test_config_empty_absent_false_and_repeated_properties_are_distinct(self):
        payload = b'''unit_info { version: "v1.0.0" }
captain_trajectory_settings {
 follow_settings { trajectory_params { dynamic_control_enable: false } }
 gold_follow_settings { trajectory_params {} }
 manual_settings { trajectory_params { other_setting: 1 } }
 public_settings { gesture_return_enable: true }
 public_settings { gesture_return_enable: false }
}
'''
        result = self.run_bytes("trajectory_settings", payload)
        self.assertEqual(result.status, "SUCCEEDED")
        properties = [record.fields[0] for record in result.records]
        values = {item.field_path: item.value for item in properties if item.value_state in {"present", "null"}}
        self.assertIs(values["captain_trajectory_settings.follow_settings.trajectory_params.dynamic_control_enable"], False)
        self.assertEqual(dict(values["captain_trajectory_settings.gold_follow_settings.trajectory_params"]), {})
        self.assertNotIn("captain_trajectory_settings.manual_settings.trajectory_params.dynamic_control_enable", values)
        repeated = [item for item in properties if item.field_path.endswith("gesture_return_enable")]
        self.assertEqual([item.value for item in repeated], [True, False])
        self.assertEqual([item.occurrence for item in repeated], [0, 1])
        missing = [item for item in properties if item.field_path.endswith("detect_exit_gesture")]
        self.assertEqual([item.value_state for item in missing], ["absent", "absent"])
        wrong, raw = self.run_bytes("trajectory_settings", b"unit_info { version: 1 }", provisional=True)
        self.assertEqual(wrong.status, "FAILED")
        self.assertEqual(raw[0].fields[0].value_state, "unreadable")

    def test_config_missing_fields_keep_declaration_order_across_hash_seeds(self):
        payload = b'''unit_info { version: "v1" }
captain_trajectory_settings {
 public_settings {}
 public_settings { detect_exit_gesture: false gesture_return_enable: true }
}
'''
        result = self.run_bytes("trajectory_settings", payload)
        self.assertEqual(result.status, "SUCCEEDED")
        observed = [(item.fields[0].field_path.rsplit(".", 1)[-1], item.fields[0].value_state,
                     item.fields[0].occurrence) for item in result.records]
        self.assertEqual(observed, [("version", "present", 0),
                                    ("gesture_return_enable", "absent", 0),
                                    ("detect_exit_gesture", "absent", 0),
                                    ("detect_exit_gesture", "present", 1),
                                    ("gesture_return_enable", "present", 1)])
        script = '''import json
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from plugins.hover_x1_pro.parsing.aircraft import _config
text = %r
locator = {"kind": "text", "byte_offset": 0, "byte_length": len(text.encode()),
           "line_start": 1, "line_end": text.count("\\n") + 1}
record = ReadRecord((ParsedField("text", text, data_type="string", locator=locator),), locator)
print(json.dumps([(item.source_sequence, item.fields[0].field_path,
                   item.fields[0].value_state, item.fields[0].occurrence)
                  for item in _config(record)]))
''' % payload.decode()
        outputs = []
        for seed in ("1", "2", "3"):
            completed = subprocess.run([sys.executable, "-c", script],
                                       env={**os.environ, "PYTHONHASHSEED": seed},
                                       capture_output=True, text=True, check=True)
            outputs.append(json.loads(completed.stdout))
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], outputs[2])
        self.assertEqual([item[0] for item in outputs[0]], list(range(len(observed))))
        self.assertEqual([(item[1].rsplit(".", 1)[-1], item[2], item[3]) for item in outputs[0]], observed)

    def test_captain_states_and_missions_keep_exact_names_and_order(self):
        prefix = "[12.5 2026-10-14 01:02:03] [I|Captain]: "
        payload = "\n".join(prefix + body for body in (
            "Report captain info(idle {} landing {})",
            "Detected fc state changed to FLIGHT_CONTROL_STATE_TAKEING_OFF",
            "Enter Mission: TakeOffMission",
            "BT TakeOffMission halt status: canceled",
        )).encode()
        result = self.run_bytes("app_log", payload, name="captain.log")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 4)
        first = self.values(result.records[0])
        self.assertEqual(first["__parsed.state_branches[0].name"], "idle")
        self.assertEqual(first["__parsed.state_branches[0].selection"], "ambiguous")
        self.assertEqual(first["__parsed.state_branches[1].selection"], "ambiguous")
        self.assertEqual(self.values(result.records[1])["state"], "FLIGHT_CONTROL_STATE_TAKEING_OFF")
        self.assertEqual(self.values(result.records[3])["status"], "canceled")
        for record in result.records:
            self.assertEqual(self.values(record)["__parsed.log.elapsed_token"], "12.5")
            self.assertEqual(self.values(record)["__parsed.log.clock"], "2026-10-14 01:02:03")

    def test_rpc_empty_false_and_similar_message_names_do_not_collapse(self):
        prefix = "[12.5 2026-10-14 01:02:03] [I|RPC]: "
        payload = "\n".join(prefix + body for body in (
            "[rpc] id: 1 takeoff_request {}",
            "[rpc] id: 1 support_takeoff_request {}",
            "[rpc] id: 1 abort_flight_new_response: false",
        )).encode()
        result = self.run_bytes("app_log", payload, name="control_engine.log")
        self.assertEqual(result.status, "SUCCEEDED")
        rows = [self.values(record) for record in result.records]
        self.assertEqual([row["__parsed.rpc[0].message_name"] for row in rows],
                         ["takeoff_request", "support_takeoff_request", "abort_flight_new_response"])
        self.assertEqual(rows[0]["__parsed.rpc[0].payload"], {})
        self.assertEqual(rows[1]["__parsed.rpc[0].support"], "unsupported")
        self.assertIs(rows[2]["__parsed.rpc[0].payload"], False)
        self.assertEqual([row["id"] for row in rows], [1, 1, 1])

    def test_warning_publication_preserves_all_codes_without_false_warning(self):
        payload = b'[1 2026-10-14 01:02:03] [I|E]: PublishToModules: module_id: M events { events { id: EVENT_ID_HEARTBEAT } events { id: EVENT_ID_FORCE_LAND_STORAGE_FULL } events { id: NEW_UNKNOWN } }\n'
        result = self.run_bytes("app_log", payload, name="exception_manager.log")
        self.assertEqual(result.status, "SUCCEEDED")
        record = result.records[0]
        codes = [item.value for item in record.fields if item.field_path.endswith(".id")]
        self.assertEqual(codes, ["EVENT_ID_HEARTBEAT", "EVENT_ID_FORCE_LAND_STORAGE_FULL", "NEW_UNKNOWN"])
        self.assertEqual([item.value for item in record.fields if item.field_path == "__parsed.warning_class"],
                         ["non_warning", "warning", "unconfirmed"])
        self.assertEqual([item.value for item in record.fields if item.field_path == "__parsed.warning.code"],
                         ["EVENT_ID_FORCE_LAND_STORAGE_FULL"])

    def test_rpc_req_rep_wrapper_codes_are_separate_from_payload_id(self):
        prefix = b'[1 2026-10-14 01:02:03] [I|RPC]: '
        payload = prefix + b'[rpc] Req:52 Rep:62 - {id: 3 get_activate_state_response { timestamp: 0 manufacture_info { sn: "SYNTHETIC" hw_version: "board\\n" } device_lock_status: false }}. spent time:82\n'
        result = self.run_bytes("app_log", payload, name="control_engine.log")
        self.assertEqual(result.status, "SUCCEEDED")
        values = self.values(result.records[0])
        self.assertEqual((values["request_code"], values["response_code"], values["id"]), (52, 62, 3))
        self.assertEqual(values["get_activate_state_response.manufacture_info.hw_version"], "board\n")
        self.assertIs(values["get_activate_state_response.device_lock_status"], False)
        self.assertEqual(values["__parsed.rpc[0].direction"], "response")
        self.assertEqual(result.records[0].context["structure"]["message_kind"], "get_activate_state_response")

    def test_explicit_rpc_print_omission_preserves_missing_payload_and_source_warning(self):
        prefix = b'[1 2026-09-14 19:05:06] [I|InterfaceWifi]: [rpc] Req:50 Rep:60 - '
        body = b'data length too long: 6579, ignore print. spent time:251\n'
        result = self.run_bytes("app_log", prefix + body, name="control_engine.log")
        self.assertEqual(result.status, "SUCCEEDED")
        record, = result.records
        self.assertEqual(record.context["structure"]["message_kind"], "rpc_payload_omitted")
        omitted, = [item for item in record.fields if item.field_path == "__parsed.rpc_omitted_payload"]
        self.assertEqual(omitted.value_state, "absent")
        self.assertEqual(omitted.diagnostic.code, "PARSE_MISSING_FIELD")
        self.assertEqual(omitted.diagnostic.severity, "warning")
        self.assertNotIn("__parsed.rpc[0].payload", self.values(record))
        self.assertNotIn("__parsed.log.body", self.values(record))
        invalid = self.run_bytes("app_log", prefix + b'data length too long: missing\n', name="control_engine.log")
        self.assertEqual(invalid.status, "FAILED")

    def test_complete_rpc_accepts_verified_eof_nul_and_preserves_padding_source(self):
        payload = b'[1 2026-10-14 01:02:03] [I|RPC]: [rpc] Req:52 Rep:62 - {id: 3 takeoff_response {}}. spent time:0\n' + b'\0' * 8
        result, records = self.run_bytes("app_log", payload, name="control_engine.log", provisional=True)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.produced_record_count, 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(self.values(records[0])["__parsed.rpc[0].message_name"], "takeoff_response")
        self.assertNotIn("__parsed.log.body", self.values(records[0]))
        self.assertFalse(result.diagnostics)
        padding = records[0].context["eof_padding"]
        self.assertNotIn("raw_bytes", padding)
        self.assertEqual(padding["locator"]["byte_offset"], len(payload) - 8)
        self.assertEqual(padding["locator"]["byte_length"], 8)
        self.assertEqual(padding["policy"], EOF_NUL_POLICY)
        self.assertEqual(padding["source_size"], len(payload))
        self.assertIs(padding["verified_eof"], True)
        self.assertEqual(next(self.directory.glob("*.bin")).read_bytes(), payload)

    def test_bluetooth_omitted_rpc_without_timing_keeps_later_records(self):
        first = b'[462015.797 2026-10-19 14:18:04] [I|InterfaceBT]: [rpc] Req:800 - data length too long: 2120, ignore print\n'
        last = b'[462016.027 2026-10-19 14:18:04] [I|FC]: Detected fc state changed to FLIGHT_CONTROL_STATE_ARM\n'
        result = self.run_bytes('app_log', first + last, name='control_engine.log')
        self.assertEqual(result.status, 'SUCCEEDED')
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.records[1].locator['byte_offset'], len(first))
        missing = next(item for item in result.records[0].fields if item.field_path == '__parsed.rpc_omitted_payload')
        self.assertEqual(missing.value_state, 'absent')
        self.assertEqual(missing.diagnostic.severity, 'warning')
        self.assertNotIn('__parsed.rpc[0].payload', self.values(result.records[0]))

    def test_complete_tracker_terminal_keeps_padding_location_without_binary_copy(self):
        prefix = b'[150671.291 2026-10-30 14:18:46] [I|TargetTracker]: '
        body = b'After Bytetrack, primary_traj: [0x7f7c38f460], trace_state: 3, end_frame: 3091, ave_roi: 610, 472, 640, 562\n'
        result = self.run_bytes('app_log', prefix + body + b'\0' * 750, name='track_manager.log')
        self.assertEqual(result.status, 'SUCCEEDED')
        item, = result.records
        self.assertEqual(item.context['eof_padding']['byte_length'], 750)
        self.assertNotIn('raw_bytes', item.context['eof_padding'])
        for invalid in (prefix + body[:-2] + b'\0' * 750, prefix + body + b'\0bad'):
            self.assertEqual(self.run_bytes('app_log', invalid, name='track_manager.log').status, 'FAILED')

    def test_control_complete_terminal_messages_preserve_verified_eof_padding(self):
        examples = (
            (b'Camera', b'camera nn_recv :40'),
            (b'Captain', b'Send request command to Captain: {id: CAPTAIN_REQ_ID_START_VIDEO start_or_stop_video: false}'),
        )
        for module, body in examples:
            prefix = b'[1 2026-10-30 14:18:46] [I|' + module + b']: '
            with self.subTest(module=module):
                result = self.run_bytes("app_log", prefix + body + b'\n' + b'\0' * 64, name="control_engine.log")
                self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
                record, = result.records
                self.assertEqual(record.context["eof_padding"]["byte_length"], 64)
                self.assertNotIn("__parsed.log.body", self.values(record))
                for suffix in (b'\0bad', b'\0\n' + prefix + body + b'\n'):
                    self.assertEqual(self.run_bytes("app_log", prefix + body + b'\n' + suffix,
                                                   name="control_engine.log").status, "FAILED")
        for module, body in ((b'Unknown', examples[0][1]), (b'Captain', examples[1][1][:-1]),
                             (b'Captain', examples[1][1] + b' garbage'), (b'Camera', b'camera nn_recv :')):
            payload = b'[1 2026-10-30 14:18:46] [I|' + module + b']: ' + body + b'\n' + b'\0' * 64
            self.assertEqual(self.run_bytes("app_log", payload, name="control_engine.log").status, "FAILED")

    def test_captain_complete_terminal_messages_preserve_verified_eof_padding(self):
        examples = (
            (b'FC', b'Detected fc state changed to FLIGHT_CONTROL_STATE_DISARM'),
            (b'GetGearAction', b'dial_position: [1] mission_type: [HOVER] enable_tracking: [1]'),
        )
        for module, body in examples:
            prefix = b'[1 2026-10-30 14:18:46] [I|' + module + b']: '
            with self.subTest(module=module):
                result = self.run_bytes("app_log", prefix + body + b'\n' + b'\0' * 1115, name="captain.log")
                self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
                record, = result.records
                self.assertEqual(record.context["eof_padding"]["byte_length"], 1115)
                self.assertNotIn("__parsed.log.body", self.values(record))
                for suffix in (b'\0bad', b'\0\n' + prefix + body + b'\n'):
                    malformed = self.run_bytes("app_log", prefix + body + b'\n' + suffix, name="captain.log")
                    self.assertEqual(malformed.status, "FAILED")
        invalid = b'[1 2026-10-30 14:18:46] [I|Unknown]: dial_position: [1] mission_type: [HOVER] enable_tracking: [1]\n' + b'\0' * 8
        self.assertEqual(self.run_bytes("app_log", invalid, name="captain.log").status, "FAILED")

    def test_exception_numeric_annotations_remain_raw_and_do_not_become_warning_events(self):
        payload = b'[1 2026-10-14 01:02:03] [I|Publisher]: PublishToModules: { module_id: MODULE_ID_EM exceptions { exceptions { error_code: 131521(0x201c1 MODULE_ID_FC VNS_DATA_NOT_UPDATE) domains: DOMAIN_TAKEOFF } exceptions { error_code: 465920(0x71c00 MODULE_ID_VIO VIO_CAMERA_NOT_UPDATE) domains: DOMAIN_TAKEOFF } } events { events { id: EVENT_ID_HEARTBEAT } events { id: EVENT_ID_FORCE_LAND_STORAGE_FULL } } }\n'
        result = self.run_bytes("app_log", payload, name="exception_manager.log")
        self.assertEqual(result.status, "SUCCEEDED")
        record = result.records[0]
        errors = [item for item in record.fields if item.field_path.endswith(".error_code")]
        self.assertEqual([item.value for item in errors], [131521, 465920])
        self.assertEqual([item.data_type for item in errors], ["int", "int"])
        self.assertIn("VNS_DATA_NOT_UPDATE", errors[0].context["numeric_annotation"])
        self.assertNotIn("raw_text", errors[0].context)
        for item in errors:
            location = item.locator
            self.assertEqual(payload[location["byte_offset"]:location["byte_offset"] + location["byte_length"]].decode(),
                             str(item.value) + item.context["numeric_annotation"])
        self.assertEqual([item.value for item in record.fields if item.field_path == "__parsed.warning.code"],
                         ["EVENT_ID_FORCE_LAND_STORAGE_FULL"])

    def test_complete_publication_accepts_verified_eof_nul_and_preserves_padding_source(self):
        payload = b'[1 2026-10-14 01:02:03] [I|Publisher]: PublishToModules: { module_id: MODULE_ID_EM events { events { id: EVENT_ID_HEARTBEAT } } }\n' + b'\0' * 9
        result, records = self.run_bytes("app_log", payload, name="exception_manager.log", provisional=True)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.produced_record_count, 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(self.values(records[0])["events.events[0].id"], "EVENT_ID_HEARTBEAT")
        self.assertNotIn("__parsed.log.body", self.values(records[0]))
        self.assertFalse(result.diagnostics)
        padding = records[0].context["eof_padding"]
        self.assertNotIn("raw_bytes", padding)
        self.assertEqual(padding["locator"]["byte_offset"], len(payload) - 9)
        self.assertEqual(padding["locator"]["byte_length"], 9)
        self.assertEqual(padding["byte_offset"], len(payload) - 9)
        self.assertEqual(padding["byte_length"], 9)

    def test_eof_padding_is_only_on_final_record_with_utf8_byte_offsets(self):
        prefix = '[1 2026-10-14 01:02:03] [I|RPC]: [rpc] '
        first = prefix + '{takeoff_request {}}\n'
        last = prefix + 'Req:52 Rep:62 - {get_activate_state_response {manufacture_info {sn:"가나다"}}}. spent time:0\n'
        payload = (first + last).encode("utf-8") + b'\0' * 17
        result = self.run_bytes("app_log", payload, name="control_engine.log")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 2)
        self.assertNotIn("eof_padding", result.records[0].context)
        self.assertFalse(any(item.field_path.startswith("__parsed.eof_padding.") for item in result.records[0].fields))
        record = result.records[1]
        padding = record.context["eof_padding"]
        self.assertEqual((padding["locator"]["byte_offset"], padding["locator"]["byte_length"]), (len(payload) - 17, 17))
        self.assertNotIn("raw_bytes", padding)
        self.assertEqual(self.values(record)["get_activate_state_response.manufacture_info.sn"], "가나다")
        self.assertEqual(record.locator["byte_offset"] + record.locator["byte_length"], len(payload) - 17)

    def test_publish_to_app_trace_before_eof_padding_preserves_final_nonzero_record(self):
        prefix = b'[1 2026-10-22 01:27:26] [I|Publisher]: '
        normal = prefix + b'PublishToModules: {module_id: MODULE_ID_FC events {events {id:EVENT_ID_HEARTBEAT}}}\n'
        final = prefix + b'PublishToApp: {error { }} Size: 2\n'
        payload = normal * 20 + final + b'\0' * 81
        result = self.run_bytes("app_log", payload, name="exception_manager.log")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 21)
        self.assertFalse(result.diagnostics)
        last = result.records[-1]
        self.assertEqual(last.context["structure"]["message_kind"], "unselected_message")
        self.assertNotIn("__parsed.log.body", self.values(last))
        self.assertEqual(last.locator["byte_offset"], len(normal) * 20)
        self.assertEqual(last.locator["byte_length"], len(final))
        padding = last.context["eof_padding"]
        self.assertEqual((padding["byte_offset"], padding["byte_length"]), (len(payload) - 81, 81))
        self.assertNotIn("raw_bytes", padding)
        self.assertEqual(next(self.directory.glob("*.bin")).read_bytes(), payload)

    def test_publish_to_app_padding_requires_complete_payload_size_and_known_scope(self):
        prefix = b'[1 2026-10-22 01:27:26] [I|Publisher]: '
        cases = (
            b'PublishToApp: {error { } Size: 2\n',
            b'PublishToApp: {error: } Size: 2\n',
            b'PublishToApp: {error { }}\n',
            b'PublishToApp: {error { }} Size: missing\n',
            b'PublishToApp: {error { }} Size: 2 trailing-junk\n',
            b'PublishToApp: {error { }} Size: 2',
            b'UnknownTrace: {error { }} Size: 2\n',
        )
        for body in cases:
            with self.subTest(body=body):
                result = self.run_bytes("app_log", prefix + body + b'\0' * 81, name="exception_manager.log")
                self.assertEqual(result.status, "FAILED")
        valid = prefix + b'PublishToApp: {error { }} Size: 2\n' + b'\0' * 81
        self.assertEqual(self.run_bytes("app_log", valid, name="control_engine.log").status, "FAILED")

    def test_nonterminal_mixed_embedded_and_unfinished_nul_ranges_still_fail(self):
        prefix = b'[1 2026-10-14 01:02:03] [I|RPC]: '
        complete = prefix + b'[rpc] Req:52 Rep:62 - {takeoff_response {}}. spent time:0\n'
        cases = {
            "missing_lf": complete[:-1] + b'\0' * 8,
            "mixed_tail": complete + b'\0\0not-padding',
            "internal_block": complete + b'\0\0\n' + complete,
            "embedded_rpc_byte": prefix + b'[rpc] Req:52 - {future_request {value:"a\0b"}}\n',
            "unfinished_rpc": prefix + b'[rpc] Req:52 - {takeoff_request {}\n' + b'\0' * 8,
            "unselected_message": prefix + b'unselected trace\n' + b'\0' * 8,
        }
        for name, payload in cases.items():
            with self.subTest(name=name):
                result, records = self.run_bytes("app_log", payload, name="control_engine.log", provisional=True)
                self.assertEqual(result.status, "FAILED")
                self.assertTrue(result.diagnostics)
                self.assertFalse(any("eof_padding" in record.context for record in records))
        publication = prefix + b'PublishToModules: {events {events {id:EVENT_ID_HEARTBEAT}}\n' + b'\0' * 8
        self.assertEqual(self.run_bytes("app_log", publication, name="exception_manager.log").status, "FAILED")

    def test_eof_nul_policy_is_scoped_to_known_filename_and_message_kind(self):
        rpc = b'[1 2026-10-14 01:02:03] [I|RPC]: [rpc] Req:52 Rep:62 - {takeoff_response {}}. spent time:0\n' + b'\0' * 8
        publication = b'[1 2026-10-14 01:02:03] [I|Publisher]: PublishToModules: {events {events {id:EVENT_ID_HEARTBEAT}}}\n' + b'\0' * 8
        for filename, payload in (("captain.log", rpc), ("other.log", rpc), ("exception_manager.log", rpc),
                                  ("control_engine.log", publication), ("camera_service.log", publication)):
            with self.subTest(filename=filename, body=payload[:40]):
                result = self.run_bytes("app_log", payload, name=filename)
                self.assertEqual(result.status, "FAILED")
        self.assertEqual(self.run_bytes("app_log", b'\0' * 32, name="control_engine.log").status, "FAILED")

    def test_padding_requires_trusted_source_size_and_actual_complete_record_range(self):
        text = '[1 2026-10-14 01:02:03] [I|RPC]: [rpc] Req:52 Rep:62 - {takeoff_response {}}. spent time:0\n' + '\0' * 8
        size = len(text.encode("utf-8"))
        location = {"kind": "text", "byte_offset": 0, "byte_length": size, "line_start": 1, "line_end": 2}
        for source_size, original_length, profile_key in ((None, size, "hover.x1_pro.aircraft.app_log"),
                (size + 20, size, "hover.x1_pro.aircraft.app_log"),
                (size, size - 1, "hover.x1_pro.aircraft.app_log"),
                (size, size, "other.model.aircraft.app_log")):
            with self.subTest(source_size=source_size, original_length=original_length, profile_key=profile_key):
                original_location = {**location, "byte_length": original_length}
                record = ReadRecord((ParsedField("text", text, locator=original_location),), location)
                context = DecoderContext(uuid4(), uuid4(), uuid4(), uuid4(), "primary", "control_engine.log",
                                         profile_key, "1", "source_file", source_size=source_size)
                with self.assertRaises(ParserError):
                    tuple(_aircraft_log(record, context))

    def test_same_line_prefixes_and_truncation_keep_real_ranges(self):
        prefix = "[1 2026-10-14 01:02:03] [I|C]: "
        payload = (prefix + "Enter Mission: IdleMission " + prefix + "Enter Mission: LandMission\n").encode()
        result = self.run_bytes("app_log", payload, name="captain.log")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 2)
        self.assertEqual([record.locator["message_index"] for record in result.records], [0, 1])
        broken = self.run_bytes("app_log", (prefix + "Report captain info(idle {\n").encode(), name="captain.log")
        self.assertEqual(broken.status, "FAILED")
        self.assertEqual(broken.diagnostics[-1].code, "PARSE_TRUNCATED_RECORD")
        prefix_only = self.run_bytes("app_log", b"[239655.549 2026-09-14", name="captain.log")
        self.assertEqual(prefix_only.status, "FAILED")
        self.assertEqual(prefix_only.diagnostics[-1].code, "PARSE_TRUNCATED_RECORD")

    def test_detection_items_use_observed_comma_and_ampersand_grammar(self):
        payload = b'[31186.714 2026-10-19 14:32:10] [I|ObjectDetector]: [det(cls score xyxywh)] track-type: 1, 0.86, 653, 1, 843, 228, 191, 228 & other-type: 0, 0.86, 476, 1, 995, 931, 520, 931 & \n'
        result = self.run_bytes("app_log", payload, name="track_manager.log")
        self.assertEqual(result.status, "SUCCEEDED")
        record = result.records[0]
        self.assertEqual([item.value for item in record.fields if item.field_path == "label"], ["track-type", "other-type"])
        self.assertEqual([item.value for item in record.fields if item.field_path == "w"], [191, 520])
        self.assertEqual([item.occurrence for item in record.fields if item.field_path == "score"], [0, 1])
        for item in record.fields:
            if item.field_path == "class_id":
                loc = item.locator
                self.assertEqual(int(payload[loc["byte_offset"]:loc["byte_offset"] + loc["byte_length"]]), item.value)
        extra = payload.replace(b"other-type", b"track-remain-type")
        unconfirmed = self.run_bytes("app_log", extra, name="track_manager.log")
        self.assertEqual(unconfirmed.status, "SUCCEEDED")
        labels = [item for item in unconfirmed.records[0].fields if item.field_path == "label"]
        self.assertEqual(labels[1].value, "track-remain-type")
        self.assertEqual(labels[1].context["label_support"], "unconfirmed")


if __name__ == "__main__":
    unittest.main()
