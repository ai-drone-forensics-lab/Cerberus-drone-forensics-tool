"""HOVER aircraft reading rules; values retain their original units and roles."""

from collections import Counter
from dataclasses import replace
import math
import re
from uuid import uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.text_boundaries import balanced_span
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition
from cerberus_engine.plugin_runtime.decoder import DecoderContext
from .common import (SQLITE_OPTIONS, component_metadata, field, node_locator,
                     parse_message, parse_proto, profile, walk_nodes)


MODULE = "plugin.hover_x1_pro.aircraft"
EOF_NUL_POLICY = "hover-aircraft-text-eof-nul-v2"
INT = re.compile(r"^[+-]?[0-9]+$")
NUMBER = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
PREFIX = re.compile(r"\[(?P<elapsed>[0-9]+(?:\.[0-9]+)?) (?P<clock>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[(?P<level>[A-Z])\|(?P<module>[^\]]+)\]: ")
MEDIA_COLUMNS = ("userid", "uuid", "type", "createtime", "path", "size", "thumbpath", "thumbsize",
                 "animated", "ansize", "metasize", "cameradata", "randombytes", "sensordata", "transfermark",
                 "sid", "gid", "dof", "dtf", "ood")
SIDECAR_KEYS = ("VideoPath", "VideoWebpPath", "VideoStaticPath", "VideoWidth", "VideoHeight", "VideoFPS",
                "StartSystime", "VideoCodecType", "VideoHDR", "VideoHoverCine", "VideoHLG", "TotalFrameCount",
                "FirstFrameID", "FirstFrameTS", "EndFrameID", "EndFrameTS", "Duration", "TrajectoryMode",
                "Feature2Mode", "SceneMode", "EffectMode", "MCTF", "AntiBanding", "ZoomConfig", "AwbMode",
                "LostFrame", "EncoderDropFrame")
SIDECAR_INTS = frozenset(("VideoWidth", "VideoHeight", "TotalFrameCount", "FirstFrameID", "FirstFrameTS",
                          "EndFrameID", "EndFrameTS", "LostFrame", "EncoderDropFrame"))
WAYPOINT_COLUMNS = ("t", "x", "y", "z", "yaw")
TRAJECTORY_COLUMNS = ("utc_time", "presentation_time", "flight_time", "altitude", "source", "gps_status",
                      "latitude", "longitude", "flight_speed", "flight_distance")
CONFIG_MODES = ("hover", "reveal", "follow", "orbit", "overhead", "hover_snapshot", "wilderness_follow",
                "reveal_follow", "direct_follow", "skiing_follow", "riding_follow", "hitchcock", "room_tour",
                "party_mode", "spiral")
CONFIG_PATHS = ("unit_info.version", "captain_trajectory_settings.gold_follow_settings.trajectory_params",
                          "captain_trajectory_settings.manual_settings.trajectory_params",
                          "captain_trajectory_settings.public_settings.gesture_return_enable",
                          "captain_trajectory_settings.public_settings.detect_exit_gesture",
                          *(f"captain_trajectory_settings.{mode}_settings.trajectory_params.dynamic_control_enable"
                            for mode in CONFIG_MODES))
WARNINGS = frozenset(("EVENT_ID_EMERGENCY_ABORT_DRONE_HORI_COLLISION", "EVENT_ID_EMERGENCY_BRAKE_TRACKING_TARGET_LOST",
                      "EVENT_ID_FORCE_LAND_SD_STORAGE_FULL", "EVENT_ID_FORCE_LAND_STORAGE_FULL"))
NON_WARNINGS = frozenset(("EVENT_ID_HEARTBEAT", "EVENT_ID_PRETAKEOFF", "SELFCHECK_BEFORE_PRETAKEOFF"))
RPC_BASES = ("get_activate_state", "set_time_utc", "get_flight_status", "get_flight_mode", "get_gps_status_info",
             "start_recording_sync", "heartbeat_info", "takeoff", "abort_flight_new")
RPC_NAMES = frozenset(f"{name}_{direction}" for name in RPC_BASES for direction in ("request", "response"))
STATE_PATHS = {
    "get_flight_status_response": frozenset(("idle", "pre_takeoff", "flying_traj")),
    "heartbeat_info_response.captain_info": frozenset(("idle", "pre_takeoff", "flying_manual", "landing", "flying_traj", "fly_back")),
    "": frozenset(("idle", "pre_takeoff", "taking_off", "flying_manual", "landing", "flying_traj", "fly_back")),
}
ULOG_FIELDS = {
    "sensor_gps": {"timestamp": "uint64", "lon": "float64", "lat": "float64", **dict.fromkeys(("height", "hacc", "vacc", "veln", "vele", "veld", "sacc", "pdop"), "float32"), "fix_type": "uint8", "num_sv": "uint8"},
    "drone_fusion": {"timestamp": "uint64", **dict.fromkeys(("position_x", "position_y", "position_z", "velocity_x", "velocity_y", "velocity_z", "yaw", "pitch", "roll"), "float32"), **dict.fromkeys(("is_hori_valid", "is_vert_valid", "using_fake_fusion", "fusing_source"), "int8")},
    "fusion_gps": {"timestamp": "uint64", **dict.fromkeys(("filter_gps_lat", "filter_gps_lon", "position_x", "position_y", "position_z", "velocity_x", "velocity_y", "velocity_z", "roll", "pitch", "yaw"), "float32"), **dict.fromkeys(("gps_status", "filter_gps_valid", "hori_valid", "vert_valid", "gps_health"), "uint8")},
    "sensor_motor": {"timestamp": "uint64", **dict.fromkeys(("motor_rpm_front_left", "motor_rpm_back_left", "motor_rpm_back_right", "motor_rpm_front_right"), "uint16")},
    "control_captain": {"timestamp": "uint64", **dict.fromkeys(("x", "y", "z", "yaw"), "float32"), **dict.fromkeys(("cmd_source", "cmd_frame", "hori_ctrl_type", "vert_ctrl_type", "yaw_ctrl_type"), "uint8")},
    "RCRecvInfo": {**dict.fromkeys(("timestamp", "diff_time", "recv_timestamp", "seq_num"), "uint64"), "control_src_type": "int32", **dict.fromkeys(("convert_gimbal", "convert_pitch", "convert_roll", "convert_thrust", "convert_yaw", "raw_gimbal", "raw_pitch", "raw_roll", "raw_thrust", "raw_yaw"), "float32"), "is_sport_mode": "int8"},
    "TrackerFrame": {"timestamp": "uint64", **dict.fromkeys(("frame_height", "frame_state", "frame_width", "id"), "int32"), "dist2camera": "float32", "tracking_valid": "int8"},
    "TrackerFusionInfo": {**{f"roi_bboxes[{i}]": "float32" for i in range(15)}, "roi_targets_count": "int16"},
}


def _type(value):
    return ("bool" if type(value) is bool else "int" if type(value) is int else "float" if type(value) is float
            else "string" if isinstance(value, str) else "bytes" if isinstance(value, bytes)
            else "object" if hasattr(value, "items") else "array" if isinstance(value, (tuple, list)) else "null")


def _aux(path, value, locator, *, occurrence=0, kind=None, **context):
    if kind == "object" and isinstance(value, tuple):
        context["object_pairs"] = True
    parsed = field(path, value, locator, kind=kind,
                   context={"field_group": "auxiliary", "source_semantics": {}, **context})
    return parsed if type(occurrence) is int and occurrence == 0 else replace(parsed, occurrence=occurrence)


def _role(fields, role, locator):
    return (*fields, _aux("__parsed.record_role", role, locator))


def _numeric_error(path, original, message="A numeric token does not match the supported grammar.", *, code="INVALID_NUMERIC_TOKEN"):
    return ParsedField(path, value_state="unreadable", locator=original.locator, origin="source_token",
                       diagnostic=Diagnostic(code, message, MODULE, scope="field", locator=original.locator),
                       context={"section": "auxiliary", "field_group": "auxiliary", "raw_text": original.value})


def _number(original, path, *, integer=False, preserve_integer=False, empty_is_missing=False):
    text = original.value.strip(" \t") if isinstance(original.value, str) else None
    if text == "" and empty_is_missing:
        return ParsedField(path, data_type="int" if integer else "float", value_state="absent",
            locator=original.locator, occurrence=original.occurrence, origin="syntactic_auxiliary",
            context={**original.context, "raw_text": original.value, "empty_cell_is_missing": True,
                     "section": "auxiliary", "field_group": "auxiliary"})
    pattern = INT if integer else NUMBER
    if text is None or not pattern.fullmatch(text):
        return _numeric_error(path, original)
    try:
        value = int(text) if integer or (preserve_integer and INT.fullmatch(text)) else float(text)
    except (ValueError, OverflowError):
        return _numeric_error(path, original)
    if isinstance(value, float) and not math.isfinite(value):
        return _numeric_error(path, original)
    return replace(original, field_path=path, value=value, data_type=_type(value), origin="syntactic_auxiliary", field_id=uuid4(),
                   context={**original.context, "raw_text": original.value, "section": "auxiliary", "field_group": "auxiliary"})


def _validate_ulog_fields(fields, expected):
    for item in fields:
        if item.value_state == "absent":
            raise fail("PARSE_MISSING_FIELD", "A selected ULog field is absent.", MODULE,
                       locator=item.locator, details={"field": item.field_path})
        if item.data_type != expected[item.field_path]:
            raise fail("UNSUPPORTED_FORMAT", "The selected ULog field type differs from the supported schema.", MODULE,
                       locator=item.locator, details={"field": item.field_path, "actual_type": item.data_type})


def _ulog_output(record, fields):
    context_values = dict(record.context)
    if record.locator.get("dataset") == "TrackerFusionInfo":
        context_values["issues"] = ("BBOX_LAYOUT_UNCONFIRMED",)
    return replace(record, fields=_role(fields, "aircraft_sample", record.locator),
                   record_kind="ulog_sample", context=context_values)


def _ulog(record, context):
    _validate_ulog_fields(record.fields, context.configuration["field_types"])
    return _ulog_output(record, record.fields)


def _ulog_bundle(record, context):
    dataset = record.locator.get("dataset")
    if dataset not in ULOG_FIELDS:
        return None
    available = {item.field_path: item for item in record.fields}
    selected = tuple(available.get(name) or ParsedField(name, value_state="absent",
        locator={**record.locator, "field": name}) for name in ULOG_FIELDS[dataset])
    try:
        if type(record) is not ReadRecord or type(context) is not DecoderContext:
            return _ulog(replace(record, fields=selected), replace(context,
                configuration={"field_types": ULOG_FIELDS[dataset]}))
        # The unchanged input metadata and context are already immutable.
        _validate_ulog_fields(selected, ULOG_FIELDS[dataset])
        return _ulog_output(record, selected)
    except ParserError as error:
        marker = ParsedField("__parsed.ulog.schema_supported", False, data_type="bool", locator=record.locator,
            diagnostic=replace(error.diagnostic, severity="warning", scope="field"))
        return replace(record, fields=(*record.fields, marker), record_kind="ulog_schema_unverified",
                       context={**record.context, "record_role": "raw_only"})


def _media(record, context):
    table = context.configuration["table"]
    if table == "MEDIADATA" and any(item.field_path == "uuid" and item.value_state != "present" for item in record.fields):
        raise fail("PARSE_SQLITE_CONSTRAINT", "MEDIADATA.uuid must not be NULL.", MODULE, locator=record.locator)
    fields = [replace(item, field_path=table + "." + item.field_path) for item in record.fields]
    if table == "MEDIADATA":
        fields.append(_aux("__parsed.media_time_semantics", "unconfirmed", record.locator))
    context_values = {**record.context, **({"issues": ("MEDIA_TIME_SEMANTICS_UNCONFIRMED",)} if table == "MEDIADATA" else {})}
    return replace(record, fields=_role(fields, "media_metadata", record.locator), record_kind="sqlite_row", context=context_values)


def _serial(record):
    names = {item.field_path for item in record.fields}
    if not {"hover", "board"}.issubset(names):
        raise fail("PARSE_INVALID_HEADER", "HOVER serial metadata requires hover and board keys.", MODULE)
    for index, item in enumerate(record.fields):
        if item.field_path in {"hover", "board"}:
            locator = {"kind": "text", **item.locator}
            yield ReadRecord((item,), locator, source_sequence=index, record_kind="key_value")


def _sidecar(record):
    names = {item.field_path for item in record.fields}
    if not {"VideoPath", "StartSystime"}.issubset(names):
        raise fail("PARSE_INVALID_HEADER", "A video sidecar requires VideoPath and StartSystime.", MODULE)
    collected=[]
    for index, original in enumerate(record.fields):
        if original.field_path not in SIDECAR_KEYS:
            continue
        locator = {"kind": "text", **original.locator}
        fields = [original]
        if original.value_state == "present":
            name = original.field_path
            if name in SIDECAR_INTS:
                fields.append(_number(original, f"__parsed.{name}.value", integer=True))
            elif name == "VideoFPS":
                fields.append(_number(original, "__parsed.VideoFPS.value", preserve_integer=True))
            elif name == "Duration":
                match = re.fullmatch(r"(?P<value>[+-]?[0-9]+)[ \t]*(?P<unit>ms)", original.value.strip(" \t"))
                if match:
                    fields.extend((_aux("__parsed.Duration.value", int(match["value"]), locator, raw_text=original.value),
                                   _aux("__parsed.Duration.unit", match["unit"], locator, raw_text=original.value)))
                else:
                    fields.append(_numeric_error("__parsed.Duration.value", original,
                                                 "The duration requires an integer and ms suffix.", code="UNSUPPORTED_FORMAT"))
            elif name == "VideoPath":
                basename = original.value.rsplit("/", 1)[-1]
                if basename:
                    fields.append(_aux("__parsed.video_path_basename", basename, locator))
                else:
                    fields.append(ParsedField("__parsed.video_path_basename", value_state="absent", locator=locator,
                                              context={"field_group": "auxiliary", "reason": "EMPTY_BASENAME"}))
        collected.extend(fields)
    yield ReadRecord(_role(collected, "media_metadata", record.locator), record.locator,
                     source_sequence=record.source_sequence, record_kind="sidecar_property")


def _waypoint(record):
    fields = []
    for item in record.fields:
        if item.field_path not in WAYPOINT_COLUMNS:
            continue
        parsed = _number(item, item.field_path, integer=item.field_path == "t", empty_is_missing=True)
        fields.append(replace(parsed, origin="source_value", context={**parsed.context, "field_group": "fields"}))
    return replace(record, fields=_role(fields, "waypoint", record.locator), record_kind="waypoint")


def _trajectory(record):
    fields = [item for item in record.fields if item.field_path in TRAJECTORY_COLUMNS]
    for item in fields[:]:
        if item.field_path in {"source", "gps_status"} and not NUMBER.fullmatch(item.value.strip(" \t")):
            continue
        fields.append(_number(item, "__parsed.trajectory." + item.field_path, preserve_integer=True, empty_is_missing=True))
    return replace(record, fields=_role(fields, "aircraft_sample", record.locator), record_kind="trajectory_sample")


def _config(record):
    original = record.fields[0]
    if original.value_state != "present":
        raise fail("PARSE_DECODE_FAILED", "Trajectory settings are not readable UTF-8.", MODULE, locator=original.locator)
    text = original.value
    tree = parse_proto(text)
    selected = []
    for path, node in walk_nodes(tree):
        canonical = re.sub(r"\[[0-9]+\]", "", path)
        if canonical in CONFIG_PATHS:
            selected.append((canonical, path, node, False))
        if node.kind == "object":
            for expected in CONFIG_PATHS:
                parent, name = expected.rsplit(".", 1)
                if parent == canonical and node.get(name) is None:
                    selected.append((expected, path, node, True))
    if not selected:
        raise fail("PARSE_INVALID_HEADER", "No supported trajectory settings were found.", MODULE, locator=original.locator)
    occurrences = Counter()
    for index, (path, original_path, node, missing) in enumerate(selected):
        start = original.locator["byte_offset"] + len(text[:node.start].encode("utf-8"))
        end = original.locator["byte_offset"] + len(text[:node.end].encode("utf-8"))
        locator = {"kind": "text", "byte_offset": start, "byte_length": end - start,
                   "line_start": 1 + text[:node.start].count("\n"), "line_end": 1 + text[:node.end].count("\n")}
        expected_type = "string" if path == "unit_info.version" else "object" if path.endswith("trajectory_params") else "bool"
        metadata = {"raw_token": text[node.start:node.end], "source_semantics": {}, "original_path": original_path}
        if not missing:
            metadata.update(component_metadata(node, lambda child: node_locator(text, child, original.locator)))
        if missing:
            item = ParsedField(path, data_type=expected_type, value_state="absent", occurrence=occurrences[path],
                               locator={"parent_path": original_path, "parent_locator": locator},
                               context={"source_semantics": {}, "parent_ref": original_path})
        else:
            value = node.to_value()
            actual_type = "object" if node.kind == "object" else _type(value)
            if value is not None and actual_type != expected_type:
                item = ParsedField(path, data_type=expected_type, value_state="unreadable", locator=locator,
                                   occurrence=occurrences[path], context=metadata,
                                   diagnostic=Diagnostic("PARSE_FIELD_TYPE", "A trajectory setting has an unsupported value type.",
                                                         MODULE, scope="field", locator=locator))
            else:
                item = ParsedField(path, value, data_type=actual_type, value_state="null" if value is None else "present",
                                   locator=locator, occurrence=occurrences[path], context=metadata)
        occurrences[path] += 1
        yield ReadRecord(_role((item,), "stored_setting", locator), locator, source_sequence=index,
                         record_kind="config_property")


def _relative_locator(text, start, end, locator):
    offset = locator["byte_offset"]
    first = locator.get("line_start", 1)
    return {"kind": "text", "byte_offset": offset + len(text[:start].encode("utf-8")),
            "byte_length": len(text[start:end].encode("utf-8")),
            "line_start": first + text[:start].count("\n"), "line_end": first + text[:end].count("\n")}


def _state_fields(tree, text, locator, parent_path, state_names):
    parent = tree
    if parent_path:
        for name in parent_path.split("."):
            candidates = parent.get_all(name)
            if len(candidates) != 1 or candidates[0].kind != "object":
                return ()
            parent = candidates[0]
    branches = [(name, child) for name, child in parent.members if child.kind == "object"]
    if not branches:
        return ()
    result = []
    for index, (name, child) in enumerate(branches):
        selection = "unsupported" if name not in state_names else "single" if len(branches) == 1 else "ambiguous"
        location = node_locator(text, child, locator)
        for suffix, value in (("name", name), ("parent_path", parent_path or "Report captain info("),
                              ("value", child.to_value()), ("selection", selection)):
            result.append(_aux(f"__parsed.state_branches[{index}].{suffix}", value, location, array_index=index,
                               **(component_metadata(child, lambda part: node_locator(text, part, locator))
                                  if suffix == "value" else {}),
                               kind=child.kind if suffix == "value" else None))
    return tuple(result)


def _rpc_fields(tree, text, locator, *, direction_hint=None):
    result = []
    request_code, response_code = tree.get("request_code"), tree.get("response_code")
    messages = [(name, node) for name, node in tree.members if name.endswith(("_request", "_response"))]
    role = None
    for index, (name, node) in enumerate(messages):
        direction = "request" if name.endswith("_request") else "response"
        if (request_code is not None and response_code is not None
                or direction == "request" and response_code is not None
                or direction == "response" and request_code is not None
                or direction_hint is not None and direction_hint != direction):
            direction = "unknown"
        if len(messages) == 1:
            role = direction
        values = (("message_name", name), ("direction", direction), ("payload", node.to_value()),
                  ("parent_path", "[rpc]"), ("support", "supported" if name in RPC_NAMES else "unsupported"))
        location = node_locator(text, node, locator)
        for suffix, value in values:
            result.append(_aux(f"__parsed.rpc[{index}].{suffix}", value, location, array_index=index,
                               **(component_metadata(node, lambda child: node_locator(text, child, locator))
                                  if suffix == "payload" else {}),
                               kind=node.kind if suffix == "payload" and node.kind in {"object", "array"} else None))
        if name not in RPC_NAMES:
            for suffix, value in values[:3]:
                result.append(_aux(f"__parsed.additional_rpc[{index}].{suffix}", value, location, array_index=index,
                                   **(component_metadata(node, lambda child: node_locator(text, child, locator))
                                      if suffix == "payload" else {}),
                                   kind=node.kind if suffix == "payload" and node.kind in {"object", "array"} else None))
        if name in STATE_PATHS:
            result.extend(_state_fields(tree, text, locator, name, STATE_PATHS[name]))
        if name == "heartbeat_info_response":
            result.extend(_state_fields(tree, text, locator, "heartbeat_info_response.captain_info",
                                        STATE_PATHS["heartbeat_info_response.captain_info"]))
    return result, role


def _body_fields(body, locator, filename):
    text = body.rstrip("\n")
    fields, structure, role = [], {}, None
    trailing_error, bounded_end = None, None
    if text.startswith("[rpc]"):
        begin = len("[rpc]")
        while begin < len(text) and text[begin] in " \t":
            begin += 1
        wrapper = re.match(r"Req:\s*(?P<request_code>[0-9]+)(?:[ \t]+Rep:\s*(?P<response_code>[0-9]+))?[ \t]+-[ \t]*", text[begin:])
        direction_hint = None
        outer_fields = []
        if wrapper:
            for name in ("request_code", "response_code"):
                if wrapper[name] is not None:
                    span = (begin + wrapper.start(name), begin + wrapper.end(name))
                    outer_fields.append(field(name, int(wrapper[name]), _relative_locator(text, *span, locator),
                                              context={"raw_text": wrapper[name], "source_token_name": "Req" if name == "request_code" else "Rep"}))
            direction_hint = "response" if wrapper["response_code"] is not None else "request"
            begin += wrapper.end()
            omitted = re.fullmatch(r"data length too long:\s*(?P<length>[0-9]+), ignore print(?:\. spent time:[0-9]+)?[ \t]*", text[begin:])
            if omitted:
                location = _relative_locator(text, begin, len(text), locator)
                fields.extend(outer_fields)
                fields.append(_aux("__parsed.rpc_reported_length", int(omitted["length"]),
                    _relative_locator(text, begin + omitted.start("length"), begin + omitted.end("length"), locator)))
                fields.append(ParsedField("__parsed.rpc_omitted_payload", value_state="absent", locator=location,
                    context={"section": "auxiliary", "omission_reason": "source_print_length_limit"},
                    diagnostic=Diagnostic("PARSE_MISSING_FIELD", "The source logger explicitly omitted the RPC payload.",
                        MODULE, severity="warning", locator=location)))
                return fields, {"message_kind": "rpc_payload_omitted", "wrapper": "[rpc]"}, None, None, None
            if begin >= len(text) or text[begin] != "{":
                raise fail("PARSE_TRUNCATED_RECORD", "The RPC wrapper has no complete payload object.", MODULE, locator=locator)
            _, stop = balanced_span(text, begin)
            tail = text[stop:]
            if tail and not re.fullmatch(r"\.[ \t]*spent time:[0-9]+[ \t]*", tail):
                trailer = re.match(r"(?:\.[ \t]*spent time:[0-9]+[ \t]*|[ \t]*)(?:\n|$)", tail)
                if trailer is None or trailer.end() == 0:
                    raise fail("UNSUPPORTED_FORMAT", "The RPC trailing metadata does not match its supported grammar.", MODULE, locator=locator)
                bounded_end = stop + trailer.end()
                trailing_error = fail("PARSE_TRAILING_DATA", "Unrecognized bytes follow a complete aircraft RPC message.",
                                      MODULE, locator=_relative_locator(text, bounded_end, len(text), locator),
                                      details={"trailing_bytes": len(text[bounded_end:].encode("utf-8"))})
        else:
            stop = len(text)
        payload = text[begin:stop]
        location = _relative_locator(text, begin, stop, locator)
        tree = parse_proto(payload)
        fields.extend(outer_fields)
        for item in parse_message(payload, location, repeated=("support_return_traj_type",)):
            field_role = ("time_setting_request" if item.field_path in {
                "set_time_utc_request.time_utc", "set_time_utc_request.time_zone", "set_time_utc_request.time_zone_str"}
                else "recording_sync_response" if item.field_path in {
                    "start_recording_sync_response.timestamp", "start_recording_sync_response.monotonic_timestamp_ms"}
                else None)
            fields.append(replace(item, context={**item.context, "field_role": field_role}) if field_role else item)
        extra, role = _rpc_fields(tree, payload, location, direction_hint=direction_hint)
        fields.extend(extra)
        message_names = [name for name, _ in tree.members if name.endswith(("_request", "_response"))]
        structure["message_kind"] = message_names[0] if len(message_names) == 1 else "rpc"
        structure["wrapper"] = "[rpc]"
    elif text.startswith("CaptainRequest:") and "CaptainRequestAck:" in text:
        begin = len("CaptainRequest:")
        begin += len(text[begin:]) - len(text[begin:].lstrip())
        _, request_end = balanced_span(text, begin)
        separator = re.match(r",\s*CaptainRequestAck:\s*", text[request_end:])
        if separator is None:
            raise fail("PARSE_INVALID_RECORD", "The captain response wrapper is incomplete.", MODULE, locator=locator)
        ack_start = request_end + separator.end()
        _, ack_end = balanced_span(text, ack_start)
        if not re.fullmatch(r",\s*spent time:\s*[0-9]+\s*", text[ack_end:]):
            raise fail("PARSE_TRAILING_DATA", "Unexpected bytes follow the captain response.", MODULE, locator=locator)
        payload = text[ack_start:ack_end]
        location = _relative_locator(text, ack_start, ack_end, locator)
        tree = parse_proto(payload)
        fields.extend(parse_message(payload, location))
        request = parse_proto(text[begin:request_end])
        fields.append(_aux("__parsed.captain_request", request.to_value(),
            _relative_locator(text, begin, request_end, locator),
            **component_metadata(request, lambda node: node_locator(text[begin:request_end], node,
                _relative_locator(text, begin, request_end, locator)))))
        ok = tree.get_all("is_ok")
        if len(ok) == 1 and ok[0].value is True:
            states = _state_fields(tree, payload, location, "info", STATE_PATHS[""])
            fields.extend(replace(item, value="CaptainRequestAck.info") if item.field_path.endswith(".parent_path")
                          else item for item in states)
        structure.update(message_kind="CaptainRequestAck", wrapper="CaptainRequestAck")
        role = "response_reported_state"
    elif text.startswith("write csv info:"):
        begin = len("write csv info:")
        payload = text[begin:]
        location = _relative_locator(text, begin, len(text), locator)
        fields.extend(parse_message(payload, location))
        structure.update(message_kind="TrajectoryData", wrapper="write csv info:")
        role = "aircraft_sample"
    elif text.startswith(("Fc Info:", "FC:")):
        begin = len("Fc Info:") if text.startswith("Fc Info:") else len("FC:")
        payload = text[begin:]
        location = _relative_locator(text, begin, len(text), locator)
        # Keep the complete bounded message, including quaternion and both clocks.
        # Omitted proto scalars are not synthesized as zero.
        fields.extend(parse_message(payload, location, repeated=("navigation_info.drone_motor_rpm",)))
        structure.update(message_kind="Fc Info", measurement_time_unconfirmed=True)
    elif text.startswith("Report captain info("):
        begin = len("Report captain info(")
        if not text.endswith(")"):
            raise fail("PARSE_TRUNCATED_RECORD", "The captain-info wrapper is incomplete.", MODULE, locator=locator)
        payload = text[begin:-1]
        location = _relative_locator(text, begin, len(text) - 1, locator)
        tree = parse_proto(payload)
        fields.extend(parse_message(payload, location))
        fields.extend(_state_fields(tree, payload, location, "", STATE_PATHS[""]))
        structure["message_kind"] = "Report captain info"
    elif (match := re.fullmatch(r"Detected fc state changed to (?P<state>[A-Z0-9_]+)", text)):
        fields.append(field("state", match["state"], _relative_locator(text, *match.span("state"), locator)))
        structure["message_kind"] = "fc_state_changed"
    elif (match := re.fullmatch(r"Enter Mission: (?P<mission>[A-Za-z0-9_]+)", text)):
        fields.append(field("mission", match["mission"], _relative_locator(text, *match.span("mission"), locator)))
        role, structure["message_kind"] = "mission_enter", "mission_enter"
    elif (match := re.fullmatch(r"BT (?P<mission>[A-Za-z0-9_]+) halt status: (?P<status>[A-Za-z0-9_]+)", text)):
        fields.extend(field(name, match[name], _relative_locator(text, *match.span(name), locator)) for name in ("mission", "status"))
        role, structure["message_kind"] = "mission_exit", "mission_exit"
    elif text.startswith("PublishToModules:"):
        begin = len("PublishToModules:")
        while begin < len(text) and text[begin] in " \t\r\n":
            begin += 1
        stop = len(text)
        if begin < len(text) and text[begin] == "{":
            _, stop = balanced_span(text, begin)
            tail = text[stop:]
            if tail.strip(" \t\r\n"):
                whitespace = len(tail) - len(tail.lstrip(" \t\r\n"))
                bounded_end = stop + whitespace
                trailing_error = fail("PARSE_TRAILING_DATA", "Unrecognized bytes follow a complete aircraft publication.",
                                      MODULE, locator=_relative_locator(text, bounded_end, len(text), locator),
                                      details={"trailing_bytes": len(text[bounded_end:].encode("utf-8"))})
        payload = text[begin:stop]
        location = _relative_locator(text, begin, stop, locator)
        fields.extend(parse_message(payload, location, repeated=("events.events", "exceptions.exceptions")))
        event_index = 0
        for item in fields[:]:
            if re.fullmatch(r"events\.events\[[0-9]+\]\.id", item.field_path) and item.value_state == "present":
                category = "warning" if item.value in WARNINGS else "non_warning" if item.value in NON_WARNINGS else "unconfirmed"
                fields.append(_aux("__parsed.warning_class", category, item.locator, occurrence=event_index))
                if category == "warning":
                    fields.append(_aux("__parsed.warning.code", item.value, item.locator, occurrence=event_index))
                event_index += 1
        from ..exception_events import exception_fields
        fields.extend(exception_fields(fields, payload, location))
        structure["message_kind"] = "PublishToModules"
    elif "[det(cls score xyxywh)]" in text:
        marker = text.index("[det(cls score xyxywh)]") + len("[det(cls score xyxywh)]")
        detection = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9_-]*-type):\s*(?P<class_id>[+-]?[0-9]+)\s*,\s*(?P<score>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*,\s*(?P<x1>[+-]?[0-9]+)\s*,\s*(?P<y1>[+-]?[0-9]+)\s*,\s*(?P<x2>[+-]?[0-9]+)\s*,\s*(?P<y2>[+-]?[0-9]+)\s*,\s*(?P<w>[+-]?[0-9]+)\s*,\s*(?P<h>[+-]?[0-9]+)\s*")
        matches = []
        offset = marker
        for part in text[marker:].split("&"):
            start = offset + len(part) - len(part.lstrip(" \t"))
            stripped = part.strip(" \t")
            if stripped:
                match = detection.fullmatch(text, start, start + len(stripped))
                if match is None:
                    raise fail("UNSUPPORTED_FORMAT", "A detection item does not match its supported grammar.", MODULE, locator=locator)
                matches.append(match)
            offset += len(part) + 1
        if not matches:
            raise fail("UNSUPPORTED_FORMAT", "The detection list does not match its supported grammar.", MODULE, locator=locator)
        for index, match in enumerate(matches):
            for name in ("label", "class_id", "score", "x1", "y1", "x2", "y2", "w", "h"):
                value = match[name] if name == "label" else float(match[name]) if name == "score" else int(match[name])
                if isinstance(value, float) and not math.isfinite(value):
                    raise fail("INVALID_NUMERIC_TOKEN", "A detection score must be finite.", MODULE, locator=locator)
                fields.append(replace(field(name, value, _relative_locator(text, *match.span(name), locator)), occurrence=index,
                                      context={"detection_index": index, "raw_text": match[name],
                                               "label_support": "supported" if match["label"] in {"track-type", "other-type"} else "unconfirmed"}))
            fields.append(_aux("__parsed.detection_index", index, _relative_locator(text, *match.span(), locator), occurrence=index))
        structure["message_kind"] = "det(cls score xyxywh)"
    elif filename == "camera_service.log" and text in {"StartVideo", "StartVideo Done", "StopVideo"}:
        structure["message_kind"], role = text, "recording_state"
    else:
        structure["message_kind"] = "unselected_message"
    return fields, structure, role, trailing_error, bounded_end


def _eof_nul_candidate(body, locator, original, record, context, filename, *, final_message):
    start = body.find("\0")
    size = getattr(context, "source_size", None)
    if (filename not in {"control_engine.log", "exception_manager.log", "captain.log", "track_manager.log"} or not final_message
            or context.profile_key != "hover.x1_pro.aircraft.app_log" or context.profile_version != "1"
            or type(size) is not int or size < 0 or start <= 0 or body[start - 1] != "\n"
            or body[start:].strip("\0")):
        return None
    offsets = (original.locator.get("byte_offset"), original.locator.get("byte_length"),
               record.locator.get("byte_offset"), record.locator.get("byte_length"), locator.get("byte_offset"))
    if not all(type(value) is int and value >= 0 for value in offsets):
        return None
    original_offset, original_length, record_offset, record_length, body_offset = offsets
    if (original_length != len(original.value.encode("utf-8")) or original_offset + original_length != size
            or record_offset + record_length != size or body_offset + len(body.encode("utf-8")) != size):
        return None
    return start


def _complete_publish_to_app(body):
    text = body.rstrip("\n")
    marker = "PublishToApp:"
    if not text.startswith(marker):
        return False
    start = len(marker)
    while start < len(text) and text[start] in " \t":
        start += 1
    if start == len(text) or text[start] != "{":
        return False
    _, end = balanced_span(text, start)
    if re.fullmatch(r"[ \t]+Size:[ \t]*[0-9]+[ \t]*", text[end:]) is None:
        return False
    parse_proto(text[start:end])
    return True


def _complete_captain_terminal(body, module, structure):
    if module == "FC" and structure.get("message_kind") == "fc_state_changed":
        return True
    return (module == "GetGearAction" and structure.get("message_kind") == "unselected_message"
            and re.fullmatch(r"dial_position: \[[0-9]+\] mission_type: \[[A-Z][A-Z0-9_]*\] enable_tracking: \[[01]\]",
                             body.rstrip("\n")) is not None)


def _complete_control_terminal(body, module, structure):
    if structure.get("message_kind") != "unselected_message":
        return False
    text = body.rstrip("\n")
    if module == "Camera":
        return re.fullmatch(r"camera nn_recv :[0-9]+", text) is not None
    marker = "Send request command to Captain: "
    if module != "Captain" or not text.startswith(marker):
        return False
    payload = text[len(marker):]
    if not payload.startswith("{"):
        return False
    _, end = balanced_span(payload, 0)
    if end != len(payload):
        return False
    parse_proto(payload)
    return True


def _aircraft_log(record, context):
    original = record.fields[0]
    if original.value_state != "present":
        raise fail("PARSE_DECODE_FAILED", "The aircraft log block is not readable UTF-8.", MODULE, locator=original.locator)
    text = original.value
    headers = tuple(PREFIX.finditer(text))
    if not headers or headers[0].start() != 0:
        if text.startswith("[") and "]:" not in text:
            raise fail("PARSE_TRUNCATED_RECORD", "The aircraft log prefix is incomplete.", MODULE, locator=original.locator)
        raise fail("PARSE_INVALID_HEADER", "The aircraft log prefix is invalid.", MODULE, locator=original.locator)
    filename = context.logical_path.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        body_start = header.end()
        body = text[body_start:end].rstrip("\n")
        body_end = body_start + len(body)
        locator = _relative_locator(text, header.start(), end, original.locator)
        locator["message_index"] = index
        body_locator = _relative_locator(text, body_start, body_end, original.locator)
        fields = [_aux("__parsed.log." + ("elapsed_token" if name == "elapsed" else name), header[name],
                       _relative_locator(text, *header.span(name), original.locator))
                  for name in ("elapsed", "clock", "level", "module")]
        padding_start = _eof_nul_candidate(body, body_locator, original, record, context, filename,
                                          final_message=index == len(headers) - 1)
        parse_body = body[:padding_start] if padding_start is not None else body
        body_fields, structure, role, trailing_error, bounded_end = _body_fields(parse_body, body_locator, filename)
        padding = None
        if padding_start is not None:
            complete = (filename == "control_engine.log" and structure.get("wrapper") == "[rpc]"
                        and any(re.fullmatch(r"__parsed\.rpc\[[0-9]+\]\.message_name", item.field_path) for item in body_fields)
                        or filename == "control_engine.log" and _complete_control_terminal(parse_body, header["module"], structure)
                        or filename == "exception_manager.log" and (structure.get("message_kind") == "PublishToModules"
                            or structure.get("message_kind") == "unselected_message" and _complete_publish_to_app(parse_body))
                        or filename == "captain.log" and _complete_captain_terminal(parse_body, header["module"], structure))
            if filename == "track_manager.log":
                complete = (header["module"] == "TargetTracker" and structure.get("message_kind") == "unselected_message"
                            and re.fullmatch(r"After Bytetrack, primary_traj: \[0x[0-9a-fA-F]+\], trace_state: [0-9]+, end_frame: [0-9]+, ave_roi: -?[0-9]+, -?[0-9]+, -?[0-9]+, -?[0-9]+",
                                             parse_body.rstrip("\n")) is not None)
            if trailing_error is not None or not complete:
                raise fail("PARSE_TRAILING_DATA", "The final message is outside the approved EOF NUL padding rule.", MODULE,
                           locator=_relative_locator(text, body_start + padding_start, body_end, original.locator))
            bounded_end = padding_start
            padding_locator = _relative_locator(text, body_start + padding_start, body_end, original.locator)
            padding = {"policy": EOF_NUL_POLICY, "byte_offset": padding_locator["byte_offset"],
                       "byte_length": padding_locator["byte_length"], "source_size": context.source_size, "verified_eof": True,
                       "locator": padding_locator}
        elif "\0" in body and (trailing_error is None or bounded_end is None or body.find("\0") < bounded_end):
            start = body_start + body.index("\0")
            raise fail("PARSE_INVALID_RECORD", "A NUL byte is outside the approved terminal padding range.", MODULE,
                       locator=_relative_locator(text, start, start + 1, original.locator))
        if bounded_end is not None:
            body = body[:bounded_end].removesuffix("\n")
            body_locator = _relative_locator(text, body_start, body_start + len(body), original.locator)
            locator = _relative_locator(text, header.start(), body_start + bounded_end, original.locator)
            locator["message_index"] = index
        fields.extend(body_fields)
        if role:
            fields = _role(fields, role, locator)
        metadata = {"structure": structure, "body_locator": body_locator}
        if padding is not None:
            metadata["eof_padding"] = padding
        if structure.get("message_kind") == "det(cls score xyxywh)":
            metadata["issues"] = ("BBOX_COMMON_SHAPE_UNCONFIRMED",)
        if any(item.field_path == "__parsed.warning_class" and item.value == "unconfirmed" for item in fields):
            metadata["issues"] = (*metadata.get("issues", ()), "WARNING_SEMANTICS_UNCONFIRMED")
        if structure.get("message_kind") == "TrajectoryData":
            # The printed sample UTC and the header log-written clock are
            # different observations, so keep them in parent/child records.
            key = f"aircraft-log:{record.source_sequence}:{index}"
            yield ReadRecord(tuple(fields[:4]), locator, source_sequence=record.source_sequence * 100_000 + index,
                record_kind="aircraft_message", record_key=key,
                context={**metadata, "structure": {"message_kind": "trajectory_log_written"}})
            yield ReadRecord(_role(body_fields, "aircraft_sample", body_locator), body_locator,
                source_sequence=record.source_sequence * 100_000 + index, record_kind="trajectory_log_sample",
                record_key=key + ":sample", parent_key=key, parent_locator=locator, context=metadata)
        else:
            yield ReadRecord(tuple(fields), locator, source_sequence=record.source_sequence * 100_000 + index,
                             record_kind="aircraft_message", context=metadata)
        if trailing_error is not None:
            raise trailing_error


def _ulog_definitions(datasets):
    return tuple(ExtractionDefinition("primary", "ulog-v1", "ulog_sample",
                                     {"dataset": dataset, "fields": tuple(ULOG_FIELDS[dataset]),
                                      "required_datasets": (dataset,)}, decoder_with_context=_ulog,
                                     context={"field_types": ULOG_FIELDS[dataset]}) for dataset in datasets)


def _csv_options(columns):
    return {"encoding": "utf-8-sig", "delimiter": ",", "header": True, "required_headers": columns,
            "duplicate_header_policy": "error", "row_width_policy": "error"}


def get_profiles():
    ulog_profiles = tuple(profile("aircraft", name, _ulog_definitions((dataset,))) for name, dataset in (
        ("ffc_sensor_gps", "sensor_gps"), ("ffc_drone_fusion", "drone_fusion"),
        ("ffc_fusion_gps", "fusion_gps"), ("ffc_sensor_motor", "sensor_motor"),
        ("ffc_control_captain", "control_captain"), ("captain_rc_recv_info", "RCRecvInfo"),
        ("captain_tracker_frame", "TrackerFrame"), ("captain_tracker_fusion_info", "TrackerFusionInfo")))
    aggregate = tuple(profile("aircraft", name, (ExtractionDefinition("primary", "ulog-v1", "ulog_sample",
            {"datasets": datasets, "field_schemas": {dataset: ULOG_FIELDS[dataset] for dataset in datasets}},
            decoder_with_context=_ulog_bundle),)) for name, datasets in (
        ("ffc_log", tuple(ULOG_FIELDS)),
        ("captain_ulog", ("RCRecvInfo", "TrackerFrame", "TrackerFusionInfo")),
    ))
    return (*ulog_profiles, *aggregate,
        profile("aircraft", "app_log", (ExtractionDefinition("primary", "text-v1", "aircraft_message",
                {"encoding": "utf-8", "line_ending": "lf", "mode": "block", "block_start": r"^\[[0-9]+(?:\.[0-9]+)? \d{4}-", "max_block_bytes": 8 * 1024 * 1024, "include_preamble": True}, decoder_with_context=_aircraft_log),)),
        profile("aircraft", "media_db", tuple(ExtractionDefinition("primary", "sqlite-v1", "sqlite_row",
                {"table": table, "columns": columns, **SQLITE_OPTIONS}, decoder_with_context=_media, context={"table": table})
                for table, columns in (("MEDIADATA", MEDIA_COLUMNS), ("MEDIATOTAL", ("video", "picture", "userid"))))),
        profile("aircraft", "serial", (ExtractionDefinition("primary", "text-key-value-v1", "key_value",
                {"delimiter": "=", "line_ending": "lf"}, decoder=_serial),)),
        profile("aircraft", "trajectory_settings", (ExtractionDefinition("primary", "text-v1", "config_property",
                {"mode": "document", "encoding": "utf-8", "line_ending": "lf"}, decoder=_config),)),
        profile("aircraft", "video_sidecar", (ExtractionDefinition("primary", "text-key-value-v1", "sidecar_property",
                {"delimiter": ":", "line_ending": "lf"}, decoder=_sidecar),)),
        profile("aircraft", "waypoint", (ExtractionDefinition("primary", "csv-v1", "waypoint",
                _csv_options(WAYPOINT_COLUMNS), decoder=_waypoint),)),
        profile("aircraft", "trajectory", (ExtractionDefinition("primary", "csv-v1", "trajectory_sample",
                _csv_options(TRAJECTORY_COLUMNS), decoder=_trajectory),)),
    )
