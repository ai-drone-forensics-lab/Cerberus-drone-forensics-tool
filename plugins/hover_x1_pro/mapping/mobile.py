"""Map HOVER mobile records without reading or normalizing their sources."""

from collections import Counter
from collections.abc import Mapping
import re

from cerberus_engine.mapping.models import MappingIssue, MappingResult, ObservationDraft

STATE_CLOCK_MESSAGES = frozenset({'CaptainInfo', 'HeartBeatInfo', 'H130PBCaptainInfo', 'H130PBEventPb'})


_KEYS = (
    "aircraft_sn", "device_model", "app_id", "app_version", "account_email",
    "raw_sample_time", "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed",
    "raw_latitude", "raw_longitude", "raw_altitude", "raw_position_x", "raw_position_y",
    "raw_position_z", "raw_position_status", "raw_satellite_count", "flight_mode",
    "flight_state", "flight_substate", "flight_task", "motor_state", "roll", "pitch", "yaw",
    "heading", "horizontal_speed", "vertical_speed", "velocity_x", "velocity_y", "velocity_z",
    "motor_rpm", "tracking_state", "target_detection_state", "target_bbox", "warning_event",
    "request_command", "request_parameters", "request_result", "command_state", "flight_action",
    "control_source", "control_aileron", "control_elevator", "control_throttle", "control_rudder",
    "manual_control_enabled", "gesture_control_available", "media_id", "file_name", "file_path",
    "media_type", "media_starttime", "media_endtime",
)
_UNAVAILABLE = frozenset((
    "raw_flight_elapsed", "raw_satellite_count", "motor_state", "tracking_state",
    "target_detection_state", "target_bbox", "command_state", "flight_action",
    "gesture_control_available", "media_endtime",
))


def _dispositions():
    return {
        key: ("MAPPING_NO_RULE: the mobile mapping table defines no corresponding source."
              if key in _UNAVAILABLE else
              "MAPPING_ON_HOLD: no platform-confirmed warning code is currently defined."
              if key == "warning_event" else
              "Conditional source mapping; preserve source type, role, and repeated-record scope.")
        for key in _KEYS
    }


ANDROID_DISPOSITIONS = _dispositions()
IOS_DISPOSITIONS = _dispositions()

_SAMPLE = {
    "timestamp": "raw_sample_time", "gps_status": "raw_position_status", "roll": "roll",
    "pitch": "pitch", "yaw": "yaw", "heading": "heading", "horizontal_vel": "horizontal_speed",
    "vertical_vel": "vertical_speed", "velocity_x": "velocity_x", "velocity_y": "velocity_y",
    "velocity_z": "velocity_z", "rc_cmd_raw.control_source_type": "control_source",
    "rc_cmd_raw.roll": "control_aileron", "rc_cmd_raw.pitch": "control_elevator",
    "rc_cmd_raw.thrust": "control_throttle", "rc_cmd_raw.yaw": "control_rudder",
}
_DIRECT_ANDROID = {
    "RpcResponse.get_activate_state_response.manufacture_info.sn": "aircraft_sn",
    "FlightRealtimeLog.boot_timestamp": "raw_boot_elapsed",
    "FlightRealtimeLog.timestamp": "raw_sample_time",
    "FlightRealtimeLog.flight_mode.type": "flight_mode",
    "HeartBeatInfo.flight_mode.type": "flight_mode",
    "RpcResponse.get_flight_mode_response.type": "flight_mode",
    "HeartBeatInfo.system_state.gps_status": "raw_position_status",
    "RpcResponse.get_gps_status_info_response": "raw_position_status",
    "CanDynamicControl.can_dynamic_control": "manual_control_enabled",
    "HeartBeatInfo.can_dynamic_control.can_dynamic_control": "manual_control_enabled",
}
_DIRECT_IOS = {
    "H130PBRpcResponse.get_activate_state_response.manufacture_info.sn": "aircraft_sn",
    "H130PBRpcResponse.get_all_flight_modes_settings_response.follow_settings.dynamic_control_enable": "manual_control_enabled",
    "H130PBFlightRealtimeLog.boot_timestamp": "raw_boot_elapsed",
    "H130PBFlightRealtimeLog.timestamp": "raw_sample_time",
    "H130PBFlightRealtimeLog.flight_mode.type": "flight_mode",
    "H130PBEventPb.can_dynamic_control_event.can_dynamic_control": "manual_control_enabled",
    "H130PBRpcResponse.heartbeat_info_response.can_dynamic_control.can_dynamic_control": "manual_control_enabled",
}
_STATE_PARENTS = {
    "android": frozenset(("CaptainInfo", "FlightRealtimeLog.captain_info", "HeartBeatInfo.captain_info",
                           "RpcResponse.get_flight_status_response")),
    "ios": frozenset(("H130PBCaptainInfo", "H130PBEventPb.flight_status_change_event",
                       "H130PBFlightRealtimeLog.captain_info",
                       "H130PBRpcResponse.heartbeat_info_response.captain_info")),
}
_STATE_RULES = {
    platform: {parent + ".flying_traj." + tail: key for parent in parents
               for tail, key in (("substate", "flight_substate"), ("task", "flight_task"))}
    for platform, parents in _STATE_PARENTS.items()
}
_SAMPLE_PATTERNS = {
    "android": re.compile(r"FlightRealtimeLog\.realtime_info\[\d+\]\.(?P<tail>.+)\Z"),
    "ios": re.compile(r"H130PBFlightRealtimeLog\.realtime_info\[\d+\]\.(?P<tail>.+)\Z"),
}
_RECORDING_PARENTS = {
    "android": frozenset(("VideoRecording", "Event.video_recording_state",
                           "Event.camera_event.video_recording_state")),
    "ios": frozenset(("H130PBVideoRecording", "H130PBEventPb.camera_event.video_recording_state")),
}
_PROFILE_NAMES = {
    "android": frozenset(("app_log", "mmkv_account", "stored_app", "stored_device",
                           "acquisition_package", "acquired_media")),
    "ios": frozenset(("app_log", "preferences", "container_metadata", "analytics", "acquired_media")),
}
_PACKAGE = "com.zerozerorobotics.hover"
_STORED_FOLLOW = "H130PBRpcResponse.get_all_flight_modes_settings_response.follow_settings.dynamic_control_enable"


def _available(item):
    return (item.value_state in {"present", "null"}
            and (item.diagnostic is None or item.diagnostic.severity != "error"))


def _single(index, path):
    values = index.get(path, ())
    return values[0] if len(values) == 1 and values[0].value_state == "present" and _available(values[0]) else None


def _email_account(item):
    return (_available(item) and isinstance(item.value, str)
            and re.fullmatch(r"[^\s@]+@[^\s@]+", item.value) is not None)


def _inside(source, parent):
    bounds = tuple(location.get(key) for location in (source.locator, parent.locator)
                   for key in ("byte_offset", "byte_length"))
    if not all(type(value) is int and value >= 0 for value in bounds):
        return False
    start, length, parent_start, parent_length = bounds
    return parent_start <= start and start + length <= parent_start + parent_length


def _scope(record):
    if "record_role" in record.context:
        return record.context["record_role"]
    return next((item.value for item in record.fields
                 if item.field_path == "__parsed.record_role" and item.value_state == "present"), record.record_kind)


class _Mapping:
    def __init__(self, record):
        self.record = record
        self.record_role = _scope(record)
        self.observations = []
        self.issues = []
        self.index = {}
        for item in record.fields:
            self.index.setdefault(item.field_path, []).append(item)

    def add(self, key, source, *, contexts=(), semantics=None, role=None, suffix=None):
        if _available(source):
            self.observations.append(ObservationDraft(
                key, source, role=role, context_fields=tuple(contexts),
                source_semantics={"record_role": self.record_role, **(semantics or {})},
                rule_suffix=suffix,
            ))
        else:
            missing = source.value_state == "absent"
            self.issue("MAPPING_SOURCE_MISSING" if missing else "MAPPING_UPSTREAM_ERROR", key,
                       "An applicable source field is absent." if missing else "An applicable source field is not readable.",
                       source, severity="info" if missing else "warning")

    def issue(self, code, key, message, *sources, severity="info"):
        self.issues.append(MappingIssue(code, message, common_field=key, sources=tuple(sources),
                                        severity=severity))

    def result(self):
        return MappingResult(tuple(self.observations), tuple(self.issues))


def _sample(mapping, platform):
    if mapping.record.record_kind != "realtime_sample":
        return
    pattern = _SAMPLE_PATTERNS[platform]
    for item in mapping.record.fields:
        match = pattern.fullmatch(item.field_path)
        if not match:
            continue
        tail = match["tail"]
        if tail in _SAMPLE:
            semantics = {"sample_scope": "aircraft_sample"}
            if tail.startswith("rc_cmd_raw."):
                semantics.update(control_channel="raw", source_channel=tail.rsplit(".", 1)[-1])
            mapping.add(_SAMPLE[tail], item, semantics=semantics)
        elif re.fullmatch(r"motors_rpm(?:\[\d+\])?", tail):
            mapping.add("motor_rpm", item, semantics={"sample_scope": "aircraft_sample"})
        else:
            coordinate = re.fullmatch(r"position_(?P<frame>[ef])\.(?P<axis>[xyz])", tail)
            if not coordinate or not _available(item):
                continue
            frame, axis = coordinate["frame"], coordinate["axis"]
            expected = "POSITION_TYPE_GPS" if frame == "e" else "POSITION_TYPE_NED"
            key = ({"x": "raw_latitude", "y": "raw_longitude", "z": "raw_altitude"} if frame == "e" else
                   {"x": "raw_position_x", "y": "raw_position_y", "z": "raw_position_z"})[axis]
            path = item.field_path.rsplit(".", 1)[0] + ".type"
            condition = _single(mapping.index, path)
            if condition is not None and condition.value == expected:
                mapping.add(key, item, contexts=(condition,), semantics={"sample_scope": "aircraft_sample",
                            "position_type": expected})
            else:
                mapping.issue("MAPPING_CONDITION_NOT_MET" if condition is not None else "MAPPING_ON_HOLD",
                              key, "The same sample does not establish the required position type.",
                              item, *mapping.index.get(path, ()))


def _messages(mapping, platform):
    structure = mapping.record.context.get('structure', {})
    if platform == 'android' and structure.get('message_kind') == 'FlightUseCases':
        name = _single(mapping.index, '__parsed.app_command.name')
        result = _single(mapping.index, '__parsed.app_command.result')
        if name is not None and name.value in {'takeOff','land'}:
            if structure.get('phase') == 'request' and result is None:
                mapping.add('request_command', name, semantics={'event_role':'request','source_role':'app_command_request','result_scope':'app_use_case'})
            elif structure.get('phase') == 'result' and result is not None and result.value == 'success':
                for key in ('request_result','command_state'):
                    mapping.add(key, result, contexts=(name,), semantics={'event_role':'command_state','source_role':'app_command_result','result_scope':'app_use_case'})
        return
    direct = _DIRECT_ANDROID if platform == "android" else _DIRECT_IOS
    for item in mapping.record.fields:
        if item.field_path in direct:
            key = direct[item.field_path]
            semantics = {"control_scope": "allowance_capability"} if key == "manual_control_enabled" else {}
            if item.field_path == _STORED_FOLLOW:
                semantics = {"control_scope": "stored_setting", "capability_scope": "stored_setting",
                             "setting_scope": "follow_settings"}
            if key == "raw_sample_time" and mapping.record.record_kind == "realtime_packet":
                semantics.update(source_role="packet_creation_time", source_clock="aircraft_AP_REALTIME")
            mapping.add(key, item, semantics=semantics)
        state_key = _STATE_RULES[platform].get(item.field_path)
        if state_key is not None:
            mapping.add(state_key, item)
        match = re.fullmatch(r"__parsed\.state_branches\[\d+\]\.name", item.field_path)
        if match and _available(item):
            base = item.field_path.rsplit(".", 1)[0]
            parent = _single(mapping.index, base + ".parent_path")
            selection = _single(mapping.index, base + ".selection")
            if parent and selection and parent.value in _STATE_PARENTS[platform] and selection.value == "single":
                mapping.add("flight_state", item, contexts=(parent, selection))
            else:
                mapping.issue("MAPPING_ON_HOLD", "flight_state", "The state branch is unsupported or ambiguous.",
                              item, *mapping.index.get(base + ".parent_path", ()),
                              *mapping.index.get(base + ".selection", ()))
    _recording(mapping, platform)
    _rpc(mapping, platform)
    _warnings(mapping)


def _recording(mapping, platform):
    for parent in _RECORDING_PARENTS[platform]:
        for tail, key in (("file_name", "media_id"), ("video_file_name", "file_name"),
                          ("system_boot_time_ms", "raw_boot_elapsed")):
            for item in mapping.index.get(parent + "." + tail, ()):
                mapping.add(key, item, semantics={"recording_parent": parent, "record_role": "recording_state"})
        for item in mapping.index.get(parent + ".start_timestamp", ()):
            if item.value_state not in {"present", "null"}:
                continue
            state = _single(mapping.index, parent + ".state")
            # The protocol documents this field as epoch milliseconds; reject its zero sentinel.
            valid = type(item.value) is int and 0 < item.value <= 253402300799999
            if valid and state is not None and state.value == "RECORDING":
                mapping.add("media_starttime", item, contexts=(state,),
                            semantics={"recording_parent": parent, "clock_unit": "ms", "clock_epoch": "unix"})
            else:
                mapping.issue("MAPPING_ON_HOLD", "media_starttime", "No explicit valid recording-start epoch value is established.",
                              item, *mapping.index.get(parent + ".state", ()))


def _rpc(mapping, platform):
    expected_parent = {"request": "RpcRequest", "response": "RpcResponse"}
    if platform == "ios":
        expected_parent = {key: "H130PB" + value for key, value in expected_parent.items()}
    for item in mapping.record.fields:
        match = re.fullmatch(r"__parsed\.rpc\[(?P<index>\d+)\]\.message_name", item.field_path)
        if not match or not _available(item):
            continue
        base = item.field_path.rsplit(".", 1)[0]
        direction = _single(mapping.index, base + ".direction")
        if direction is None or direction.value not in expected_parent or not isinstance(item.value, str):
            mapping.issue("MAPPING_ON_HOLD", "request_command", "The RPC direction is not established.",
                          item, *mapping.index.get(base + ".direction", ()))
            continue
        name, flow = item.value, direction.value
        structure = mapping.record.context.get("structure", {})
        parent = _single(mapping.index, base + ".parent_path")
        original_parent = parent.value if parent is not None else structure.get("message_kind")
        if not name.endswith("_" + flow) or original_parent != expected_parent[flow]:
            mapping.issue("MAPPING_ON_HOLD", "request_command" if flow == "request" else "request_result",
                          "The RPC name and original wrapper do not agree with its direction.", item, direction)
            continue
        support = _single(mapping.index, base + ".support")
        if support is None or support.value not in {"supported", "unsupported"}:
            mapping.issue("MAPPING_ON_HOLD", "request_command" if flow == "request" else "request_result",
                          "The RPC extraction rule does not establish payload support.", item, direction)
            continue
        contexts = [direction]
        for path in (base + ".parent_path", base + ".support", expected_parent[flow] + ".id"):
            contexts.extend(part for part in mapping.index.get(path, ()) if _available(part))
        duplicates = ()
        if support.value == "supported":
            command = item
            parent_payload = _single(mapping.index, base + ".payload")
            payloads = () if parent_payload is None else (parent_payload,)
            duplicates = ()
        else:
            candidates = tuple(part for part in mapping.record.fields
                if re.fullmatch(r"__parsed\.additional_rpc\[\d+\]\.message_name", part.field_path)
                and part.value_state == "present" and part.diagnostic is None
                and part.value == name and part.locator == item.locator)
            command = candidates[0] if len(candidates) == 1 else None
            additional = command.field_path.rsplit(".", 1)[0] if command is not None else ""
            extra_direction = _single(mapping.index, additional + ".direction")
            if command is None or command.value != name or extra_direction is None or extra_direction.value != flow:
                mapping.issue("MAPPING_ON_HOLD", "request_command" if flow == "request" else "request_result",
                              "The additional RPC extraction is not complete or direction-consistent.", item, direction)
                continue
            payloads = tuple(part for part in mapping.index.get(additional + ".payload", ()) if _available(part))
            contexts.append(extra_direction)
        if flow == "request":
            mapping.add("request_command", command, contexts=contexts, semantics={"rpc_direction": flow})
        if duplicates:
            mapping.issue("MAPPING_CONDITION_NOT_MET", "request_parameters" if flow == "request" else "request_result",
                          "A selected field occurs more than once in the same RPC payload group.",
                          *duplicates, severity="warning")
            continue
        for payload in payloads:
            mapping.add("request_parameters" if flow == "request" else "request_result", payload,
                        contexts=(command, *contexts), semantics={"rpc_direction": flow})
        if not payloads:
            mapping.issue("MAPPING_SOURCE_MISSING", "request_parameters" if flow == "request" else "request_result",
                          "No selected RPC payload field is readable.", item)


def _warnings(mapping):
    confirmed = _single(mapping.index, "__parsed.warning_class")
    codes = mapping.index.get("__parsed.warning.code", ())
    if confirmed is not None and confirmed.value == "warning":
        for item in codes:
            mapping.add("warning_event", item, contexts=(confirmed,),
                        semantics={"warning_platform": mapping.record.platform})
    original = tuple(item for item in mapping.record.fields if _available(item) and (
        item.field_path == "__parsed.event_code" or item.field_path.endswith(".exception.event.event")
        or item.field_path.endswith(".exception.error.errors") and item.value not in ((), {})))
    if original and not (confirmed is not None and confirmed.value == "warning" and codes):
        mapping.issue("MAPPING_ON_HOLD", "warning_event",
                      "The mobile event has no confirmed platform-specific warning meaning.", *original)


def _android_metadata(mapping, profile):
    record = mapping.record
    for item in mapping.index.get("__parsed.android.package_id", ()):
        if _available(item) and item.value == _PACKAGE:
            mapping.add("app_id", item, semantics={"record_role": "extraction_namespace"})
    if profile == "app_log" and record.record_kind == "app_metadata":
        for path, key in (("BaseApplication.phoneModel", "device_model"),
                          ("BaseApplication.versionName", "app_version")):
            for item in mapping.index.get(path, ()):
                mapping.add(key, item, semantics={"record_role": "logged_app_metadata"})
    elif profile == "mmkv_account":
        for item in mapping.index.get("KEY_LOGIN_INFO.userInfo.email", ()):
            mapping.add("account_email", item, semantics={"record_role": "stored_account"})
        for item in mapping.index.get("KEY_LATEST_LOGIN_ACCOUNT", ()):
            if _email_account(item):
                mapping.add("account_email", item, semantics={"record_role": "stored_account"})
        for item in mapping.index.get("key_support_params_latest_sn", ()):
            mapping.add("aircraft_sn", item, semantics={"record_role": "stored_aircraft_identity"})
    elif profile == "stored_app":
        identifier = _single(mapping.index, "app_identifier")
        if identifier is not None and identifier.value == _PACKAGE:
            mapping.add("app_id", identifier, semantics={"record_role": "stored_app_session_metadata"})
            for path in ("version_name", "version_code"):
                for item in mapping.index.get(path, ()):
                    build = path == "version_code"
                    mapping.add("app_version", item, contexts=(identifier,),
                                role="stored_app_build_code.app_version" if build else None, suffix=path,
                                semantics={"record_role": "stored_app_build_code" if build else "stored_app_session_metadata"})
        else:
            mapping.issue("MAPPING_ON_HOLD", "app_id", "The stored app identifier does not uniquely establish HOVER.",
                          *mapping.index.get("app_identifier", ()))
    elif profile == "stored_device":
        if record.context.get("verified_companion_file_ref") and record.context.get("record_role") == "stored_crash_session_device":
            for item in mapping.index.get("build_model", ()):
                mapping.add("device_model", item, semantics={"record_role": "stored_crash_session_device",
                    "verified_companion_file_ref": record.context["verified_companion_file_ref"]})
        else:
            mapping.issue("MAPPING_ON_HOLD", "device_model", "No verified same-session HOVER companion is supplied.",
                          *mapping.index.get("build_model", ()))
    elif profile == "acquisition_package":
        mapping.issue("MAPPING_ON_HOLD", "app_id", "The confirmed-input override supersedes the optional Package mapping.",
                      *mapping.index.get("Package.package", ()))


def _ios_metadata(mapping, profile):
    if profile == "app_log" and mapping.record.record_kind == "header_label":
        for path, key in (("设备型号", "device_model"), ("app版本", "app_version")):
            for item in mapping.index.get(path, ()):
                mapping.add(key, item, semantics={"record_role": "logged_app_metadata"})
    elif profile == "preferences":
        for item in mapping.index.get("UserInfoModel.email", ()):
            mapping.add("account_email", item, semantics={"record_role": "stored_setting"})
        for item in mapping.index.get("loginAccount", ()):
            if _email_account(item):
                mapping.add("account_email", item, semantics={"record_role": "stored_setting"})
    elif profile == "container_metadata":
        for item in mapping.index.get("MCMMetadataIdentifier", ()):
            mapping.add("app_id", item, semantics={"record_role": "input_metadata"})
    elif profile == "analytics":
        row_type = _single(mapping.index, "ZZDataCache.type")
        paths = {
            0: {"attributes.sn": "aircraft_sn", "properties.app_version": "app_version"},
            1: {"params.extra.sn": "aircraft_sn", "params.extra.email": "account_email",
                "params.extra.latitude": "raw_latitude", "params.extra.longitude": "raw_longitude"},
        }
        if row_type is None or type(row_type.value) is not int or row_type.value not in paths:
            mapping.issue("MAPPING_NO_RULE", None, "No supported Analytics row type is established.",
                          *mapping.index.get("ZZDataCache.type", ()))
            return
        for path, key in paths[row_type.value].items():
            for item in mapping.index.get("ZZDataCache.content." + path, ()):
                mapping.add(key, item, contexts=(row_type,), role="app_event." + key,
                            semantics={"record_role": "app_event", "analytics_type": row_type.value,
                                       "position_scope": "app_event"} if key.startswith("raw_l") else
                                      {"record_role": "app_event", "analytics_type": row_type.value})
        clock = _single(mapping.index, "ZZDataCache.timeStamp")
        if clock is not None:
            mapping.add("raw_sample_time", clock, contexts=(row_type,), role="app_event.raw_sample_time",
                        semantics={"record_role": "app_event", "analytics_type": row_type.value,
                                   "source_role": "analytics_event_time"})


def _media(mapping):
    structure = mapping.record.context.get("structure", {})
    source_role = structure.get("media_role") if isinstance(structure, Mapping) else None
    role = {"acquired_thumbnail": "acquired_thumbnail", "acquired_preview": "acquired_preview_frame",
            "acquired_last_frame": "acquired_preview_frame"}.get(source_role)
    if role is None:
        mapping.issue("MAPPING_ON_HOLD", "file_path", "The acquired media role is not established.",
                      *mapping.index.get("__parsed.acquired_media_path", ()))
        return
    for path, key in (("__parsed.acquired_media_name", "file_name"), ("__parsed.acquired_media_path", "file_path"),
                      ("__parsed.acquired_media_type", "media_type")):
        for item in mapping.index.get(path, ()):
            mapping.add(key, item, role=role + "." + key,
                        semantics={"record_role": role, "source_media_role": source_role})


def map_mobile(record):
    """Return source-linked observations for one immutable mobile record."""
    mapping = _Mapping(record)
    execution = record.execution
    profile_id = execution.profile_id if execution is not None else ""
    parts = profile_id.split(".")
    if (len(parts) != 4 or parts[:2] != ["hover", "x1_pro"]
            or parts[2] not in _PROFILE_NAMES or parts[3] not in _PROFILE_NAMES[parts[2]]
            or record.platform != parts[2]):
        mapping.issue("MAPPING_NO_RULE", None, "The record does not identify a supported HOVER mobile profile.")
        return mapping.result()
    platform, profile = parts[2:]
    if profile == "app_log":
        _sample(mapping, platform)
        _messages(mapping, platform)
        message = mapping.record.context.get("structure", {}).get("message_kind")
        rpc_messages = {"RpcRequest", "RpcResponse", "H130PBRpcRequest", "H130PBRpcResponse"}
        timed_state = message in STATE_CLOCK_MESSAGES and any(o.common_field in {
            'flight_state','flight_mode','flight_substate','flight_task','motor_state',
            'tracking_state','target_detection_state','warning_event'} for o in mapping.observations)
        if message in rpc_messages or timed_state or message == 'FlightUseCases':
            clock = _single(mapping.index, "__parsed.log.clock")
            if clock is not None:
                for key in ("raw_sample_time", "raw_log_elapsed"):
                    if message == 'FlightUseCases' and not re.search(r'\.[0-9]{3}$', str(clock.value)):
                        continue
                    mapping.add(key, clock, semantics={"source_role": "rpc_log_written_time" if message in rpc_messages else "app_state_log_written_time"})
    if platform == "android":
        _android_metadata(mapping, profile)
    else:
        _ios_metadata(mapping, profile)
    if profile == "acquired_media":
        _media(mapping)
    return mapping.result()
