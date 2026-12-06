"""HOVER Android source readers and message rules."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
import math
import re

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.json_reader import JsonReader
from cerberus_engine.parsing.readers.text_boundaries import balanced_span
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition
from .common import component_metadata, profile, parse_proto, parse_message, walk_nodes


PACKAGE = "com.zerozerorobotics.hover"
NAMESPACE = "cn.zerozero.proto.h130"
CLOCK = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{1,3}(?=\s)"
WRAPPER = re.compile(r"#\s*cn\.zerozero\.proto\.h130\.(?P<name>[A-Za-z_][A-Za-z_0-9]*)@[0-9a-fA-F]+")
APP_KEYS = ("app_identifier", "version_name", "version_code")
BASE_KEYS = {"os": "str", "osVersion": "str", "phoneModel": "str", "phoneBrand": "str",
             "phoneHardware": "str", "versionName": "str", "versionCode": "int"}

SCHEMAS = {'FlightRealtimeLog': {'allterrain_effective_state': 'bool',
                       'battery_info.percent': 'int',
                       'battery_info.power': 'float',
                       'battery_info.temp': 'int',
                       'battery_info.voltage': 'int',
                       'boot_timestamp': 'int',
                       'captain_info.fly_back.condition': 'str',
                       'captain_info.flying_manual': 'dict',
                       'captain_info.flying_traj.substate': 'str',
                       'captain_info.flying_traj.task': 'str',
                       'captain_info.idle': 'dict',
                       'captain_info.landing': 'dict',
                       'captain_info.pre_takeoff': 'dict',
                       'exception.error': 'dict',
                       'exception.event.event': 'str',
                       'flight_mode.type': 'str',
                       'fusing_source': 'str',
                       'gimbal_pitch': 'float',
                       'home_pos.type': 'str',
                       'home_pos.x': 'float',
                       'home_pos.y': 'float',
                       'home_pos.z': 'float',
                       'hover_link_status': 'dict',
                       'hover_link_status.state': 'str',
                       'realtime_info[].flight_distance.direct_dist': 'float',
                       'realtime_info[].flight_distance.horizontal_dist': 'float',
                       'realtime_info[].flight_distance.vertical_dist': 'float',
                       'realtime_info[].gps_status': 'str',
                       'realtime_info[].heading': 'float',
                       'realtime_info[].horizontal_vel': 'float',
                       'realtime_info[].motors_rpm[]': 'int',
                       'realtime_info[].pitch': 'float',
                       'realtime_info[].position_e.type': 'str',
                       'realtime_info[].position_e.x': 'float',
                       'realtime_info[].position_e.y': 'float',
                       'realtime_info[].position_e.z': 'float',
                       'realtime_info[].position_f.type': 'str',
                       'realtime_info[].position_f.x': 'float',
                       'realtime_info[].position_f.y': 'float',
                       'realtime_info[].position_f.z': 'float',
                       'realtime_info[].rc_cmd_raw': 'dict',
                       'realtime_info[].rc_cmd_raw.control_source_type': 'str',
                       'realtime_info[].rc_cmd_raw.pitch': 'float',
                       'realtime_info[].rc_cmd_raw.roll': 'float',
                       'realtime_info[].rc_cmd_raw.thrust': 'float',
                       'realtime_info[].rc_cmd_raw.yaw': 'float',
                       'realtime_info[].rc_motion_info.distance_m': 'float',
                       'realtime_info[].rc_motion_info.speed_mps': 'float',
                       'realtime_info[].roll': 'float',
                       'realtime_info[].terrain.height': 'float',
                       'realtime_info[].terrain.status': 'str',
                       'realtime_info[].timestamp': 'int',
                       'realtime_info[].turns_angle': 'float',
                       'realtime_info[].velocity_x': 'float',
                       'realtime_info[].velocity_y': 'float',
                       'realtime_info[].velocity_z': 'float',
                       'realtime_info[].vertical_vel': 'float',
                       'realtime_info[].water_flag': 'bool',
                       'realtime_info[].yaw': 'float',
                       'timestamp': 'int',
                       'wifi_rssi_value': 'int',
                       'wifi_signal_strength': 'int'},
 'CaptainInfo': {'fly_back.condition': 'str',
                 'flying_manual': 'dict',
                 'flying_traj.substate': 'str',
                 'flying_traj.task': 'str',
                 'idle': 'dict',
                 'landing': 'dict',
                 'pre_takeoff': 'dict',
                 'taking_off': 'dict'},
 'CanDynamicControl': {'can_dynamic_control': 'bool'},
 'HeartBeatInfo': {'camera_state.heartbeat_aec_info.ev': 'float',
                   'camera_state.heartbeat_aec_info.iso': 'str',
                   'camera_state.heartbeat_aec_info.iso_auto_value': 'str',
                   'camera_state.heartbeat_aec_info.shutter_auto_value': 'str',
                   'camera_state.heartbeat_aec_info.shutter_time': 'str',
                   'camera_state.heartbeat_aec_info.white_balance_type': 'str',
                   'camera_state.is_support_take_photo_in_video_recording': 'bool',
                   'camera_state.state': 'str',
                   'camera_state.video_framerate60_fps': 'bool',
                   'camera_state.video_framerate60_fps_snapshot': 'bool',
                   'camera_state.video_recording_time': 'int',
                   'can_dynamic_control': 'dict',
                   'can_dynamic_control.can_dynamic_control': 'bool',
                   'captain_info.flying_traj.substate': 'str',
                   'captain_info.flying_traj.task': 'str',
                   'captain_info.idle': 'dict',
                   'capture_type.capture_type': 'str',
                   'flight_mode.type': 'str',
                   'hover_link_status': 'dict',
                   'hover_link_status.state': 'str',
                   'manual_control_heading_type.heading_type': 'str',
                   'media_state': 'dict',
                   'support_return_traj_type.flight_mode.type': 'str',
                   'support_return_traj_type.support_return_traj_type': 'str',
                   'system_state.battery_soc_pct': 'int',
                   'system_state.charging': 'bool',
                   'system_state.gps_status': 'str',
                   'system_state.is_connected_usb_cable': 'bool',
                   'system_state.usb_connected': 'bool'},
 'VideoRecording': {'file_name': 'str',
                    'start_timestamp': 'int',
                    'state': 'str',
                    'state_value': 'int',
                    'system_boot_time_ms': 'int',
                    'video_file_name': 'str'},
 'RpcRequest': {'id': 'int',
                'set_time_utc_request.time_utc': 'int',
                'set_time_utc_request.time_zone': 'int',
                'set_time_utc_request.time_zone_str': 'str',
                'start_recording_sync_request': 'dict'},
 'RpcResponse': {'get_activate_state_response.device_lock_status': 'bool',
                 'get_activate_state_response.manufacture_info.hw_version': 'str',
                 'get_activate_state_response.manufacture_info.sn': 'str',
                 'get_activate_state_response.manufacture_info.sw_version': 'str',
                 'get_activate_state_response.product_config_version': 'str',
                 'get_activate_state_response.timestamp': 'int',
                 'get_flight_mode_response.type': 'str',
                 'get_flight_status_response.flying_traj.substate': 'str',
                 'get_flight_status_response.flying_traj.task': 'str',
                 'get_flight_status_response.idle': 'dict',
                 'get_flight_status_response.pre_takeoff': 'dict',
                 'get_gps_status_info_response': 'str',
                 'id': 'int',
                 'set_time_utc_response': 'dict',
                 'start_recording_sync_response.monotonic_timestamp_ms': 'int',
                 'start_recording_sync_response.timestamp': 'int'}}


STATE_PARENTS = {
    "CaptainInfo": (("", ("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back")),),
    "FlightRealtimeLog": (("captain_info", ("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back")),),
    "HeartBeatInfo": (("captain_info", ("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back")),),
    "RpcResponse": (("get_flight_status_response", ("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back")),),
}
SUPPORTED_RPC = {
    "RpcRequest": {"set_time_utc_request", "start_recording_sync_request"},
    "RpcResponse": {"get_activate_state_response", "get_flight_mode_response", "get_flight_status_response",
                    "get_gps_status_info_response", "set_time_utc_response", "start_recording_sync_response"},
}


def _source_text(record):
    if len(record.fields) != 1 or record.fields[0].field_path != "text" or record.fields[0].value_state != "present":
        raise fail("PARSE_DECODE_FAILED", "Android message boundaries require decodable source text.", "plugin.hover.android")
    return record.fields[0].value


def _range(text, locator, start, end):
    result = dict(locator)
    result.update(kind="text", byte_offset=locator["byte_offset"] + len(text[:start].encode("utf-8")),
                  byte_length=len(text[start:end].encode("utf-8")),
                  line_start=locator["line_start"] + text[:start].count("\n"),
                  line_end=locator["line_start"] + text[:end].count("\n"))
    return result


def _aux(path, value, locator, *, role=None, source_token=False, kind=None, **context):
    metadata = {"section": "auxiliary", "source_semantics": {}, **context}
    if role:
        metadata["field_role"] = role
    kind = kind or ("object" if context.get("object_pairs") else (
        "bool" if type(value) is bool else "int" if type(value) is int else "float" if type(value) is float else
        "object" if isinstance(value, Mapping) else "array" if isinstance(value, (tuple, list)) else
        "null" if value is None else "string"))
    return ParsedField(path, value, data_type=kind, value_state="null" if value is None else "present", locator=locator, context=metadata,
                       origin="source_token" if source_token else "syntactic_auxiliary",
                       value_encoding="object-pairs-v1" if context.get("object_pairs") else "json")


def _namespace(logical_path, locator):
    parts = tuple(part for part in logical_path.split("/") if part)
    prefixes = (("data", "user", "0", PACKAGE), ("storage", "emulated", "0", "Android", "data", PACKAGE))
    if any(parts[index:index + len(prefix)] == prefix for prefix in prefixes for index in range(len(parts))):
        return (_aux("__parsed.android.package_id", PACKAGE,
                     {"kind": "metadata", "field": "logical_path", "path": logical_path},
                     role="extraction_namespace"),)
    return ()


def _strip_transport(body):
    quote, escaped, brackets = None, False, 0
    for index, char in enumerate(body):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "[":
            brackets += 1
        elif char == "]":
            if brackets == 0:
                if body[index + 1:].strip():
                    raise fail("PARSE_INVALID_RECORD", "Unexpected text follows the Android transport boundary.", "plugin.hover.android")
                return body[:index]
            brackets -= 1
    return body


def _wrappers(text):
    quote, escaped, position = False, False, 0
    for match in WRAPPER.finditer(text):
        for char in text[position:match.start()]:
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quote = False
            elif char == '"':
                quote = True
        position = match.start()
        if not quote:
            yield match


def _normalize(path):
    return re.sub(r"\[[0-9]+\]", "[]", path)


def _typed(item, expected):
    if item.value_state != "present":
        return item
    value = item.value
    try:
        finite = type(value) in {int, float} and math.isfinite(value)
    except OverflowError:
        finite = False
    valid = {"str": isinstance(value, str), "int": type(value) is int,
             "float": finite,
             "bool": type(value) is bool, "dict": item.data_type == "object"}.get(expected, False)
    if not valid:
        diagnostic = Diagnostic("PARSE_INVALID_TYPE", "The Android field does not match its documented source type.",
                                "plugin.hover.android", scope="field", locator=item.locator)
        return ParsedField(item.field_path, value_state="unreadable", data_type=expected,
                           locator=item.locator, occurrence=item.occurrence, diagnostic=diagnostic,
                           context={**item.context, "source_value": value, "source_data_type": item.data_type})
    if expected == "float" and type(value) is int:
        value = float(value)
    return replace(item, value=value, data_type={"str": "string", "dict": "object"}.get(expected, expected))


def _selected_fields(name, parsed):
    schema = SCHEMAS[name]
    result = []
    occurrences = Counter()
    for item in parsed:
        canonical = re.sub(r"([A-Za-z_][A-Za-z_0-9]*)\[([0-9]+)\]",
                           lambda match: match.group() if match.group(1) in {"realtime_info", "motors_rpm"}
                           else match.group(1), item.field_path)
        path = canonical.removeprefix(name + ".")
        normalized = _normalize(path)
        if normalized in schema:
            context = dict(item.context)
            if canonical != item.field_path:
                context["source_component_path"] = item.field_path
            selected = replace(item, field_path=canonical, occurrence=occurrences[canonical], context=context)
            occurrences[canonical] += 1
            result.append(_typed(selected, schema[normalized]))
        elif item.data_type in {"object", "array"} and not item.value and any(
                key.startswith(normalized + ".") or key.startswith(normalized + "[]") for key in schema):
            result.append(replace(item, field_path=canonical, occurrence=occurrences[canonical]))
            occurrences[canonical] += 1
    present = {item.field_path.removeprefix(name + ".") for item in result}
    for path, expected in schema.items():
        if "[]" not in path and path not in present:
            result.append(ParsedField(name + "." + path, value_state="absent",
                                      data_type={"str": "string", "dict": "object"}.get(expected, expected),
                                      locator={"kind": "text", "source_path": name + "." + path}))
    return tuple(result)


def _nodes_at(root, path):
    nodes = (root,)
    for token in path.split(".") if path else ():
        nodes = tuple(child for node in nodes for child in node.get_all(token))
    return nodes


def _node_location(body, node, locator, offset):
    return _range(body, {**locator, "byte_offset": offset}, node.start, node.end)


def _key_location(body, key, node, locator, offset):
    match = re.search(r"\b" + re.escape(key) + r"\s*:?\s*$", body[:node.start])
    if match is None:
        raise fail("PARSE_INVALID_RECORD", "A message property has no unambiguous source token.", "plugin.hover.android")
    return _range(body, {**locator, "byte_offset": offset}, match.start(), match.start() + len(key))


def _branch_fields(name, node, body, locator, offset):
    result, index = [], 0
    for parent_path, supported in STATE_PARENTS.get(name, ()):
        parents = _nodes_at(node, parent_path)
        branches = [(key, child) for parent in parents for key, child in parent.members if child.kind == "object"]
        for key, child in branches:
            selection = "unsupported" if key not in supported else "single" if len(branches) == 1 and len(parents) == 1 else "ambiguous"
            prefix = f"__parsed.state_branches[{index}]"
            where = _node_location(body, child, locator, offset)
            pairs = isinstance(child.to_value(), tuple)
            result.extend((
                _aux(prefix + ".name", key, _key_location(body, key, child, locator, offset),
                     source_token=True, role="state_branch"),
                _aux(prefix + ".parent_path", name + ("." + parent_path if parent_path else ""), where),
                _aux(prefix + ".value", child.to_value(), where, object_pairs=pairs, kind=child.kind,
                     **component_metadata(child, lambda part: _node_location(body, part, locator, offset))),
                _aux(prefix + ".selection", selection, where),
            ))
            index += 1
    return tuple(result)


def _rpc_fields(name, node, body, locator, offset):
    if name not in SUPPORTED_RPC:
        return ()
    result, index, additional = [], 0, 0
    for key, child in node.members:
        if not key.endswith(("_request", "_response")):
            continue
        direction = "request" if name == "RpcRequest" and key.endswith("_request") else (
            "response" if name == "RpcResponse" and key.endswith("_response") else "unknown")
        support = "supported" if key in SUPPORTED_RPC[name] else "unsupported"
        where = _node_location(body, child, locator, offset)
        prefix = f"__parsed.rpc[{index}]"
        value = child.to_value()
        pairs = child.kind == "object" and isinstance(value, tuple)
        result.extend((
            _aux(prefix + ".message_name", key, _key_location(body, key, child, locator, offset), source_token=True),
            _aux(prefix + ".direction", direction, where),
            _aux(prefix + ".payload", value, where, object_pairs=pairs,
                 kind=child.kind if child.kind in {"object", "array"} else None,
                 **component_metadata(child, lambda part: _node_location(body, part, locator, offset))),
            _aux(prefix + ".parent_path", name, where),
            _aux(prefix + ".support", support, where),
        ))
        if support == "unsupported":
            extra = f"__parsed.additional_rpc[{additional}]"
            result.extend((_aux(extra + ".message_name", key, _key_location(body, key, child, locator, offset), source_token=True),
                           _aux(extra + ".direction", direction, where),
                           _aux(extra + ".payload", value, where, object_pairs=pairs,
                                kind=child.kind if child.kind in {"object", "array"} else None,
                                **component_metadata(child, lambda part: _node_location(body, part, locator, offset)))))
            additional += 1
        index += 1
    return tuple(result)


def _warning_fields(fields, locator):
    if any(item.value_state == "present" and item.field_path.endswith(".exception.event.event") for item in fields):
        return (_aux("__parsed.warning_class", "unconfirmed", locator),)
    return ()


def decode_log(record, context):
    text = _source_text(record)
    from ..app_commands import app_command
    app = app_command(text, record, _range)
    if app is not None:
        fields, structure = app
        yield ReadRecord(tuple(fields), record.locator, record.source_sequence,
                         record_kind='android_message', record_key=f'android-app-command-{record.source_sequence}',
                         context={'structure':structure, 'record_role':'app_command'})
        return
    clock = re.match(CLOCK, text)
    clock_field = () if clock is None else (_aux("__parsed.log.clock", clock.group(),
                                               _range(text, record.locator, clock.start(), clock.end())),)
    base = re.match("^" + CLOCK + r"\s+\S+\s+[A-Z]+\s+\S+\s+BaseApplication\s+", text)
    if base is not None:
        start = text.find("{", base.end())
        if start >= 0:
            first, end = balanced_span(text, start)
            value_text = text[first:end]
            where = _range(text, record.locator, first, end)
            parsed = next(JsonReader().parse_value(value_text, {"fields": ["/" + key for key in BASE_KEYS]},
                                                   lambda: None, where))
            fields = tuple(_typed(replace(item, field_path="BaseApplication." + item.field_path.lstrip("/")),
                                   BASE_KEYS[item.field_path.lstrip("/")]) for item in parsed.fields)
            yield ReadRecord(fields + clock_field + _namespace(context.logical_path, where), record.locator,
                             record.source_sequence, record_kind="app_metadata",
                             context={"structure": {"message_kind": "BaseApplication"},
                                      "record_role": "logged_app_metadata"})
    wrappers = tuple(_wrappers(text))
    for index, match in enumerate(wrappers):
        name = match.group("name")
        if name not in SCHEMAS:
            continue
        end = wrappers[index + 1].start() if index + 1 < len(wrappers) else len(text)
        body = _strip_transport(text[match.end():end])
        offset = record.locator["byte_offset"] + len(text[:match.end()].encode("utf-8"))
        body_locator = {**record.locator,
                        "line_start": record.locator["line_start"] + text[:match.end()].count("\n")}
        node = parse_proto(body)
        parsed = parse_message(body, body_locator, prefix=name, byte_offset=offset,
                               repeated=("realtime_info", "motors_rpm"), include_containers=True)
        fields = _selected_fields(name, parsed)
        location = {**record.locator, "message_index": index,
                    "wrapper_byte_offset": record.locator["byte_offset"] + len(text[:match.start()].encode("utf-8")),
                    "wrapper_byte_length": len(text[match.start():match.end() + len(body)].encode("utf-8"))}
        carriers = tuple(re.finditer(r"\b(Ble|WiFi|ble|wifi)\s*\[", text[:match.start()]))
        channel = carriers[-1].group(1) if carriers else None
        structure = {"message_kind": name, "namespace": NAMESPACE, "channel": channel}
        auxiliary = (clock_field + _namespace(context.logical_path, location)
                     + _branch_fields(name, node, body, body_locator, offset)
                     + _rpc_fields(name, node, body, body_locator, offset) + _warning_fields(fields, location))
        key = f"android-{record.source_sequence}-{index}"
        if name != "FlightRealtimeLog":
            role = "recording_state" if name == "VideoRecording" else "request" if name == "RpcRequest" else (
                "response" if name == "RpcResponse" else "message")
            yield ReadRecord(fields + auxiliary + (_aux("__parsed.record_role", role, location),), location,
                             record.source_sequence, record_kind="android_message", context={"structure": structure},
                             record_key=key)
            continue
        packet = tuple(item for item in fields if ".realtime_info[" not in item.field_path)
        yield ReadRecord(packet + auxiliary + (_aux("__parsed.record_role", "packet_metadata", location),),
                         location, record.source_sequence, record_kind="realtime_packet", record_key=key,
                         context={"structure": structure})
        samples = []
        for sample in node.get_all("realtime_info"):
            samples.extend(sample.items if sample.kind == "array" else (sample,))
        for sample_index, sample in enumerate(samples):
            if sample.kind != "object":
                raise fail("PARSE_INVALID_TYPE", "An Android realtime sample must be an object.", "plugin.hover.android")
            prefix = f"FlightRealtimeLog.realtime_info[{sample_index}]"
            sample_fields = [item for item in fields if item.field_path.startswith(prefix + ".") or item.field_path == prefix]
            present = {item.field_path for item in sample_fields}
            for path, expected in SCHEMAS["FlightRealtimeLog"].items():
                if not path.startswith("realtime_info[].") or "[]" in path[len("realtime_info[]."):]:
                    continue
                selected = "FlightRealtimeLog." + path.replace("realtime_info[]", f"realtime_info[{sample_index}]", 1)
                if selected not in present:
                    sample_fields.append(ParsedField(selected, value_state="absent",
                        data_type={"str": "string", "dict": "object"}.get(expected, expected),
                        locator={"kind": "text", "source_path": selected},
                        context={"parent_ref": prefix, "array_index": sample_index}))
            where = {**_node_location(body, sample, body_locator, offset), "array_index": sample_index,
                     "parent_path": "FlightRealtimeLog.realtime_info"}
            yield ReadRecord(tuple(sample_fields) + (_aux("__parsed.record_role", "aircraft_sample", where),), where,
                             record.source_sequence, parent_locator=location, element_index=sample_index,
                             record_kind="realtime_sample", record_key=key + f"-sample-{sample_index}", parent_key=key,
                             context={"structure": structure})
    pattern = r"DroneErrorMsg\s+flightExceptionEvent\s+event:\s*(?P<event>[A-Z][A-Z0-9_]*)"
    for index, match in enumerate(re.finditer(pattern, text)):
        where = _range(text, record.locator, match.start(), match.end())
        yield ReadRecord((_aux("__parsed.event_code", match.group("event"),
                               _range(text, record.locator, match.start("event"), match.end("event")),
                               source_token=True, occurrence=index),
                          _aux("__parsed.warning_class", "unconfirmed", where)), where, record.source_sequence,
                         record_kind="android_message", context={"structure": {"message_kind": "DroneErrorMsg"},
                            "issues": ("WARNING_SEMANTICS_UNCONFIRMED",)})


def _inner_string(raw):
    value, offset = 0, 0
    for shift in range(0, 70, 7):
        if offset >= len(raw):
            raise fail("PARSE_TRUNCATED_RECORD", "The MMKV string length is incomplete.", "plugin.hover.android")
        byte = raw[offset]
        offset += 1
        if shift == 63 and byte > 1:
            raise fail("PARSE_INVALID_VARINT", "The MMKV string length exceeds uint64.", "plugin.hover.android")
        value |= (byte & 127) << shift
        if byte < 128:
            break
    else:
        raise fail("PARSE_INVALID_VARINT", "The MMKV string length does not terminate.", "plugin.hover.android")
    if offset + value != len(raw):
        raise fail("PARSE_TRUNCATED_RECORD", "The MMKV inner string does not fill its declared range.", "plugin.hover.android")
    try:
        return raw[offset:].decode("utf-8", errors="strict"), offset
    except UnicodeDecodeError:
        raise fail("PARSE_DECODE_FAILED", "The MMKV account string is not UTF-8.", "plugin.hover.android") from None


def decode_mmkv(record, context):
    key_field, raw_field = record.fields
    if key_field.value_state != "present" or key_field.value not in {
            "KEY_LATEST_LOGIN_ACCOUNT", "KEY_LOGIN_INFO", "key_support_params_latest_sn"}:
        return None
    key = key_field.value
    value, prefix_length = _inner_string(raw_field.value)
    locator = {**raw_field.locator, "byte_offset": raw_field.locator["byte_offset"] + prefix_length,
               "byte_length": len(value.encode("utf-8")), "inner_length_prefix_offset": raw_field.locator["byte_offset"]}
    fields = [replace(key_field, field_path="__parsed.mmkv.key", origin="source_value"),
              ParsedField(key, value, locator=locator, context={"source_semantics": {}, "inner_string": True})]
    if key == "KEY_LOGIN_INFO":
        fields = [item for item in fields if item.field_path != key]
        for child in JsonReader().parse_value(value, {"fields": ["/userInfo/email"]}, lambda: None):
            for item in child.fields:
                item = replace(item, field_path="KEY_LOGIN_INFO.userInfo.email",
                               locator={**item.locator, "embedded": True, "container_field": key,
                                        "container_locator": locator})
                fields.append(_typed(item, "str"))
    return replace(record, fields=tuple(fields) + _namespace(context.logical_path, record.locator),
                   record_kind="mmkv_entry", context={**record.context, "record_role": "stored_account",
                                                       "crc_verified": False, "deletion_state": "not_interpreted"})


def decode_stored_app(record, context):
    identifiers = [item for item in record.fields if item.field_path == "/app_identifier" and item.value_state == "present"]
    if len(identifiers) != 1 or identifiers[0].value != PACKAGE:
        raise fail("PARSE_PROFILE_MISMATCH", "Stored app metadata does not identify the HOVER package.", "plugin.hover.android")
    fields = []
    for item in record.fields:
        name = item.field_path.lstrip("/")
        if name not in APP_KEYS:
            continue
        converted = replace(item, field_path=name)
        if name == "version_code":
            if item.value_state == "present" and type(item.value) not in {int, str}:
                converted = _typed(converted, "str")
        else:
            converted = _typed(converted, "str")
        fields.append(converted)
    return replace(record, fields=tuple(fields) + _namespace(context.logical_path, record.locator),
                   record_kind="app_metadata", context={**record.context, "record_role": "stored_app_session_metadata"})


def decode_stored_device(source):
    companion = source.companion("session_app")
    current = source.context.logical_path
    other = companion.context.logical_path
    if (not current.endswith("/native/device.json") or not other.endswith("/native/app.json")
            or current.rsplit("/", 1)[0] != other.rsplit("/", 1)[0]
            or not re.search(r"(?:^|/)open-sessions/[^/]+/native/device\.json$", current)):
        raise fail("PARSE_PROFILE_MISMATCH", "Device metadata needs app.json from the same original crash session.", "plugin.hover.android")
    with companion.open() as cursor:
        app_bytes = cursor.read_exact(companion.size)
    app_records = tuple(JsonReader().parse_value(app_bytes, {"fields": ["/app_identifier"]}, source.check_cancel))
    app_fields = tuple(item for record in app_records for item in record.fields)
    if len(app_fields) != 1 or app_fields[0].value_state != "present" or app_fields[0].value != PACKAGE:
        raise fail("PARSE_PROFILE_MISMATCH", "The companion app.json does not identify the HOVER package.", "plugin.hover.android")
    with source.open() as cursor:
        device_bytes = cursor.read_exact(source.size)
    for record in JsonReader().parse_value(device_bytes, {}, source.check_cancel):
        model = [item for item in record.fields if item.field_path == "/build_model"]
        if len(model) != 1 or model[0].value_state != "present" or not isinstance(model[0].value, str):
            raise fail("PARSE_INVALID_TYPE", "Stored device metadata needs a string build_model.", "plugin.hover.android")
        fields = tuple(replace(item, field_path=item.field_path.lstrip("/")) for item in record.fields)
        yield replace(record, fields=fields + _namespace(current, record.locator), record_kind="device_metadata",
                      context={**record.context, "record_role": "stored_crash_session_device",
                               "verified_companion_file_ref": str(companion.context.file_ref)})


def decode_package_metadata(record, context):
    text = _source_text(record)
    first = re.match(r"\s*Package \[(?P<package>[^\]]+)\]", text)
    if first is None or first.group("package") != PACKAGE:
        return None
    fields = [ParsedField("Package.package", PACKAGE,
                          locator=_range(text, record.locator, first.start("package"), first.end("package")))]
    for name, pattern, convert, kind in (
        ("versionName", r"(?m)^\s*versionName=(?P<value>[^\r\n]*)", str, "string"),
        ("versionCode", r"(?m)^\s*versionCode=(?P<value>[0-9]+)(?=\s|$)", int, "int"),
    ):
        matches = tuple(re.finditer(pattern, text))
        if len(matches) > 1:
            raise fail("PARSE_AMBIGUOUS_RECORD", "An acquisition Package block repeats a selected property.", "plugin.hover.android")
        if matches:
            match = matches[0]
            fields.append(ParsedField("Package." + name, convert(match.group("value")), data_type=kind,
                                      locator=_range(text, record.locator, match.start("value"), match.end("value"))))
        else:
            fields.append(ParsedField("Package." + name, value_state="absent", data_type=kind,
                                      locator={"kind": "text", "source_path": "Package." + name}))
    return replace(record, fields=tuple(fields), record_kind="acquisition_metadata",
                   context={**record.context, "record_role": "acquisition_metadata"})


def get_profiles():
    return (
        profile("android", "app_log", (ExtractionDefinition(
            "primary", "text-v1", "android_message",
            {"mode": "block", "block_start": "^" + CLOCK, "line_ending": "lf", "encoding": "utf-8"},
            decoder_with_context=decode_log),)),
        profile("android", "mmkv_account", (ExtractionDefinition(
            "primary", "mmkv-v1", "mmkv_entry",
            {"keys": ["KEY_LATEST_LOGIN_ACCOUNT", "KEY_LOGIN_INFO", "key_support_params_latest_sn"]},
            decoder_with_context=decode_mmkv),)),
        profile("android", "stored_app", (ExtractionDefinition(
            "primary", "json-v1", "app_metadata", {"fields": ["/" + name for name in APP_KEYS]},
            decoder_with_context=decode_stored_app),)),
        profile("android", "stored_device", (ExtractionDefinition(
            "primary", "decoder-v1", "device_metadata",
            {"companions": {"session_app": "session_app"}, "required_companions": ["session_app"]},
            file_decoder=decode_stored_device),)),
        profile("android", "acquisition_package", (ExtractionDefinition(
            "primary", "text-v1", "acquisition_metadata",
            {"mode": "block", "block_start": r"^\s*Package \[[^\]]+\]", "line_ending": "lf"},
            decoder_with_context=decode_package_metadata),)),
    )
