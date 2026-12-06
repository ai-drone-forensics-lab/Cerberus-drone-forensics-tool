"""Select HOVER source-specific rules without converting or rereading values."""

from collections.abc import Mapping
import re

from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.response import RESULT_FORMAT, compound_response, value_limits
from cerberus_engine.mapping.value_codec import decode, OrderedObject

from ..parsing.aircraft import RPC_NAMES as _AIRCRAFT_RPC_NAMES
from ..parsing.android import SCHEMAS as _ANDROID_SCHEMAS, SUPPORTED_RPC as _ANDROID_RPC_NAMES
from ..parsing.ios import _MESSAGE_FIELDS as _IOS_MESSAGE_FIELDS, _RPC_MESSAGES as _IOS_RPC_NAMES
from ..mapping.aircraft import (ACQUIRED_RULES, COMMON_FIELDS, FOLLOW_SETTING, MEDIA_RULES, MESSAGE_RULES,
                               SIDECAR_RULES, TRAJECTORY_RULES, ULOG_RULES, WAYPOINT_RULES)
from ..mapping.mobile import (_DIRECT_ANDROID, _DIRECT_IOS, _PROFILE_NAMES, _RECORDING_PARENTS, _SAMPLE,
                             _STATE_PARENTS, STATE_CLOCK_MESSAGES)
from ..sessions import HoverSessionResolver


NORMALIZATION_VERSION = "hover-normalization-v25"

_DESTINATIONS = {
    "aircraft_sn": ("aircraft", "serial_number", "text"), "device_model": ("device", "model", "text"),
    "app_id": ("app_info", "app_id", "text"), "app_version": ("app_info", "app_version", "text"),
    "account_email": ("app_info", "account_email", "text"),
    "raw_sample_time": ("time_position", "sample_time_utc_s", "time"),
    "raw_boot_elapsed": ("time_position", "boot_elapsed_s", "elapsed"),
    "raw_flight_elapsed": ("time_position", "flight_elapsed_s", "elapsed"),
    "raw_log_elapsed": ("time_position", "log_elapsed_s", "elapsed"),
    "raw_latitude": ("time_position", "latitude_deg", "coordinate"),
    "raw_longitude": ("time_position", "longitude_deg", "coordinate"),
    "raw_altitude": ("time_position", "height_m", "height"),
    "raw_position_x": ("time_position", "position_x_m", "local"),
    "raw_position_y": ("time_position", "position_y_m", "local"),
    "raw_position_z": ("time_position", "position_z_m", "local"),
    "raw_position_status": ("time_position", "position_status", "code"),
    "raw_satellite_count": ("time_position", "satellite_count", "integer"),
    **{name: ("behavior", name, "code") for name in ("flight_mode", "flight_state", "flight_substate", "flight_task",
        "motor_state", "tracking_state", "target_detection_state")},
    **{name: ("behavior", name + "_deg", "angle") for name in ("roll", "pitch", "yaw", "heading")},
    **{name: ("behavior", name + "_m_s", "speed") for name in ("horizontal_speed", "vertical_speed", "velocity_x",
        "velocity_y", "velocity_z")},
    "motor_rpm": ("behavior", "motor_rpm_json", "json"), "target_bbox": ("behavior", "target_bbox_json", "json"),
    "warning_event": ("behavior", "warning_events_json", "json"),
    **{name: ("control", name, "code") for name in ("command_state", "flight_action", "control_source")},
    "request_command": ("control", "request_command", "text"),
    "request_parameters": ("control", "request_parameters_json", "json"),
    "request_result": ("control", "request_result", "text"),
    **{name: ("control", name, "number") for name in ("control_aileron", "control_elevator", "control_throttle", "control_rudder")},
    **{name: ("control", name, "boolean") for name in ("manual_control_enabled", "gesture_control_available")},
    "media_id": ("media", "media_id", "identifier"), "file_name": ("media", "file_name", "text"),
    "file_path": ("media", "file_path", "text"), "media_type": ("media", "media_type", "code"),
    "media_starttime": ("media", "media_start_utc_s", "time"), "media_endtime": ("media", "media_end_utc_s", "time"),
}
FIELD_COVERAGE = {name: _DESTINATIONS[name] for name in COMMON_FIELDS}
_ULOG_PROFILES = {
    "ffc_sensor_gps": "sensor_gps", "ffc_drone_fusion": "drone_fusion", "ffc_fusion_gps": "fusion_gps",
    "ffc_sensor_motor": "sensor_motor", "ffc_control_captain": "control_captain",
    "captain_rc_recv_info": "RCRecvInfo", "captain_tracker_frame": "TrackerFrame",
    "captain_tracker_fusion_info": "TrackerFusionInfo",
}
_PACKAGE = "com.zerozerorobotics.hover"
_RPC_AUX = re.compile(r"^(?P<base>__parsed\.(?:additional_rpc|rpc)\[(?P<index>[0-9]+)\])\.(?:message_name|payload)$")
_STATE_AUX = re.compile(r"^(?P<base>__parsed\.state_branches\[[0-9]+\])\.name$")
_PARAMETERS = frozenset(("source_unit", "epoch", "crs", "scale", "frame", "origin", "rotation", "direction", "datum",
    "takeoff_datum", "takeoff_height", "axis_definition", "neutral", "range", "anchor", "timezone", "date"))
_CONTROL_CHANNELS = {"control_aileron": "roll", "control_elevator": "pitch",
                     "control_throttle": "thrust", "control_rudder": "yaw"}


def _canonical(path):
    return re.sub(r"\[[0-9]+\]", "", path)


def _native_control(platform, profile, kind, context, path, key):
    channel = _CONTROL_CHANNELS.get(key)
    if channel is None:
        return None
    if (platform == "aircraft" and profile in {"captain_rc_recv_info", "captain_ulog"} and kind == "ulog_sample"
            and context.get("source_dataset") == "RCRecvInfo"):
        if path in {"raw_" + channel, "convert_" + channel}:
            return {"control_stage": "converted" if path.startswith("convert_") else "raw",
                    "source_channel": path, "native_scale": "source"}
    if platform in {"android", "ios"} and profile == "app_log" and kind == "realtime_sample":
        wrapper = "FlightRealtimeLog" if platform == "android" else "H130PBFlightRealtimeLog"
        if re.fullmatch(re.escape(wrapper) + r"\.realtime_info\[[0-9]+\]\.rc_cmd_raw\." + channel, path):
            return {"control_stage": "raw", "source_channel": channel, "native_scale": "source"}
    return None


def _literal_scalar_result(observation, source):
    encoding, value = observation.get("raw_value_encoding"), observation.get("raw_value")
    raw_type = observation.get("raw_type")
    if (observation.get("presence") != "present" or source.get("presence") != "present"
            or source.get("field_status") != "ok" or source.get("value_type") != raw_type
            or source.get("value_encoding") != encoding):
        return False
    integer_type = isinstance(raw_type, str) and re.fullmatch(r"(?:u?int(?:8|16|32|64)?|integer)", raw_type) is not None
    if encoding == "native":
        return ((type(value) is bool and raw_type in {"bool", "boolean"})
                or type(value) is int and integer_type) and type(source.get("value")) is type(value) and source["value"] == value
    return (encoding == "int_decimal" and integer_type and isinstance(value, str)
            and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value) is not None and source.get("value") == value)


def _fields(row):
    snapshot = row.get("parsed_snapshot", {})
    return tuple(part for section in ("fields", "captures", "auxiliary") for part in snapshot.get(section, ()))


def _empty_object(source, row):
    if source.get("presence") != "present" or source.get("value_type") != "object":
        return False
    try:
        value = decode(source["value_encoding"], source["value"], value_type="object", limits=value_limits(row))
        return value == {} or isinstance(value, OrderedObject) and not value.members
    except (ValueError, TypeError, KeyError):
        return False


def _value(fields, path):
    matches = tuple(item for item in fields if item.get("field_path") == path)
    if len(matches) != 1:
        return None
    item = matches[0]
    if item.get("field_status") != "ok" or item.get("presence") != "present" or item.get("value_encoding") != "native":
        return None
    return item.get("value")


def _within(source, parent):
    child, outer = source.get("locator", {}), parent.get("locator", {})
    values = tuple(location.get(name) for location in (child, outer) for name in ("byte_offset", "byte_length"))
    if not all(type(value) is int and value >= 0 for value in values):
        return False
    start, length, outer_start, outer_length = values
    return outer_start <= start and start + length <= outer_start + outer_length


def _rpc(row, observation, platform):
    key, source = observation["common_field"], observation["source_fields"][0]
    contexts = tuple(observation.get("context_refs", ()))
    candidates = tuple(item for item in (source, *contexts) if _RPC_AUX.fullmatch(item.get("field_path", ""))
                       and item["field_path"].endswith(".message_name"))
    candidates = tuple({item["field_path"]: item for item in candidates}.values())
    if len(candidates) != 1:
        return None
    name_field = candidates[0]
    match = _RPC_AUX.fullmatch(name_field["field_path"])
    base, index = match["base"], match["index"]
    fields = _fields(row)
    name, flow = _value(fields, base + ".message_name"), _value(fields, base + ".direction")
    if not isinstance(name, str) or flow not in {"request", "response"} or not name.endswith("_" + flow):
        return None
    if key == "request_command" and (flow != "request" or source["field_path"] != base + ".message_name"):
        return None
    if key == "request_parameters" and flow != "request" or key == "request_result" and flow != "response":
        return None
    structure = row["record_ref"].get("structure", {})
    extra = base.startswith("__parsed.additional_rpc[")
    original_base = base
    if extra:
        originals = tuple(item for item in fields if re.fullmatch(r"__parsed\.rpc\[[0-9]+\]\.message_name", item.get("field_path", ""))
                          and item.get("value") == name and item.get("locator") == name_field.get("locator"))
        if len(originals) != 1:
            return None
        original_base = originals[0]["field_path"].rsplit(".", 1)[0]
        index = re.search(r"\[([0-9]+)\]", original_base)[1]
        if _value(fields, original_base + ".support") != "unsupported" or _value(fields, original_base + ".direction") != flow:
            return None
    wrapper = ("RpcRequest" if flow == "request" else "RpcResponse") if platform == "android" else (
               "H130PBRpcRequest" if flow == "request" else "H130PBRpcResponse")
    supported_names = (_AIRCRAFT_RPC_NAMES if platform == "aircraft" else
                       _ANDROID_RPC_NAMES[wrapper] if platform == "android" else _IOS_RPC_NAMES)
    if (not extra and name not in supported_names) or extra and name in supported_names:
        return None
    if platform == "aircraft":
        if structure.get("wrapper") != "[rpc]":
            return None
    elif _value(fields, original_base + ".parent_path") != wrapper or structure.get("message_kind") != wrapper:
        return None
    if not extra and _value(fields, base + ".support") != "supported":
        return None
    if key != "request_command":
        if extra:
            if source["field_path"] != base + ".payload":
                return None
        else:
            payloads = tuple(item for item in fields if item.get("field_path") == base + ".payload")
            if len(payloads) != 1 or not _within(source, payloads[0]):
                return None
            if source['field_path'] == base + '.payload':
                return {"group": "rpc." + flow + "." + index, "event_role": flow,
                        "rpc_message": name, "rpc_index": int(index)}
            path = _canonical(source["field_path"])
            if platform == "aircraft":
                selected = {"set_time_utc_request": {"time_utc", "time_zone", "time_zone_str"},
                            "abort_flight_new_request": {"return_type"}}
                empty_requests = {"get_activate_state_request", "get_flight_status_request", "get_flight_mode_request",
                    "get_gps_status_info_request", "start_recording_sync_request", "heartbeat_info_request", "takeoff_request"}
                valid = (flow == "request" and (path == name and name in empty_requests or
                         path in {name + "." + tail for tail in selected.get(name, ())}) or
                         flow == "response" and path == name and name in {
                             "abort_flight_new_response", "set_time_utc_response", "takeoff_response"})
                if not valid:
                    return None
                if path == name and name != "abort_flight_new_response" and not _empty_object(source, row):
                    return None
            else:
                selected = (path.removeprefix(wrapper + ".") in _ANDROID_SCHEMAS[wrapper] if platform == "android"
                            else path in _IOS_MESSAGE_FIELDS)
                if not selected or not (path == wrapper + "." + name or path.startswith(wrapper + "." + name + ".")):
                    return None
    return {"group": "rpc." + flow + "." + index, "event_role": flow, "rpc_message": name, "rpc_index": int(index)}


def _heartbeat_capability(row, observation, platform):
    if observation["common_field"] != "manual_control_enabled" or platform not in {"aircraft", "ios"}:
        return None
    source = observation["source_fields"][0]
    structure = row["record_ref"].get("structure", {})
    if platform == "aircraft":
        expected = "heartbeat_info_response.can_dynamic_control.can_dynamic_control"
        if structure.get("wrapper") != "[rpc]":
            return None
        parent = "[rpc]"
    else:
        expected = "H130PBRpcResponse.heartbeat_info_response.can_dynamic_control.can_dynamic_control"
        if structure.get("message_kind") != "H130PBRpcResponse":
            return None
        parent = "H130PBRpcResponse"
    if _canonical(source["field_path"]) != expected:
        return None
    fields, matches = _fields(row), []
    for item in fields:
        match = re.fullmatch(r"(?P<base>__parsed\.rpc\[(?P<index>[0-9]+)\])\.message_name", item.get("field_path", ""))
        if not match:
            continue
        base = match["base"]
        if (_value(fields, base + ".message_name") != "heartbeat_info_response"
                or _value(fields, base + ".direction") != "response"
                or _value(fields, base + ".parent_path") != parent
                or _value(fields, base + ".support") != "supported"):
            continue
        payloads = tuple(part for part in fields if part.get("field_path") == base + ".payload")
        if (len(payloads) != 1 or not _within(source, payloads[0])
                or not _within(payloads[0], {"locator": row["record_ref"].get("locator", {})})):
            continue
        matches.append(match["index"])
    if len(matches) != 1:
        return None
    return {"group": "runtime_capability.response." + matches[0], "event_role": "response",
            "capability_scope": "runtime_capability", "rpc_message": "heartbeat_info_response",
            "rpc_index": int(matches[0])}


def _state(row, observation, platform):
    source = observation["source_fields"][0]
    match = _STATE_AUX.fullmatch(source["field_path"])
    if not match:
        return False
    fields = _fields(row)
    parent = _value(fields, match["base"] + ".parent_path")
    from ..mapping.aircraft import AIRCRAFT_STATE_PARENTS
    valid = AIRCRAFT_STATE_PARENTS if platform == "aircraft" else _STATE_PARENTS[platform]
    if platform == "aircraft":
        structure = row["record_ref"].get("structure", {})
        expected = {"Report captain info": "Report captain info(",
            "get_flight_status_response": "get_flight_status_response",
            "heartbeat_info_response": "heartbeat_info_response.captain_info",
            "CaptainRequestAck": "CaptainRequestAck.info"}.get(structure.get("message_kind"))
        if parent != expected or parent != "Report captain info(" and structure.get("wrapper") not in {"[rpc]", "CaptainRequestAck"}:
            return False
        if parent == "CaptainRequestAck.info" and _value(fields, "is_ok") is not True:
            return False
    return parent in valid and _value(fields, match["base"] + ".selection") == "single"


def _aircraft(row, observation, profile, kind):
    key, source = observation["common_field"], observation["source_fields"][0]
    path, structure = source["field_path"], row["record_ref"].get("structure", {})
    canonical = _canonical(path)
    group = "aircraft_sample"
    if profile == "gps_ubx" and kind == "ubx_nav_pvt":
        from ..mapping.aircraft import UBX_RULES
        if (path, key) in UBX_RULES:
            return {"group": "gnss_nav_pvt", "source_dataset": "ubx_nav_pvt", "source_subject": "aircraft"}
        return None
    if profile in _ULOG_PROFILES or profile in {"ffc_log", "captain_ulog"}:
        dataset = (_ULOG_PROFILES[profile] if profile in _ULOG_PROFILES else
                   row["record_ref"].get("locator", {}).get("dataset"))
        allowed = ({"sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"}
                   if profile == "ffc_log" else {"RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"})
        if profile not in _ULOG_PROFILES and dataset not in allowed:
            return None
        if kind != "ulog_sample" or row["record_ref"].get("locator", {}).get("dataset") != dataset:
            return None
        if (path, key) not in ULOG_RULES.get(dataset, ()):
            return None
        if dataset == "RCRecvInfo":
            group = "rc.converted" if path.startswith("convert_") else "rc.raw"
        elif key == "motor_rpm":
            group = "motor." + path
        elif dataset in {"fusion_gps", "TrackerFrame"} and key in {"raw_position_status", "tracking_state"}:
            group = dataset + "." + path
        return {"group": group, "source_dataset": dataset, **({"event_role": "control_input"} if key.startswith("control_") else {})}
    expected = {
        "serial": ("key_value", (("hover", "aircraft_sn"),)), "waypoint": ("waypoint", WAYPOINT_RULES),
        "trajectory": ("trajectory_sample", TRAJECTORY_RULES), "video_sidecar": ("sidecar_property", SIDECAR_RULES),
        "trajectory_settings": ("config_property", ((FOLLOW_SETTING, "manual_control_enabled"),)),
        "media_db": ("sqlite_row", MEDIA_RULES), "acquired_media": ("input_metadata", ACQUIRED_RULES),
    }
    if profile in expected:
        expected_kind, rules = expected[profile]
        confirmed_waypoint = profile == "waypoint" and observation.get("source_semantics", {}).get("source_definition_id")
        if confirmed_waypoint:
            rules = (*rules, ("t", "raw_boot_elapsed"))
        if kind != expected_kind or (path, key) not in rules:
            return None
        if profile == "media_db" and (row["record_ref"].get("locator", {}).get("table") != "MEDIADATA"
                                      or key == "media_id" and source.get("presence") == "explicit_null"):
            return None
        if profile == "trajectory":
            source_id = _value(_fields(row), "__parsed.trajectory.source")
            if key == "horizontal_speed" and source_id != 2:
                return None
            if source_id == 2 and key in {"raw_latitude", "raw_longitude", "horizontal_speed"}:
                return {"group": "trajectory.controller_gnss", "source_subject": "controller_gnss"}
        if profile == "acquired_media" and structure.get("media_role") not in {"acquired_video", "acquired_thumbnail"}:
            return None
        role = structure.get("media_role") if profile == "acquired_media" else {
            "waypoint": "waypoint", "trajectory_settings": "stored_follow_setting", "video_sidecar": "sidecar_metadata",
            "media_db": "media_metadata", "trajectory": "aircraft_sample", "serial": "serial_metadata"}.get(profile)
        return {"group": role, "source_role": "recorded_navigation_sample" if confirmed_waypoint else role,
                **({"event_role": None, "capability_scope": "stored_setting"} if key == "manual_control_enabled" else {})}
    if profile == "app_log" and kind == "trajectory_log_sample" and structure.get("message_kind") == "TrajectoryData":
        from ..mapping.aircraft import LOG_TRAJECTORY_RULES
        if (path, key) in LOG_TRAJECTORY_RULES and _value(_fields(row), "source") == "TRAJECTORY_DATA_DRONE":
            return {"group": "trajectory_log_sample", "source_dataset": "trajectory_log", "source_subject": "aircraft"}
        return None
    if profile != "app_log" or kind != "aircraft_message":
        return None
    if path == "__parsed.log.elapsed_token" and key == "raw_boot_elapsed":
        return {"group": "log_written_time", "source_role": "log_written_time"}
    message = structure.get("message_kind")
    if key in {"request_command", "request_parameters", "request_result"}:
        return _rpc(row, observation, "aircraft")
    if (canonical, key) in MESSAGE_RULES:
        if canonical.startswith("flying_traj."):
            if message != "Report captain info":
                return None
        elif structure.get("wrapper") != "[rpc]":
            return None
        if key == "manual_control_enabled":
            return _heartbeat_capability(row, observation, "aircraft") or {
                "group": "runtime_capability", "event_role": None, "capability_scope": "runtime_capability"}
        return {"group": "message"}
    if message == "Fc Info":
        from ..mapping.aircraft import FC_INFO_RULES
        if (path, key) in FC_INFO_RULES or (key == "motor_rpm" and re.fullmatch(r"navigation_info\.drone_motor_rpm\[[0-9]+\]", path)):
            return {"group": "fc_navigation" + (".motor." + path if key == "motor_rpm" else
                                                ".height." + path if key == "raw_altitude" else ""),
                    "source_dataset": "fc_info", "measurement_time_unconfirmed": True}
    if key == "flight_state" and _state(row, observation, "aircraft"):
        return {"group": "captain_state"}
    if (path, key, message) == ("state", "flight_state", "fc_state_changed"):
        return {"group": "fc_state", "source_dataset": "fc_state_changed", "state_kind": "flight_controller_state"}
    if (path, key, message) in {("mission", "flight_action", "mission_enter"),
                              ("mission", "flight_action", "mission_exit"), ("status", "command_state", "mission_exit")}:
        return {"group": "mission", "event_role": "command_state" if key == "command_state" else "action"}
    event = re.fullmatch(r"events\.events\[(?P<index>[0-9]+)\]\.id", path)
    exception = re.fullmatch(r'__parsed\.exception_events\[(\d+)\]', path)
    if key == 'warning_event' and message == 'PublishToModules' and exception:
        code = _value(_fields(row), f'exceptions.exceptions[{exception[1]}].error_code')
        try:
            value = decode(source['value_encoding'], source['value'], value_type=source['value_type'])
            if isinstance(value, OrderedObject):
                if len({k for k,_ in value.members}) != len(value.members):
                    return None
                value = dict(value.members)
            if type(code) is int and isinstance(value, Mapping) and value.get('code') == code:
                return {'group':'published_exception.'+exception[1], 'source_role':'published_exception', 'exception_code':code}
        except (ValueError,TypeError,KeyError):
            pass
        return None
    if key == "warning_event" and message == "PublishToModules" and event:
        classes = tuple(item for item in observation.get("context_refs", ()) if item.get("field_path") == "__parsed.warning_class"
                        and item.get("occurrence", 0) == int(event["index"]) and item.get("value") == "warning")
        if len(classes) == 1:
            return {"group": "published_warning." + event["index"], "event_index": int(event["index"])}
    return None


def _mobile(row, observation, platform, profile, kind):
    if (profile == "app_log" and observation["common_field"] in {"raw_sample_time", "raw_log_elapsed"}
            and observation["source_fields"][0]["field_path"] == "__parsed.log.clock"
            and row['record_ref'].get('structure',{}).get('message_kind') in {
                'RpcRequest','RpcResponse','H130PBRpcRequest','H130PBRpcResponse','FlightUseCases', *STATE_CLOCK_MESSAGES}):
        state = row['record_ref']['structure']['message_kind'] in STATE_CLOCK_MESSAGES
        role = 'app_state_log_written_time' if state else 'rpc_log_written_time'
        return {"group":role,"source_clock":"LOG_WALL_CLOCK", "source_role":role}
    key, source = observation["common_field"], observation["source_fields"][0]
    path, fields = source["field_path"], _fields(row)
    structure = row["record_ref"].get("structure", {})
    semantics = observation.get("source_semantics", {})
    if profile not in _PROFILE_NAMES[platform]:
        return None
    if profile == "app_log":
        if platform == 'android' and kind == 'android_message' and structure.get('message_kind') == 'FlightUseCases':
            name = _value(fields,'__parsed.app_command.name')
            result = _value(fields,'__parsed.app_command.result')
            if name in {'takeOff','land'}:
                if key == 'request_command' and path == '__parsed.app_command.name' and structure.get('phase') == 'request' and result is None:
                    return {'group':'app_command','event_role':'request','source_role':'app_command_request','result_scope':'app_use_case'}
                if key in {'request_result','command_state'} and path == '__parsed.app_command.result' and result == 'success' and structure.get('phase') == 'result':
                    return {'group':'app_command','event_role':'command_state','source_role':'app_command_result','result_scope':'app_use_case','app_command_name':name}
            return None
        wrapper = "FlightRealtimeLog" if platform == "android" else "H130PBFlightRealtimeLog"
        sample = re.fullmatch(re.escape(wrapper) + r"\.realtime_info\[(?P<index>[0-9]+)\]\.(?P<tail>.+)", path)
        if kind == "realtime_sample" and sample and structure.get("message_kind") == wrapper:
            tail = sample["tail"]
            group = "sample." + sample["index"]
            if (tail, key) in _SAMPLE.items():
                return {"group": group + (".rc.raw" if tail.startswith("rc_cmd_raw.") else ""),
                        **({"event_role": "control_input"} if key.startswith("control_") else {})}
            if key == "motor_rpm" and re.fullmatch(r"motors_rpm(?:\[[0-9]+\])?", tail):
                return {"group": group + ".motor." + str(source.get("array_index", source.get("occurrence", 0))), "source_channel": tail}
            for frame, expected_type, mapping in (("e", "POSITION_TYPE_GPS", {"x": "raw_latitude", "y": "raw_longitude", "z": "raw_altitude"}),
                                                  ("f", "POSITION_TYPE_NED", {"x": "raw_position_x", "y": "raw_position_y", "z": "raw_position_z"})):
                if any(tail == "position_" + frame + "." + axis and key == common for axis, common in mapping.items()):
                    if _value(fields, path.rsplit(".", 1)[0] + ".type") == expected_type:
                        return {"group": group, "position_type": expected_type}
            return None
        if key in {"request_command", "request_parameters", "request_result"} and kind in {"android_message", "ios_message"}:
            return _rpc(row, observation, platform)
        direct = _DIRECT_ANDROID if platform == "android" else _DIRECT_IOS
        if (direct.get(path) == key and kind in {"android_message", "ios_message", "realtime_packet"}
                and structure.get("message_kind") == path.split(".", 1)[0]):
            if key == "manual_control_enabled":
                if platform == "ios" and path == "H130PBRpcResponse.get_all_flight_modes_settings_response.follow_settings.dynamic_control_enable":
                    return {"group": "stored_follow_setting", "event_role": None, "capability_scope": "stored_setting"}
                if platform == "android" and path == "CanDynamicControl.can_dynamic_control":
                    return {"group": "runtime_capability", "event_role": None,
                            "capability_scope": "runtime_capability", "rpc_message": "CanDynamicControl"}
                return _heartbeat_capability(row, observation, platform) or {
                    "group": "runtime_capability", "event_role": None, "capability_scope": "runtime_capability"}
            return {"group": "packet_metadata"}
        if key == "flight_state" and kind in {"android_message", "ios_message", "realtime_packet"} and _state(row, observation, platform):
            return {"group": "captain_state"}
        if kind in {"android_message", "ios_message", "realtime_packet"} and any(
               path == parent + ".flying_traj." + suffix and key == common for parent in _STATE_PARENTS[platform]
               for suffix, common in (("substate", "flight_substate"), ("task", "flight_task"))):
            return {"group": "captain_state"}
        for parent in _RECORDING_PARENTS[platform]:
            for suffix, common in (("file_name", "media_id"), ("video_file_name", "file_name"),
                                   ("system_boot_time_ms", "raw_boot_elapsed"), ("start_timestamp", "media_starttime")):
                if kind in {"android_message", "ios_message"} and path == parent + "." + suffix and key == common:
                    if structure.get("message_kind") != parent.split(".", 1)[0]:
                        return None
                    if key == "media_starttime" and (_value(fields, parent + ".state") != "RECORDING"
                        or semantics.get("clock_unit") != "ms" or semantics.get("clock_epoch") != "unix"
                        or type(source.get("value")) is not int or not 0 < source["value"] <= 253402300799999):
                        return None
                    return {"group": "recording_state." + parent, "recording_parent": parent}
        if key == "warning_event" and path == "__parsed.warning.code" and _value(fields, "__parsed.warning_class") == "warning":
            return {"group": "published_warning", "warning_platform": platform}
    if platform == "android":
        if path == "__parsed.android.package_id" and key == "app_id" and source.get("value") == _PACKAGE:
            return {"group": "extraction_namespace"}
        if profile == "app_log" and kind == "app_metadata" and (path, key) in {
            ("BaseApplication.phoneModel", "device_model"), ("BaseApplication.versionName", "app_version")}:
            return {"group": "logged_app_metadata"}
        if profile == "mmkv_account" and kind == "mmkv_entry" and key == "account_email" and path in {"KEY_LOGIN_INFO.userInfo.email", "KEY_LATEST_LOGIN_ACCOUNT"}:
            return {"group": "stored_account"}
        if profile == "mmkv_account" and kind == "mmkv_entry" and (path, key) == ("key_support_params_latest_sn", "aircraft_sn"):
            return {"group": "stored_aircraft"}
        if profile == "stored_app" and kind == "app_metadata" and _value(fields, "app_identifier") == _PACKAGE:
            if (path, key) in {("app_identifier", "app_id"), ("version_name", "app_version"), ("version_code", "app_version")}:
                return {"group": "stored_app_build_code" if path == "version_code" else "stored_app_session_metadata"}
        if profile == "stored_device" and kind == "device_metadata" and (path, key) == ("build_model", "device_model"):
            if semantics.get("record_role") == "stored_crash_session_device" and semantics.get("verified_companion_file_ref"):
                return {"group": "stored_crash_session_device"}
    else:
        if profile == "app_log" and kind == "header_label" and (path, key) in {("设备型号", "device_model"), ("app版本", "app_version")}:
            return {"group": "logged_app_metadata"}
        if profile == "preferences" and kind == "plist_property" and key == "account_email" and path in {"UserInfoModel.email", "loginAccount"}:
            return {"group": "stored_setting"}
        if profile == "container_metadata" and kind == "plist_property" and (path, key) == ("MCMMetadataIdentifier", "app_id"):
            return {"group": "input_metadata"}
        if profile == "analytics" and kind == "analytics_row":
            row_type = _value(fields, "ZZDataCache.type")
            if key == "raw_sample_time" and path == "ZZDataCache.timeStamp" and type(row_type) is int and row_type in {0, 1}:
                return {"group": "app_event", "record_role": "app_event", "analytics_type": row_type}
            rules = {0: {"attributes.sn": "aircraft_sn", "properties.app_version": "app_version"},
                     1: {"params.extra.sn": "aircraft_sn", "params.extra.email": "account_email",
                         "params.extra.latitude": "raw_latitude", "params.extra.longitude": "raw_longitude"}}
            if type(row_type) is int and row_type in rules and rules[row_type].get(path.removeprefix("ZZDataCache.content.")) == key:
                return {"group": "app_event", "record_role": "app_event", "analytics_type": row_type}
    if profile == "acquired_media" and kind == "input_metadata" and (path, key) in ACQUIRED_RULES:
        role = {"acquired_thumbnail": "acquired_thumbnail", "acquired_preview": "acquired_preview_frame",
                "acquired_last_frame": "acquired_preview_frame"}.get(structure.get("media_role"))
        if role:
            return {"group": role, "record_role": role}
    return None


def rules_for(row: dict, observation: dict) -> tuple[NormalizationRule, ...]:
    """Return only rules justified by a registered HOVER source correspondence."""
    if not isinstance(row, Mapping) or not isinstance(observation, Mapping):
        return ()
    parts = row.get("profile_id", "").split(".")
    key, sources = observation.get("common_field"), observation.get("source_fields", ())
    if (len(parts) != 4 or parts[:2] != ["hover", "x1_pro"] or parts[2] != row.get("platform")
            or parts[2] not in {"aircraft", "android", "ios"} or row.get("profile_revision") != "1"
            or key not in _DESTINATIONS or len(sources) != 1 or not isinstance(sources[0], Mapping)):
        return ()
    source = sources[0]
    if not isinstance(source.get("field_path"), str):
        return ()
    platform, profile = parts[2:]
    reference = row.get("record_ref", {})
    kind = reference.get("record_kind")
    context = (_aircraft(row, observation, profile, kind) if platform == "aircraft" else
               _mobile(row, observation, platform, profile, kind))
    if context is None:
        return ()
    message_kind = reference.get("structure", {}).get("message_kind") or kind
    allowed_roles = {str(message_kind) + "." + key}
    if context.get("record_role") == "app_event":
        allowed_roles.add("app_event." + key)
    if context.get("record_role") in {"acquired_thumbnail", "acquired_preview_frame"}:
        allowed_roles.add(context["record_role"] + "." + key)
    if context.get("group") == "stored_app_build_code":
        allowed_roles.add("stored_app_build_code." + key)
    if observation.get("role") not in allowed_roles:
        return ()
    table, column, operation = _DESTINATIONS[key]
    semantics = {**source.get("source_semantics", {}), **observation.get("source_semantics", {})}
    parameters = {name: value for name, value in semantics.items() if name in _PARAMETERS}
    if context.get('source_role') in {'rpc_log_written_time','app_state_log_written_time'}:
        parameters.update(source_unit='calendar')
        if key == 'raw_log_elapsed':
            parameters.update(origin='log')
    if platform in {"android", "ios"} and profile == "app_log" and kind == "realtime_sample":
        if key == "raw_sample_time":
            parameters.update(source_unit="ms", epoch="unix")
        elif key in {"roll", "pitch", "yaw"}:
            parameters.update(source_unit="rad", axis_definition="HOVER realtime attitude; source Euler ZXY; body FRD")
        elif key == "heading":
            parameters.update(source_unit="deg", axis_definition="HOVER realtime source heading")
        elif key in {"horizontal_speed", "vertical_speed", "velocity_x", "velocity_y", "velocity_z"}:
            parameters.update(source_unit="m_s", frame="FFC_LOCAL",
                              direction="down" if key in {"vertical_speed", "velocity_z"} else "up")
    if platform=='aircraft' and profile=='video_sidecar' and key=='media_endtime':
        if _value(_fields(row),'__parsed.Duration.unit')!='ms':
            return ()
        operation='media_end'
        parameters.update(source_unit='ms',start_calendar=_value(_fields(row),'StartSystime'))
        context.update(source_role='recorded_media_duration',end_semantics='start_plus_recorded_duration')
    if platform in {"android", "ios"} and key == "raw_boot_elapsed" and source["field_path"].endswith(".boot_timestamp"):
        parameters.update(source_unit="ms", origin="boot")
    if (platform in {"android", "ios"} and key == "raw_boot_elapsed" and context.get("recording_parent")
            and source["field_path"].endswith(".system_boot_time_ms")):
        # The label does not establish the producer's clock or zero-sentinel
        # semantics. A verified scoped override may supply that definition.
        parameters.pop("source_unit", None)
        parameters.pop("origin", None)
        context["source_clock_definition_required"] = True
    if context.get("source_dataset") == "fusion_gps" and key in {"raw_latitude", "raw_longitude"}:
        valid = _value(_fields(row), "filter_gps_valid")
        context.update(gps_fix_valid=type(valid) is int and valid == 1,
                       gps_fix_source="filter_gps_valid", gps_fix_status=valid)
    if context.get("source_dataset") == "trajectory_log" and key in {"raw_latitude", "raw_longitude", "raw_altitude"}:
        valid = _value(_fields(row), "gps_status")
        context.update(gps_fix_valid=valid in {"FC_GPS_GOOD", "FC_GPS_EXCELLENT"},
                       gps_fix_source="gps_status", gps_fix_status=valid)
    if platform == "aircraft" and profile == "gps_ubx":
        fix, flags, flags3 = (_value(_fields(row), name) for name in ("fixType", "flags", "flags3"))
        gps_valid = (type(fix) is int and type(flags) is int and bool(flags & 1)
                     and not (type(flags3) is int and flags3 & 1))
        if key == "raw_sample_time":
            operation = "gnss_utc"
            parameters.update(source_unit="calendar", timezone="UTC")
        elif key in {"raw_latitude", "raw_longitude"}:
            parameters.update(source_unit="scaled_integer", scale=1e-7, crs="GNSS_NATIVE_UNVERIFIED",
                              zero_pair_is_not_recorded=True)
            context["gps_fix_valid"] = gps_valid and fix in {2, 3, 4}
        elif key == "raw_altitude":
            parameters.update(source_unit="mm", direction="up", absolute_height=True,
                              reference_kind="gnss_hmsl", source_height_kind="gnss_hmsl")
            context["gps_fix_valid"] = gps_valid and fix in {3, 4}
    if key in {"raw_position_x", "raw_position_y", "raw_position_z"} and (
            platform == "aircraft" and (context.get("source_dataset") == "drone_fusion" or profile == "waypoint")
            or context.get("position_type") == "POSITION_TYPE_NED"):
        operation = "source_local"
        parameters.update(source_unit="m", source_frame="NED" if context.get("position_type") == "POSITION_TYPE_NED"
                          else "FFC_LOCAL", direction="down" if key == "raw_position_z" else "up")
        context["project_rule"] = "hover.project.local_metres_up_positive.v1"
        if platform != "aircraft" and key == "raw_position_z":
            group = context["group"] + ".ecl_z"
            context["group"] = group
            parameters["source_origin"] = "app_ecl_z"
        elif platform != "aircraft":
            parameters["source_origin"] = "app_state_dependent_xy"
    if key in {"raw_latitude", "raw_longitude"} and (
            context.get("source_dataset") == "sensor_gps" or context.get("position_type") == "POSITION_TYPE_GPS"):
        parameters.update(source_unit="deg")
        parameters.setdefault("crs", "GNSS_NATIVE_UNVERIFIED")
        context["project_rule"] = "hover.project.gps_decimal_degrees.v1"
    if key == "raw_altitude" and (context.get("source_dataset") == "sensor_gps"
                                  or context.get("position_type") == "POSITION_TYPE_GPS"):
        fix_path = ("fix_type" if platform == "aircraft" else
                    source["field_path"].rsplit(".position_e.", 1)[0] + ".gps_status")
        fix = _value(_fields(row), fix_path)
        if fix is not None:
            context.update(gps_fix_status=fix, gps_fix_valid=(fix >= 3 if type(fix) is int else
                fix in {"FC_GPS_GOOD", "FC_GPS_EXCELLENT"}), gps_fix_source=fix_path)
    native_control = _native_control(platform, profile, kind, context, source["field_path"], key)
    if native_control is not None:
        operation = "native_control"
        parameters = {"preservation": "native_control"}
        context.update(native_control)
    if (key == "request_result" and context.get("event_role") == "response" and context.get("rpc_message")
            and _literal_scalar_result(observation, source)):
        operation = "scalar_result_text"
        parameters = {"representation": "literal_scalar"}
    elif (key == "request_result" and context.get("event_role") == "response" and context.get("rpc_message")
          and observation.get("presence") == source.get("presence") == "present"
          and source.get("field_status") == "ok" and source.get("value_type") == observation.get("raw_type")
          and source.get("value_encoding") == observation.get("raw_value_encoding")
          and source.get("value") == observation.get("raw_value")):
        try:
            compound_response(observation, limits=value_limits(row))
        except (ValueError, TypeError, KeyError):
            pass
        else:
            operation = "compound_result_text"
            parameters = {"representation": RESULT_FORMAT}
    ffc_clock = (platform == "aircraft" and key == "raw_boot_elapsed"
                 and context.get("source_dataset") in {"sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"})
    if ffc_clock:
        # The unit is known; only a scoped, verified synchronization override may
        # assert that this DSP/command clock belongs to the AP boot interval.
        parameters.update(source_unit="us", origin=None)
        context.update(clock_kind="AP_BOOTTIME", clock_sync_required=True)
    elif platform == "aircraft" and profile == "app_log" and key == "raw_boot_elapsed" and source["field_path"] == "__parsed.log.elapsed_token":
        parameters.update(source_unit="ms", origin="boot", allow_numeric_string=True)
        context.update(clock_kind="CLOCK_BOOTTIME", source_role="log_written_time")
    elif key == "raw_boot_elapsed" and not context.get("source_clock_definition_required"):
        parameters["origin"] = "boot"
    if platform == "aircraft" and context.get("source_dataset") == "RCRecvInfo" and key == "raw_boot_elapsed":
        parameters.update(source_unit="us", origin="boot")
    elif key == "media_starttime" and context.get("recording_parent"):
        parameters.update(source_unit="ms", epoch="unix")
    elif key == "media_starttime" and platform == "aircraft" and profile == "video_sidecar":
        parameters.setdefault("source_unit", "calendar")
        parameters["allow_ascii_padding"] = True
    if key == "raw_satellite_count":
        parameters.update(source_unit="count", minimum=0)
    if context.get("source_dataset") == "fc_info":
        # Explicitly named units are usable; position/velocity units and body
        # clocks remain unavailable until a producer definition is verified.
        if key == "heading":
            parameters.update(source_unit="deg", axis_definition="FCNavigationInfo.drone_geo_yaw_deg; source axes retained")
        elif key == "motor_rpm":
            parameters.update(source_unit="rpm", structure_confirmed=True)
            context["source_channel"] = source["field_path"]
        elif key in {"raw_latitude", "raw_longitude", "raw_altitude", "raw_position_x", "raw_position_y", "raw_position_z",
                     "velocity_x", "velocity_y", "velocity_z"}:
            parameters = {}
            context["hold_reason"] = "FC_INFO_PRODUCER_DEFINITION_UNCONFIRMED"
    if platform == "aircraft" and context.get("source_dataset") == "sensor_motor" and key == "motor_rpm":
        parameters.update(source_unit="rpm", structure_confirmed=True)
        context["source_channel"] = source["field_path"]
    if key in {"raw_position_x", "raw_position_y", "raw_position_z"} and context.get("position_type") == "POSITION_TYPE_NED":
        parameters.setdefault("frame", "NED")
    if platform == "aircraft" and context.get("source_dataset") == "sensor_gps" and key == "vertical_speed":
        parameters.setdefault("direction", "down")
    if key == "app_version" and context.get("group") == "stored_app_build_code":
        operation = "identifier"
    context = {**semantics, **context, "source_path": source["field_path"]}
    if key == "aircraft_sn":
        context["execution_aircraft_identity"] = True
    group = context.pop("group")
    rules = (NormalizationRule(table, column, operation, parameters=parameters, group=group, context=context),)
    message = row.get("record_ref", {}).get("structure", {}).get("message_kind")
    # Response snapshots do not establish ground contact at log reception time.
    current_state_message = message in {
        "Report captain info", "fc_state_changed", "Fc Info", "CaptainInfo",
        "HeartBeatInfo", "FlightRealtimeLog", "H130PBCaptainInfo",
        "H130PBEventPb", "H130PBFlightRealtimeLog",
    }
    if key == "flight_state" and observation.get("presence") == "present" and current_state_message:
        states = {"idle": 1, "pre_takeoff": 1, "flying_manual": 0,
                  "flying_traj": 0, "flying": 0, "fly_back": 0}
        if context.get("source_dataset") in {"fc_info", "fc_state_changed"}:
            # ARM, TAKEING_OFF and LANDING do not establish ground contact.
            states = {"FLIGHT_CONTROL_STATE_FLYING": 0}
        if (observation.get("raw_value_encoding") == "native"
                and isinstance(observation.get("raw_value"), str) and observation["raw_value"] in states):
            rules += (NormalizationRule("behavior", "on_ground", "state_boolean",
                parameters={"states": states}, group=group,
                context={**context, "project_rule": "hover.flight_state.on_ground.v2"}),)
    return rules


rules_for.session_resolver = HoverSessionResolver
