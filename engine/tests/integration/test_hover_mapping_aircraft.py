"""Verify aircraft correspondence from immutable parsed records to mapped v4."""

from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParsedField, ParsedRecord, ParseExecution, ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.aircraft import get_profiles
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.mapping.aircraft import COMMON_FIELDS, COVERAGE, FOLLOW_SETTING, map_aircraft


LOCATION = {"kind": "text", "line_start": 7, "line_end": 7, "byte_offset": 40, "byte_length": 8}


def raw(path, value, *, kind=None, occurrence=0):
    return replace(field(path, value, LOCATION, kind=kind), occurrence=occurrence)


def record(kind, sources, *, profile="app_log", locator=None, structure=None):
    execution = ParseExecution("hover.x1_pro.aircraft." + profile, "1", "hover_x1_pro", "0.2.0",
                               "hover-raw-v1", "cerberus-parsed-record-draft-v1", "Hover", "X1 Pro")
    return ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), kind, tuple(sources), locator or LOCATION,
                        "hover-raw-v1", platform="aircraft", execution=execution,
                        context={"structure": structure or {}})


def mapped(source):
    mapper = RecordMapper(map_aircraft, run_id=uuid4(), mapping_version="hover-mapping-v1", parser_version="hover-raw-v1")
    result = mapper.map(source, MappingSource("test/source", "a" * 64))
    validate_record(result)
    return result


def values(result, key):
    return [item["raw_value"] for item in result["observations"] if item["common_field"] == key]


class HoverAircraftMappingTests(unittest.TestCase):
    def test_all_54_table_rows_have_explicit_disposition(self):
        self.assertEqual(len(COMMON_FIELDS), 54)
        self.assertEqual(len(set(COMMON_FIELDS)), 54)
        self.assertEqual(set(COVERAGE), set(COMMON_FIELDS))
        self.assertEqual({key for key, value in COVERAGE.items() if value["disposition"] == "unavailable"},
                         {"device_model", "app_id", "app_version", "account_email", "target_detection_state",
                          "gesture_control_available"})
        self.assertEqual({key for key, value in COVERAGE.items() if value["disposition"] == "deferred"},
                         {"target_bbox", "media_endtime"})

    def test_sensor_gps_keeps_values_native_types_and_downward_sign(self):
        source = record("ulog_sample", (raw("lat", 37.123456789, kind="float64"), raw("lon", 127.0, kind="float64"),
                        raw("height", -3.5, kind="float32"), raw("fix_type", 0, kind="uint8"), raw("num_sv", 0, kind="uint8"),
                        raw("veld", 2.5, kind="float32"), raw("timestamp", 100, kind="uint64")),
                        profile="ffc_sensor_gps", locator={"dataset": "sensor_gps", "multi_id": 3, "row_index": 9})
        result = mapped(source)
        self.assertEqual([(item["common_field"], item["raw_value"], item["raw_type"]) for item in result["observations"]],
                     [("raw_boot_elapsed", 100, "uint64"),
                      ("raw_latitude", 37.123456789, "float64"), ("raw_longitude", 127.0, "float64"),
                          ("raw_altitude", -3.5, "float32"), ("raw_position_status", 0, "uint8"),
                          ("raw_satellite_count", 0, "uint8"), ("vertical_speed", 2.5, "float32")])
        self.assertEqual(values(result, "raw_boot_elapsed"), [100])
        self.assertEqual(result["record_ref"]["locator"]["multi_id"], 3)
        self.assertIsNone(result["normalization"])

    def test_drone_fusion_maps_actual_axes_angles_and_velocity_without_swapping(self):
        names = ("position_x", "position_y", "position_z", "roll", "pitch", "yaw", "velocity_x", "velocity_y", "velocity_z")
        source = record("ulog_sample", tuple(raw(path, index - 5.25, kind="float32") for index, path in enumerate(names)),
                        profile="ffc_drone_fusion", locator={"dataset": "drone_fusion", "row_index": 0, "multi_id": 0})
        result = mapped(source)
        self.assertEqual([item["common_field"] for item in result["observations"]],
                         ["raw_position_x", "raw_position_y", "raw_position_z", "roll", "pitch", "yaw",
                          "velocity_x", "velocity_y", "velocity_z"])
        self.assertEqual([item["raw_value"] for item in result["observations"]], [index - 5.25 for index in range(9)])

    def test_status_motor_and_tracking_sources_remain_multiple_independent_observations(self):
        cases = (
            ("fusion_gps", (raw("gps_status", 0, kind="uint8"), raw("filter_gps_valid", 1, kind="uint8"), raw("yaw", -0.25)),
             {"raw_position_status": [0, 1], "heading": [-0.25]}),
            ("sensor_motor", tuple(raw("motor_rpm_" + name, index, kind="uint16") for index, name in
                                    enumerate(("front_left", "back_left", "back_right", "front_right"))),
             {"motor_rpm": [0, 1, 2, 3]}),
            ("TrackerFrame", (raw("tracking_valid", 0, kind="int8"), raw("frame_state", -1, kind="int32")),
             {"tracking_state": [0, -1]}),
        )
        for dataset, sources, expected in cases:
            with self.subTest(dataset=dataset):
                result = mapped(record("ulog_sample", sources, locator={"dataset": dataset, "row_index": 0}))
                for key, expected_values in expected.items():
                    self.assertEqual(values(result, key), expected_values)
                rules = [item["mapping_rule_id"] for item in result["observations"]]
                self.assertEqual(len(set(rules)), len(rules))

    def test_control_commands_are_not_actual_position_or_stick_input(self):
        source = record("ulog_sample", (raw("cmd_source", 0, kind="uint8"), raw("x", 5.0), raw("y", 7.0),
                                        raw("z", -3.0), raw("yaw", -0.5)), profile="ffc_control_captain",
                        locator={"dataset": "control_captain", "row_index": 0})
        result = mapped(source)
        self.assertEqual([item["common_field"] for item in result["observations"]], ["control_source"])
        self.assertEqual(result["observations"][0]["source_semantics"]["code_space"], "control_captain.cmd_source")
        self.assertEqual(len(result["parsed_snapshot"]["fields"]), 5)

    def test_rc_clock_and_raw_converted_channels_are_not_collapsed(self):
        sources = [raw("timestamp", 2**53 + 1, kind="uint64"), raw("control_src_type", -1, kind="int32")]
        for name in ("roll", "pitch", "thrust", "yaw"):
            sources.extend((raw("raw_" + name, 0.0, kind="float32"), raw("convert_" + name, -1.25, kind="float32")))
        result = mapped(record("ulog_sample", sources, profile="captain_rc_recv_info", locator={"dataset": "RCRecvInfo"}))
        self.assertEqual(values(result, "raw_boot_elapsed"), [str(2**53 + 1)])
        self.assertEqual(result["observations"][0]["raw_value_encoding"], "int_decimal")
        for key in ("control_aileron", "control_elevator", "control_throttle", "control_rudder"):
            self.assertEqual(values(result, key), [0.0, -1.25])
            self.assertEqual([item["source_semantics"]["source_channel"] for item in result["observations"]
                              if item["common_field"] == key], ["raw", "converted"])

    def test_waypoint_and_media_trajectory_have_disjoint_time_and_location_rules(self):
        waypoint = mapped(record("waypoint", tuple(raw(path, value) for path, value in
                         (("t", 0), ("x", 1.0), ("y", 2.0), ("z", -3.0), ("yaw", -0.0))), profile="waypoint"))
        self.assertEqual([item["common_field"] for item in waypoint["observations"]],
                         ["raw_position_x", "raw_position_y", "raw_position_z", "yaw"])
        sources = tuple(raw("__parsed.trajectory." + path, value) for path, value in
                        (("utc_time", 0), ("flight_time", 1.25), ("presentation_time", 2), ("flight_speed", -0.0),
                         ("latitude", 37.0), ("longitude", 127.0), ("altitude", 9)))
        trajectory = mapped(record("trajectory_sample", sources, profile="trajectory"))
        self.assertEqual([item["common_field"] for item in trajectory["observations"]],
                         ["raw_sample_time", "raw_flight_elapsed", "raw_log_elapsed", "raw_latitude", "raw_longitude", "raw_altitude"])
        self.assertEqual([item["raw_value"] for item in trajectory["observations"]], [0, 1.25, 2, 37.0, 127.0, 9])
        self.assertTrue(any(item["code"] == "MAPPING_ON_HOLD"
                            for item in trajectory["issues"]))

    def test_follow_setting_and_runtime_capability_keep_false_and_different_scopes(self):
        setting = mapped(record("config_property", (raw(FOLLOW_SETTING, False),), profile="trajectory_settings"))
        runtime = mapped(record("aircraft_message", (raw("heartbeat_info_response.can_dynamic_control.can_dynamic_control", False),),
                                structure={"message_kind": "heartbeat_info_response", "wrapper": "[rpc]"}))
        self.assertEqual(values(setting, "manual_control_enabled"), [False])
        self.assertEqual(values(runtime, "manual_control_enabled"), [False])
        self.assertEqual(setting["observations"][0]["source_semantics"]["scope"], "stored_follow_setting")
        self.assertEqual(runtime["observations"][0]["source_semantics"]["scope"], "runtime_capability")
        other = mapped(record("config_property", (raw(FOLLOW_SETTING.replace("follow_settings", "hover_settings"), True),
                              raw("captain_trajectory_settings.public_settings.gesture_return_enable", True)),
                              profile="trajectory_settings"))
        self.assertEqual(other["observations"], [])

    def test_serial_sidecar_and_acquired_media_use_only_parsed_auxiliary_names(self):
        serial = mapped(record("key_value", (raw("hover", ""), raw("board", "secret")), profile="serial"))
        self.assertEqual(values(serial, "aircraft_sn"), [""])
        sidecar = mapped(record("sidecar_property", (raw("VideoPath", "/device/video/a.mp4"),
                                 raw("__parsed.video_path_basename", "a.mp4"), raw("TrajectoryMode", "follow"),
                                 raw("StartSystime", "2026-10-19 14:32:10.123")), profile="video_sidecar"))
        self.assertEqual(values(sidecar, "file_name"), ["a.mp4"])
        self.assertEqual(values(sidecar, "file_path"), ["/device/video/a.mp4"])
        self.assertEqual(values(sidecar, "media_starttime"), ["2026-10-19 14:32:10.123"])
        no_aux = mapped(record("sidecar_property", (raw("VideoPath", "/device/video/a.mp4"),), profile="video_sidecar"))
        self.assertEqual(values(no_aux, "file_name"), [])
        acquired = mapped(record("input_metadata", (raw("__parsed.acquired_media_name", "still.jpg"),
                                  raw("__parsed.acquired_media_path", ".mediathumb/still.jpg"),
                                  raw("__parsed.acquired_media_type", "image/jpeg")), profile="acquired_media",
                                  structure={"media_role": "acquired_thumbnail"}))
        self.assertEqual([item["common_field"] for item in acquired["observations"]], ["file_name", "file_path", "media_type"])
        self.assertEqual(values(acquired, "media_id"), [])

    def test_sqlite_code_null_and_unconfirmed_endtime_are_not_reinterpreted(self):
        source = record("sqlite_row", (raw("MEDIADATA.uuid", "raw-id"), raw("MEDIADATA.path", None),
                        raw("MEDIADATA.type", 0, kind="int"), raw("MEDIADATA.createtime", 0)), profile="media_db",
                        locator={"table": "MEDIADATA", "rowid": 4})
        result = mapped(source)
        self.assertEqual(values(result, "media_id"), ["raw-id"])
        self.assertEqual(values(result, "file_path"), [None])
        self.assertEqual(values(result, "media_type"), [0])
        self.assertEqual(values(result, "media_endtime"), [])
        self.assertEqual(result["issues"][0]["code"], "MAPPING_ON_HOLD")
        self.assertEqual(result["mapping_status"], "mapped")
        null_uuid = mapped(record("sqlite_row", (raw("MEDIADATA.uuid", None),), profile="media_db",
                                 locator={"table": "MEDIADATA", "rowid": 1}))
        self.assertEqual(null_uuid["observations"], [])
        self.assertEqual(null_uuid["issues"][0]["code"], "MAPPING_SOURCE_NULL")
        aggregate = mapped(record("sqlite_row", (raw("MEDIATOTAL.video", 50),), profile="media_db",
                                 locator={"table": "MEDIATOTAL", "rowid": 1}))
        self.assertEqual(aggregate["observations"], [])

    def test_captain_state_requires_same_parent_and_single_selection(self):
        sources = tuple(raw("__parsed.state_branches[0]." + name, value) for name, value in
                        (("name", "idle"), ("parent_path", "Report captain info("), ("selection", "single")))
        source = record("aircraft_message", sources, structure={"message_kind": "Report captain info"})
        result = mapped(source)
        self.assertEqual(values(result, "flight_state"), ["idle"])
        ambiguous = replace(source, fields=(*sources[:-1], raw("__parsed.state_branches[0].selection", "ambiguous")))
        result = mapped(ambiguous)
        self.assertEqual(values(result, "flight_state"), [])
        self.assertEqual(result["issues"][0]["code"], "MAPPING_ON_HOLD")
        rpc_state = replace(source, context={"structure": {"message_kind": "get_flight_status_response", "wrapper": "[rpc]"}})
        self.assertEqual(values(mapped(rpc_state), "flight_state"), [])

    def test_message_sources_exclude_supported_modes_and_keep_mission_and_fc_strings(self):
        source = record("aircraft_message", (raw("heartbeat_info_response.flight_mode.type", "FOLLOW"),
                        raw("heartbeat_info_response.support_return_traj_type.flight_mode.type", "ORBIT"),
                        raw("heartbeat_info_response.system_state.gps_status", "FC_GPS_GOOD"),
                        raw("heartbeat_info_response.captain_info.flying_traj.substate", "active"),
                        raw("heartbeat_info_response.captain_info.flying_traj.task", "follow"),
                        raw("get_activate_state_response.manufacture_info.sn", "SN0")),
                        structure={"message_kind": "heartbeat_info_response", "wrapper": "[rpc]"})
        result = mapped(source)
        self.assertEqual(values(result, "flight_mode"), ["FOLLOW"])
        self.assertEqual(values(result, "raw_position_status"), ["FC_GPS_GOOD"])
        self.assertEqual(values(result, "flight_substate"), ["active"])
        self.assertEqual(values(result, "flight_task"), ["follow"])
        self.assertEqual(values(result, "aircraft_sn"), ["SN0"])
        fc = mapped(record("aircraft_message", (raw("state", "FLIGHT_CONTROL_STATE_TAKEING_OFF"),),
                           structure={"message_kind": "fc_state_changed"}))
        self.assertEqual(values(fc, "flight_state"), ["FLIGHT_CONTROL_STATE_TAKEING_OFF"])
        self.assertEqual(values(fc, "motor_state"), [])
        mission = mapped(record("aircraft_message", (raw("mission", "LandMission"), raw("status", "canceled")),
                                structure={"message_kind": "mission_exit"}))
        self.assertEqual(values(mission, "flight_action"), ["LandMission"])
        self.assertEqual(values(mission, "command_state"), ["canceled"])

    def test_warning_classification_matches_event_index_and_publication_only(self):
        sources = (raw("module_id", 0), raw("events.events[0].id", "EVENT_ID_HEARTBEAT"),
                   raw("events.events[1].id", "EVENT_ID_FORCE_LAND_STORAGE_FULL"), raw("events.events[2].id", "NEW_CODE"),
                   raw("__parsed.warning_class", "non_warning", occurrence=0), raw("__parsed.warning_class", "warning", occurrence=1),
                   raw("__parsed.warning_class", "unconfirmed", occurrence=2), raw("exceptions.exceptions[0].error_code", 131521))
        result = mapped(record("aircraft_message", sources, structure={"message_kind": "PublishToModules"}))
        self.assertEqual(values(result, "warning_event"), ["EVENT_ID_FORCE_LAND_STORAGE_FULL"])
        warning = result["observations"][0]
        self.assertEqual(warning["source_semantics"]["event_index"], 1)
        self.assertEqual(warning["context_refs"][-1]["field_path"], "module_id")
        self.assertEqual(result["issues"][0]["code"], "MAPPING_ON_HOLD")
        configured = mapped(record("config_property", sources, profile="trajectory_settings"))
        self.assertEqual(values(configured, "warning_event"), [])
        duplicate = mapped(record("aircraft_message", (raw("events.events[0].id[0]", "EVENT_ID_FORCE_LAND_STORAGE_FULL"),
                                  raw("events.events[0].id[1]", "EVENT_ID_HEARTBEAT")),
                                  structure={"message_kind": "PublishToModules"}))
        self.assertEqual(values(duplicate, "warning_event"), [])
        self.assertEqual(duplicate["issues"][0]["code"], "MAPPING_CONDITION_NOT_MET")
        self.assertEqual(duplicate["issues"][0]["severity"], "warning")

    def test_bbox_layouts_stay_raw_and_do_not_create_detections_or_warnings(self):
        ulog = mapped(record("ulog_sample", tuple(raw(f"roi_bboxes[{index}]", float(index)) for index in range(15)) +
                             (raw("roi_targets_count", 3),), profile="captain_tracker_fusion_info",
                             locator={"dataset": "TrackerFusionInfo", "row_index": 0}))
        detection = mapped(record("aircraft_message", tuple(raw(name, value) for name, value in
                                  (("label", "track-type"), ("class_id", 1), ("score", 0.86), ("x1", 653), ("y1", 1),
                                   ("x2", 843), ("y2", 228), ("w", 191), ("h", 228))),
                                  structure={"message_kind": "det(cls score xyxywh)"}))
        for result in (ulog, detection):
            self.assertEqual(result["observations"], [])
            self.assertEqual(result["issues"][0]["code"], "MAPPING_ON_HOLD")
            self.assertEqual(result["mapping_status"], "unmapped")

    def test_additional_rpc_payloads_keep_false_null_empty_and_ids(self):
        for payload in ({}, [], "", False, 0, None):
            with self.subTest(payload=payload):
                sources = tuple(raw("__parsed.rpc[0]." + name, value) for name, value in
                                (("message_name", "custom_takeoff_request"), ("direction", "request"),
                                 ("payload", payload), ("support", "unsupported"))) + (raw("id", 0),)
                sources += tuple(raw("__parsed.additional_rpc[0]." + name, value) for name, value in
                                 (("message_name", "custom_takeoff_request"), ("direction", "request"), ("payload", payload)))
                result = mapped(record("aircraft_message", sources, structure={"wrapper": "[rpc]", "message_kind": "custom_takeoff_request"}))
                self.assertEqual(values(result, "request_command"), ["custom_takeoff_request"])
                self.assertEqual(values(result, "request_parameters"), [payload])
                self.assertEqual(result["observations"][0]["context_refs"][-1]["value"], 0)
        sources = tuple(raw("__parsed.rpc[0]." + name, value) for name, value in
                        (("message_name", "support_takeoff_response"), ("direction", "response"),
                         ("payload", False), ("support", "unsupported")))
        sources += tuple(raw("__parsed.additional_rpc[0]." + name, value) for name, value in
                         (("message_name", "support_takeoff_response"), ("direction", "response"), ("payload", False)))
        result = mapped(record("aircraft_message", sources, structure={"wrapper": "[rpc]", "message_kind": "support_takeoff_response"}))
        self.assertEqual(values(result, "request_result"), [False])
        self.assertEqual(values(result, "request_command"), [])
        self.assertEqual(values(result, "flight_action"), [])

    def test_actual_rpc_parser_to_mapper_selects_only_approved_original_fields(self):
        texts = (
            '{id:0 request_code:1 set_time_utc_request {time_utc:0 time_zone:-1 time_zone_str:"" unrelated:9}}',
            '{id:0 takeoff_request{}}',
            '{id:0 abort_flight_new_request{return_type:RETURN_HOME unrelated:9}}',
            '{id:0 abort_flight_new_response:false}',
            '{id:0 takeoff_response{}}',
            '{id:0 set_time_utc_response{}}',
            '{id:0 get_activate_state_response {timestamp:0 manufacture_info{sn:"SN0"}}}',
            '{id:0 takeoff_request{} takeoff_request{}}',
            '{heartbeat_info_response{flight_mode{type:FOLLOW}} heartbeat_info_response{flight_mode{type:ORBIT}}}',
            '{set_time_utc_request{time_utc:0 time_zone:0 time_zone:1 time_zone_str:""}}',
            '{heartbeat_info_response{flight_mode{type:FOLLOW type:ORBIT}}}',
        )
        payload = "".join("[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] " + text + "\n" for text in texts).encode()
        registry = PluginRegistry()
        for specification in get_profiles():
            registry.register(specification)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "control_engine.log"
            path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            source = TargetFile(uuid4(), uuid4(), "control_engine.log", "primary", True, path, digest, digest,
                                source_platform="aircraft")
            target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.aircraft.app_log", "1", "READY", (source,),
                                   manufacturer="Hover", device_model="X1 Pro")
            parsed = ParserRunner(registry).run(target)
        self.assertEqual(parsed.status, "SUCCEEDED")
        results = [mapped(item) for item in parsed.records]
        from cerberus_engine.mapping.value_codec import decode
        payload, = [o for o in results[0]['observations'] if o['common_field']=='request_parameters']
        self.assertEqual(dict(decode(payload['raw_value_encoding'],payload['raw_value'],value_type='object').members),
                         {'time_utc':0,'time_zone':-1,'time_zone_str':'','unrelated':9})
        self.assertEqual(payload['source_fields'][0]['field_path'],'__parsed.rpc[0].payload')
        for result, key in ((results[1], "request_parameters"), (results[4], "request_result"),
                            (results[5], "request_result")):
            item, = [entry for entry in result["observations"] if entry["common_field"] == key]
            self.assertEqual(item["raw_value_encoding"], "component_object")
            self.assertEqual(item["raw_value"]["root"]["node_kind"], "object")
            self.assertEqual(item["raw_value"]["root"]["members"], [])
        abort, = [o for o in results[2]['observations'] if o['common_field']=='request_parameters']
        self.assertEqual(dict(decode(abort['raw_value_encoding'],abort['raw_value'],value_type='object').members),
                         {'return_type':'RETURN_HOME','unrelated':9})
        self.assertEqual(values(results[3], "request_result"), [False])
        self.assertEqual(len(values(results[6], "request_result")), 1)
        self.assertEqual(values(results[6], "aircraft_sn"), ["SN0"])
        self.assertEqual(values(results[7], "request_command"), ["takeoff_request", "takeoff_request"])
        parameters = [entry for entry in results[7]["observations"] if entry["common_field"] == "request_parameters"]
        self.assertEqual(len(parameters), 2)
        self.assertTrue(all(entry["raw_value_encoding"] == "component_object" and
                            entry["raw_value"]["root"]["members"] == [] for entry in parameters))
        self.assertEqual([item["source_fields"][0]["field_path"] for item in results[7]["observations"]
                          if item["common_field"] == "request_parameters"], ["__parsed.rpc[0].payload", "__parsed.rpc[1].payload"])
        self.assertEqual(values(results[8], "flight_mode"), ["FOLLOW", "ORBIT"])
        self.assertEqual(values(results[9], "request_command"), ["set_time_utc_request"])
        repeated, = [o for o in results[9]['observations'] if o['common_field']=='request_parameters']
        members=decode(repeated['raw_value_encoding'],repeated['raw_value'],value_type='object').members
        self.assertEqual([v for k,v in members if k=='time_zone'],[0,1])
        self.assertEqual(values(results[10], "flight_mode"), [])
        self.assertEqual(results[10]["issues"][0]["code"], "MAPPING_CONDITION_NOT_MET")
        for result in results:
            for observation in result["observations"]:
                original = observation["source_fields"][0]
                self.assertEqual(observation["raw_value"], original["value"])
                self.assertEqual(observation["raw_type"], original["value_type"])
            self.assertIsNone(result["normalization"])

    def test_unknown_or_duplicated_rpc_direction_never_guesses_request(self):
        sources = tuple(raw("__parsed.rpc[0]." + name, value) for name, value in
                        (("message_name", "takeoff_request"), ("direction", "unknown"), ("payload", {}), ("support", "supported")))
        source = record("aircraft_message", sources, structure={"wrapper": "[rpc]", "message_kind": "takeoff_request"})
        self.assertEqual(mapped(source)["observations"], [])
        duplicate = replace(source, fields=(*sources, raw("__parsed.rpc[0].direction", "request", occurrence=1)))
        result = mapped(duplicate)
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["issues"][0]["code"], "MAPPING_CONDITION_NOT_MET")
        self.assertEqual(result["issues"][0]["severity"], "warning")

    def test_direct_missing_and_read_error_reference_actual_sources_without_erasing_normal_fields(self):
        missing = ParsedField("__parsed.video_path_basename", value_state="absent", locator=LOCATION)
        unreadable = ParsedField("StartSystime", value_state="unreadable", locator=LOCATION,
                                 diagnostic=Diagnostic("PARSE_FIELD_TYPE", "Unreadable source", "test", scope="field", locator=LOCATION))
        sources = (raw("VideoPath", ""), missing, unreadable)
        source = record("sidecar_property", sources, profile="video_sidecar")
        before = source.to_dict()
        result = mapped(source)
        self.assertEqual(values(result, "file_path"), [""])
        self.assertEqual(values(result, "file_name"), [])
        self.assertEqual(values(result, "media_starttime"), [])
        self.assertEqual(result["mapping_status"], "partial")
        self.assertEqual({item["code"] for item in result["issues"]}, {"MAPPING_SOURCE_MISSING", "MAPPING_UPSTREAM_ERROR"})
        self.assertEqual(source.to_dict(), before)

    def test_other_platform_and_unrelated_profile_do_not_use_aircraft_rules(self):
        source = record("key_value", (raw("hover", "SN"),), profile="serial")
        self.assertEqual(map_aircraft(replace(source, platform="android")).observations, ())
        execution = replace(source.execution, profile_id="other.model.aircraft.serial")
        self.assertEqual(map_aircraft(replace(source, execution=execution)).observations, ())


if __name__ == "__main__":
    unittest.main()
