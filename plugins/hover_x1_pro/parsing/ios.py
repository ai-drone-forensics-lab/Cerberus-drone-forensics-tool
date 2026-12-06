"""HOVER iOS records, preserving source tokens and record boundaries."""

from dataclasses import replace
import re

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.json_reader import JsonReader
from cerberus_engine.parsing.readers.text_boundaries import balanced_span
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition

from .common import component_metadata, field, parse_message, parse_proto, profile


_CLOCK = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3}(?=\s)", re.MULTILINE)
_HEADER = re.compile(r"^(?P<label>设备型号|系统版本|app版本|build号|包名):[ \t]*(?P<value>[^\r\n]+)\r?$", re.MULTILINE)
_WRAPPER = re.compile(r"<(?P<class>H130PB[A-Za-z0-9_]+)\s+0x[0-9a-fA-F]+>:\s*(?P<body>\{)")
_CHANNEL = re.compile(r"\b(ble|wifi|Ble|WiFi|Bluetooth)\b")
_STATE_BRANCHES = {
    "H130PBCaptainInfo": ("", frozenset(("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back"))),
    "H130PBEventPb": ("flight_status_change_event", frozenset(("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back"))),
    "H130PBFlightRealtimeLog": ("captain_info", frozenset(("idle", "pre_takeoff", "flying_manual", "landing", "flying_traj"))),
    "H130PBRpcResponse": ("heartbeat_info_response.captain_info", frozenset(("idle", "pre_takeoff", "flying_manual", "landing", "flying_traj", "fly_back"))),
}
_RPC_MESSAGES = frozenset((
    "takeoff_request", "takeoff_response", "abort_flight_new_request", "abort_flight_new_response",
    "start_recording_sync_request", "start_recording_sync_response", "set_time_utc_request", "set_time_utc_response",
    "heartbeat_info_response",
))
_MESSAGE_FIELDS = frozenset((
    'H130PBFlightRealtimeLog.allterrain_effective_state',
    'H130PBFlightRealtimeLog.battery_info.percent',
    'H130PBFlightRealtimeLog.battery_info.power',
    'H130PBFlightRealtimeLog.battery_info.temp',
    'H130PBFlightRealtimeLog.battery_info.voltage',
    'H130PBFlightRealtimeLog.boot_timestamp',
    'H130PBFlightRealtimeLog.captain_info.flying_manual',
    'H130PBFlightRealtimeLog.captain_info.flying_traj.substate',
    'H130PBFlightRealtimeLog.captain_info.flying_traj.task',
    'H130PBFlightRealtimeLog.captain_info.idle',
    'H130PBFlightRealtimeLog.captain_info.landing',
    'H130PBFlightRealtimeLog.captain_info.pre_takeoff',
    'H130PBFlightRealtimeLog.exception.error',
    'H130PBFlightRealtimeLog.exception.error.errors',
    'H130PBFlightRealtimeLog.exception.event.event',
    'H130PBFlightRealtimeLog.flight_mode.type',
    'H130PBFlightRealtimeLog.fusing_source',
    'H130PBFlightRealtimeLog.gimbal_pitch',
    'H130PBFlightRealtimeLog.home_pos.type',
    'H130PBFlightRealtimeLog.home_pos.x',
    'H130PBFlightRealtimeLog.home_pos.y',
    'H130PBFlightRealtimeLog.home_pos.z',
    'H130PBFlightRealtimeLog.hover_link_status',
    'H130PBFlightRealtimeLog.hover_link_status.state',
    'H130PBFlightRealtimeLog.timestamp',
    'H130PBFlightRealtimeLog.wifi_rssi_value',
    'H130PBFlightRealtimeLog.wifi_signal_strength',
    'H130PBFlightRealtimeLog.realtime_info.flight_distance.direct_dist',
    'H130PBFlightRealtimeLog.realtime_info.flight_distance.horizontal_dist',
    'H130PBFlightRealtimeLog.realtime_info.flight_distance.vertical_dist',
    'H130PBFlightRealtimeLog.realtime_info.gps_status',
    'H130PBFlightRealtimeLog.realtime_info.heading',
    'H130PBFlightRealtimeLog.realtime_info.horizontal_vel',
    'H130PBFlightRealtimeLog.realtime_info.motors_rpm',
    'H130PBFlightRealtimeLog.realtime_info.pitch',
    'H130PBFlightRealtimeLog.realtime_info.position_e.type',
    'H130PBFlightRealtimeLog.realtime_info.position_e.x',
    'H130PBFlightRealtimeLog.realtime_info.position_e.y',
    'H130PBFlightRealtimeLog.realtime_info.position_e.z',
    'H130PBFlightRealtimeLog.realtime_info.position_f.type',
    'H130PBFlightRealtimeLog.realtime_info.position_f.x',
    'H130PBFlightRealtimeLog.realtime_info.position_f.y',
    'H130PBFlightRealtimeLog.realtime_info.position_f.z',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.control_source_type',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.gimbal',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.pitch',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.roll',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.thrust',
    'H130PBFlightRealtimeLog.realtime_info.rc_cmd_raw.yaw',
    'H130PBFlightRealtimeLog.realtime_info.rc_motion_info.distance_m',
    'H130PBFlightRealtimeLog.realtime_info.rc_motion_info.speed_mps',
    'H130PBFlightRealtimeLog.realtime_info.roll',
    'H130PBFlightRealtimeLog.realtime_info.terrain.height',
    'H130PBFlightRealtimeLog.realtime_info.terrain.status',
    'H130PBFlightRealtimeLog.realtime_info.timestamp',
    'H130PBFlightRealtimeLog.realtime_info.turns_angle',
    'H130PBFlightRealtimeLog.realtime_info.velocity_x',
    'H130PBFlightRealtimeLog.realtime_info.velocity_y',
    'H130PBFlightRealtimeLog.realtime_info.velocity_z',
    'H130PBFlightRealtimeLog.realtime_info.vertical_vel',
    'H130PBFlightRealtimeLog.realtime_info.water_flag',
    'H130PBFlightRealtimeLog.realtime_info.yaw',
    'H130PBCaptainInfo.fly_back.condition',
    'H130PBCaptainInfo.flying_manual',
    'H130PBCaptainInfo.flying_traj.substate',
    'H130PBCaptainInfo.flying_traj.task',
    'H130PBCaptainInfo.idle',
    'H130PBCaptainInfo.landing',
    'H130PBCaptainInfo.pre_takeoff',
    'H130PBCaptainInfo.taking_off',
    'H130PBEventPb.flight_status_change_event.fly_back.condition',
    'H130PBEventPb.flight_status_change_event.flying_manual',
    'H130PBEventPb.flight_status_change_event.flying_traj.substate',
    'H130PBEventPb.flight_status_change_event.flying_traj.task',
    'H130PBEventPb.flight_status_change_event.idle',
    'H130PBEventPb.flight_status_change_event.landing',
    'H130PBEventPb.flight_status_change_event.pre_takeoff',
    'H130PBEventPb.flight_status_change_event.taking_off',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.fly_back.condition',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.flying_manual',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.flying_traj.substate',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.flying_traj.task',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.idle',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.landing',
    'H130PBRpcResponse.heartbeat_info_response.captain_info.pre_takeoff',
    'H130PBRpcRequest.id',
    'H130PBRpcRequest.takeoff_request',
    'H130PBRpcResponse.id',
    'H130PBRpcResponse.takeoff_response',
    'H130PBRpcRequest.abort_flight_new_request.return_type',
    'H130PBRpcResponse.abort_flight_new_response',
    'H130PBRpcRequest.start_recording_sync_request',
    'H130PBRpcResponse.start_recording_sync_response.monotonic_timestamp_ms',
    'H130PBRpcResponse.start_recording_sync_response.timestamp',
    'H130PBRpcRequest.set_time_utc_request.time_utc',
    'H130PBRpcRequest.set_time_utc_request.time_zone',
    'H130PBRpcRequest.set_time_utc_request.time_zone_str',
    'H130PBRpcResponse.set_time_utc_response',
    'H130PBEventPb.camera_event.video_recording_state.file_name',
    'H130PBEventPb.camera_event.video_recording_state.start_timestamp',
    'H130PBEventPb.camera_event.video_recording_state.state',
    'H130PBEventPb.camera_event.video_recording_state.system_boot_time_ms',
    'H130PBEventPb.camera_event.video_recording_state.video_file_name',
    'H130PBVideoRecording.file_name',
    'H130PBVideoRecording.start_timestamp',
    'H130PBVideoRecording.state',
    'H130PBVideoRecording.system_boot_time_ms',
    'H130PBVideoRecording.video_file_name',
    'H130PBEventPb.can_dynamic_control_event.can_dynamic_control',
    'H130PBRpcResponse.heartbeat_info_response.can_dynamic_control.can_dynamic_control',
    'H130PBRpcResponse.get_activate_state_response.manufacture_info.sn',
    'H130PBRpcResponse.get_all_flight_modes_settings_response.follow_settings.dynamic_control_enable',
))

_ANALYTICS_FIELDS = {
    0: (
        "attributes.category", "attributes.drone_log", "attributes.duration", "attributes.hover_type",
        "attributes.label", "attributes.pageName", "attributes.page_name", "attributes.scene", "attributes.sn",
        "attributes.wifi_connect_time", "attributes.wifi_error_code", "attributes.wifi_start_time", "event",
        "properties.app_name", "properties.app_version", "properties.country_code", "properties.device_id",
        "properties.device_type", "properties.ip", "properties.language", "properties.local_country_code",
        "properties.network_type", "properties.system_version", "time", "uid",
    ),
    1: (
        "id", "name", "params.extra.droneVersion", "params.extra.email", "params.extra.latitude",
        "params.extra.longitude", "params.extra.phone", "params.extra.sn", "params.page.duration",
        "params.page.hpm", "params.page.title", "params.page.type", "seq", "timestamp", "type",
    ),
}


def _aux(path, value, locator, *, kind=None, **context):
    return field(path, value, locator, kind=kind, context=context, origin="syntax_helper")


def _pointer_path(pointer):
    result = ""
    for part in pointer.strip("/").split("/") if pointer != "/" else ():
        part = part.replace("~1", "/").replace("~0", "~")
        result += "[" + part + "]" if part.isdecimal() else ("." if result else "") + part
    return result


def _embedded_fields(value, paths, prefix, locator):
    options = {"fields": ["/" + path.replace(".", "/") for path in paths]}
    children = JsonReader().parse_value(value, options, parent_locator=locator)
    try:
        for child in children:
            for item in child.fields:
                yield replace(item, field_path=prefix + "." + _pointer_path(item.field_path),
                              locator={**item.locator, "source_field_path": prefix})
    finally:
        children.close()


def _embedded_error(path, error, locator, value):
    diagnostic = replace(error.diagnostic, scope="field", locator=locator)
    return ParsedField(path, value_state="unreadable", data_type="json", locator=locator,
                       diagnostic=diagnostic, context={"source_lookup_required": True})


def decode_preferences(record):
    selected = tuple(item for item in record.fields if item.field_path in {"/UserInfoModel", "/loginAccount"})
    if not any(item.value_state != "absent" for item in selected):
        raise fail("UNSUPPORTED_FORMAT", "No supported HOVER preference properties were found.", "plugin.hover.ios")
    for sequence, item in enumerate(selected):
        name = item.field_path.lstrip("/")
        renamed = replace(item, field_path=name)
        fields = [] if name == "UserInfoModel" and isinstance(item.value, bytes) else [renamed]
        if name == "UserInfoModel" and item.value_state == "present":
            if not isinstance(item.value, bytes):
                diagnostic = Diagnostic("PARSE_TYPE_MISMATCH", "UserInfoModel must be plist Data.",
                                        "plugin.hover.ios", scope="field", locator=item.locator)
                fields[0] = replace(renamed, diagnostic=diagnostic)
            else:
                try:
                    fields.extend(_embedded_fields(item.value, ("email",), "UserInfoModel", item.locator))
                except ParserError as error:
                    fields.append(_embedded_error("UserInfoModel.email", error, item.locator, item.value))
        fields.append(_aux("__parsed.record_role", "stored_setting", item.locator))
        yield replace(record, fields=tuple(fields), locator=item.locator,
                      source_sequence=record.source_sequence * 2 + sequence,
                      record_kind="plist_property", context={**record.context, "property": name})


def decode_container_metadata(record):
    for item in record.fields:
        if item.field_path == "/MCMMetadataIdentifier":
            yield replace(record, fields=(replace(item, field_path="MCMMetadataIdentifier"),
                                         _aux("__parsed.record_role", "input_metadata", item.locator)),
                          locator=item.locator, record_kind="plist_property")


def decode_analytics(record):
    originals = {item.field_path: item for item in record.fields}
    fields = [replace(item, field_path="ZZDataCache." + item.field_path) for item in record.fields
              if item.field_path != "content"]
    content, row_type = originals.get("content"), originals.get("type")
    context = {**record.context, "record_role": "app_event"}
    if row_type is not None and content is not None and row_type.value_state == content.value_state == "present":
        if type(row_type.value) is int and row_type.value in _ANALYTICS_FIELDS:
            try:
                nested = list(_embedded_fields(content.value, _ANALYTICS_FIELDS[row_type.value],
                                               "ZZDataCache.content", content.locator))
                fields.extend(nested)
                for item in nested:
                    if item.field_path == "ZZDataCache.content.attributes.drone_log" and item.value_state == "present":
                        try:
                            reader = JsonReader().parse_value(item.value, {"flatten": False}, parent_locator=item.locator)
                            try:
                                for child in reader:
                                    fields.extend(replace(part, field_path="__parsed.analytics.drone_log",
                                                          origin="syntax_helper") for part in child.fields)
                            finally:
                                reader.close()
                        except ParserError as error:
                            fields.append(_embedded_error("__parsed.analytics.drone_log", error,
                                                          item.locator, item.value))
            except ParserError as error:
                unreadable = _embedded_error("__parsed.analytics.content", error, content.locator, content.value)
                fields.append(replace(unreadable, origin="syntactic_auxiliary",
                                      context={**unreadable.context, "section": "auxiliary"}))
        else:
            context["issues"] = ("UNSUPPORTED_ANALYTICS_TYPE",)
    fields.append(_aux("__parsed.record_role", "app_event", record.locator))
    return replace(record, fields=tuple(fields), context=context, record_kind="analytics_row")


def _nodes_at(node, path, prefix):
    current = ((prefix, node),)
    for name in path.split(".") if path else ():
        following = []
        for parent_path, parent in current:
            children = parent.get_all(name)
            for index, child in enumerate(children):
                part = name + (f"[{index}]" if len(children) > 1 else "")
                following.append((parent_path + "." + part, child))
        current = tuple(following)
    return current


def _node_locator(node, text, body_offset, locator):
    start = body_offset + len(text[:node.start].encode("utf-8"))
    end = body_offset + len(text[:node.end].encode("utf-8"))
    return {**locator, "byte_offset": start, "byte_length": end - start,
            "line_start": locator["line_start"] + text[:node.start].count("\n"),
            "line_end": locator["line_start"] + text[:node.end].count("\n")}


def _state_fields(node, class_name, text, body_offset, locator):
    definition = _STATE_BRANCHES.get(class_name)
    if definition is None:
        return ()
    path, supported = definition
    fields = []
    index = 0
    for parent_path, parent in _nodes_at(node, path, class_name):
        if parent.kind != "object":
            continue
        candidates = [(name, child) for name, child in parent.members if child.kind == "object"]
        for name, child in candidates:
            selection = "single" if len(candidates) == 1 and name in supported else "ambiguous" if len(candidates) > 1 else "unsupported"
            base = f"__parsed.state_branches[{index}]"
            location = _node_locator(child, text, body_offset, locator)
            fields.extend((
                _aux(base + ".name", name, location, source_token=True),
                _aux(base + ".parent_path", parent_path, location),
                _aux(base + ".value", child.to_value(), location, kind=child.kind,
                     **component_metadata(child, lambda part: _node_locator(part, text, body_offset, locator))),
                _aux(base + ".selection", selection, location),
            ))
            index += 1
    return tuple(fields)


def _rpc_fields(node, class_name, text, body_offset, locator):
    if class_name not in {"H130PBRpcRequest", "H130PBRpcResponse"}:
        return ()
    fields = []
    expected = "request" if class_name == "H130PBRpcRequest" else "response"
    index = 0
    for name, child in node.members:
        if not (name.endswith("_request") or name.endswith("_response")):
            continue
        direction = "request" if name.endswith("_request") else "response"
        support = "supported" if name in _RPC_MESSAGES and direction == expected else "unsupported"
        if direction != expected:
            direction = "unknown"
        location = _node_locator(child, text, body_offset, locator)
        base = f"__parsed.rpc[{index}]"
        fields.extend((
            _aux(base + ".message_name", name, location, source_token=True),
            _aux(base + ".direction", direction, location),
            _aux(base + ".payload", child.to_value(), location,
                 kind=child.kind if child.kind in {"object", "array"} else None,
                 **component_metadata(child, lambda part: _node_locator(part, text, body_offset, locator))),
            _aux(base + ".parent_path", class_name, location),
            _aux(base + ".support", support, location),
        ))
        if support == "unsupported":
            additional = f"__parsed.additional_rpc[{index}]"
            fields.extend((_aux(additional + ".message_name", name, location),
                           _aux(additional + ".direction", direction, location),
                           _aux(additional + ".payload", child.to_value(), location,
                                kind=child.kind if child.kind in {"object", "array"} else None,
                                **component_metadata(child, lambda part: _node_locator(part, text, body_offset, locator)))))
        index += 1
    return tuple(fields)


def _samples(node):
    for value in node.get_all("realtime_info"):
        if value.kind == "array":
            yield from value.items
        else:
            yield value


def _selected(path):
    normalized = re.sub(r"\[\d+\]", "", path)
    return normalized in _MESSAGE_FIELDS or normalized == "H130PBFlightRealtimeLog.realtime_info"


def _field_roles(item):
    role = ("home_reference" if ".home_pos." in item.field_path else
            "time_setting_request" if item.field_path.startswith("H130PBRpcRequest.set_time_utc_request.") else
            "recording_sync_response" if item.field_path.startswith("H130PBRpcResponse.start_recording_sync_response.") else None)
    return replace(item, context={**item.context, "field_role": role}) if role else item


def _clock_fields(clock, locator):
    return (_aux("__parsed.log.clock", clock, locator),) if clock is not None else ()


def _header_records(record, text, base_offset):
    for index, match in enumerate(_HEADER.finditer(text)):
        start, end = match.span("value")
        location = {"kind": "text", "byte_offset": base_offset + len(text[:start].encode("utf-8")),
                    "byte_length": len(text[start:end].encode("utf-8")),
                    "line_start": record.locator["line_start"] + text[:start].count("\n"),
                    "line_end": record.locator["line_start"] + text[:end].count("\n")}
        yield ReadRecord((field(match["label"], match["value"], location),), location,
                         source_sequence=location["byte_offset"],
                         record_kind="header_label", context={"structure": {"message_kind": match["label"]}})


def decode_log(record, context):
    source = next((item for item in record.fields if item.field_path == "text"), None)
    if source is None or source.value_state != "present":
        if source is not None:
            yield replace(record, record_kind="ios_message")
        return
    text = source.value
    base_offset = source.locator.get("byte_offset", record.locator.get("byte_offset", 0))
    yield from _header_records(record, text, base_offset)
    clock_match = _CLOCK.search(text)
    clock = clock_match[0] if clock_match else None
    clock_locator = None
    if clock_match:
        clock_locator = {"kind": "text", "byte_offset": base_offset + len(text[:clock_match.start()].encode("utf-8")),
                         "byte_length": len(clock.encode("utf-8")),
                         "line_start": record.locator["line_start"] + text[:clock_match.start()].count("\n"),
                         "line_end": record.locator["line_start"] + text[:clock_match.end()].count("\n")}
    after = 0
    message_index = 0
    for wrapper in _WRAPPER.finditer(text):
        if wrapper.start() < after:
            continue
        start, end = balanced_span(text, wrapper.start("body"))
        after = end
        class_name = wrapper["class"]
        if class_name not in {"H130PBFlightRealtimeLog", "H130PBCaptainInfo", "H130PBEventPb",
                              "H130PBRpcRequest", "H130PBRpcResponse", "H130PBVideoRecording"}:
            if "Photo" in class_name or "Image" in class_name:
                raise fail("UNSUPPORTED_FORMAT", "The iOS photo wrapper is not supported.", "plugin.hover.ios")
            continue
        body = text[start:end]
        body_offset = base_offset + len(text[:start].encode("utf-8"))
        message_start = base_offset + len(text[:wrapper.start()].encode("utf-8"))
        message_end = base_offset + len(text[:end].encode("utf-8"))
        record_start = base_offset if clock_match else message_start
        locator = {"kind": "text", "byte_offset": record_start, "byte_length": message_end - record_start,
                   "wrapper_byte_offset": message_start, "wrapper_byte_length": message_end - message_start,
                   "line_start": record.locator["line_start"] if clock_match else record.locator["line_start"] + text[:wrapper.start()].count("\n"),
                   "line_end": record.locator["line_start"] + text[:end].count("\n"),
                   "message_index": message_index}
        body_locator = {**locator, "line_start": record.locator["line_start"] + text[:start].count("\n")}
        node = parse_proto(body)
        fields = tuple(_field_roles(item) for item in parse_message(body, body_locator, prefix=class_name, byte_offset=body_offset,
                                                                     repeated=("realtime_info", "motors_rpm")) if _selected(item.field_path))
        key = f"ios:{message_start}:{message_index}"
        channel_matches = tuple(_CHANNEL.finditer(text[:wrapper.start()]))
        channel = channel_matches[-1][0] if channel_matches else None
        structure = {"message_kind": class_name, "channel": channel, "wrapper_index": message_index}
        common = {"structure": structure, "source": {"channel": channel}}
        extra = _state_fields(node, class_name, body, body_offset, body_locator) + _rpc_fields(node, class_name, body, body_offset, body_locator)
        packet_fields = tuple(item for item in fields if not item.field_path.startswith(class_name + ".realtime_info["))
        if class_name == "H130PBFlightRealtimeLog":
            packet_fields += extra + _clock_fields(clock, clock_locator) + (_aux("__parsed.record_role", "packet_metadata", locator),)
            packet_context = {**common, "record_role": "packet_metadata"}
            warnings = tuple(item for item in packet_fields if re.sub(r"\[\d+\]", "", item.field_path).endswith(".exception.event.event")
                             or re.sub(r"\[\d+\]", "", item.field_path).endswith(".exception.error.errors"))
            if warnings:
                packet_fields += (_aux("__parsed.warning_class", "unconfirmed", warnings[0].locator),)
                packet_context["issues"] = ("WARNING_SEMANTICS_UNCONFIRMED",)
            # Byte offsets give every record kind one file-wide order without fixed-size slots.
            yield ReadRecord(packet_fields, locator, message_start,
                             record_kind="realtime_packet", context=packet_context, record_key=key)
            for sample_index, sample in enumerate(_samples(node)):
                if sample.kind != "object":
                    raise fail("PARSE_INVALID_RECORD", "An iOS realtime sample must be an object.", "plugin.hover.ios")
                sample_prefix = class_name + f".realtime_info[{sample_index}]"
                selected = tuple(item for item in fields if item.field_path == sample_prefix
                                 or item.field_path.startswith(sample_prefix + "."))
                sample_locator = _node_locator(sample, body, body_offset, body_locator)
                selected += (_aux("__parsed.record_role", "aircraft_sample", sample_locator),)
                yield ReadRecord(selected, sample_locator, sample_locator["byte_offset"], record_kind="realtime_sample",
                                 parent_locator=locator, element_index=sample_index, parent_key=key,
                                 context={"structure": {**structure, "array_index": sample_index},
                                          "record_role": "aircraft_sample"},
                                 record_key=key + f":sample:{sample_index}")
        else:
            role = "recording_state" if class_name == "H130PBVideoRecording" or any(
                ".camera_event.video_recording_state." in item.field_path for item in fields
            ) else "response" if class_name == "H130PBRpcResponse" else "request" if class_name == "H130PBRpcRequest" else "state_observation"
            yield ReadRecord(fields + extra + _clock_fields(clock, clock_locator) + (_aux("__parsed.record_role", role, locator),),
                             locator, message_start, record_kind="ios_message",
                             context={**common, "record_role": role}, record_key=key)
        message_index += 1


def get_profiles():
    return (
        replace(profile("ios", "app_log", (ExtractionDefinition(
            "primary", "text-v1", "ios_message",
            {"mode": "block", "block_start": r"^\d{2}:\d{2}:\d{2}\.\d{3}(?=\s)",
             "include_preamble": True, "line_ending": "lf"}, decoder_with_context=decode_log),)),
                plugin_version="0.2.11", parser_ruleset_version="hover-ios-source-order-v11"),
        profile("ios", "preferences", (ExtractionDefinition(
            "primary", "plist-v1", "plist_property", {"fields": ("/UserInfoModel", "/loginAccount"), "flatten": False},
            decoder=decode_preferences),)),
        profile("ios", "container_metadata", (ExtractionDefinition(
            "primary", "plist-v1", "plist_property", {"fields": ("/MCMMetadataIdentifier",), "flatten": False},
            decoder=decode_container_metadata),)),
        profile("ios", "analytics", (ExtractionDefinition(
            "primary", "sqlite-v1", "analytics_row", {"table": "ZZDataCache", "columns": ("id", "timeStamp", "content", "type"),
                "companions": {"wal": "wal", "shm": "shm"}}, decoder=decode_analytics),)),
    )
