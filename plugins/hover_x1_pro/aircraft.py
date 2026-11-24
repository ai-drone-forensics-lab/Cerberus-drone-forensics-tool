"""HOVER aircraft reading rules; values retain their original units and roles."""

from dataclasses import replace
import math
import re

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition
from .common import parse_message, parse_proto, profile, walk_nodes


MODULE = "plugin.hover_x1_pro.aircraft"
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
CONFIG_PATHS = frozenset(("unit_info.version", "captain_trajectory_settings.gold_follow_settings.trajectory_params",
                          "captain_trajectory_settings.manual_settings.trajectory_params",
                          "captain_trajectory_settings.public_settings.gesture_return_enable",
                          "captain_trajectory_settings.public_settings.detect_exit_gesture",
                          *(f"captain_trajectory_settings.{mode}_settings.trajectory_params.dynamic_control_enable"
                            for mode in CONFIG_MODES)))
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
    "fusion_gps": {"timestamp": "uint64", "yaw": "float32", **dict.fromkeys(("gps_status", "filter_gps_valid", "hori_valid", "vert_valid", "gps_health"), "uint8")},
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


def _aux(path, value, locator, *, occurrence=0, **context):
    return ParsedField(path, value, data_type=_type(value), locator=locator, occurrence=occurrence,
                       value_state="null" if value is None else "present", origin="source_token",
                       context={"field_group": "auxiliary", "source_semantics": {}, **context})


def _role(fields, role, locator):
    return (*fields, _aux("__parsed.record_role", role, locator))


def _numeric_error(path, original, message="A numeric token does not match the supported grammar."):
    return ParsedField(path, value_state="unreadable", locator=original.locator, origin="source_token",
                       diagnostic=Diagnostic("INVALID_NUMERIC_TOKEN", message, MODULE, scope="field", locator=original.locator),
                       context={"field_group": "auxiliary", "raw_text": original.value})


def _number(original, path, *, integer=False, preserve_integer=False):
    text = original.value.strip(" \t") if isinstance(original.value, str) else None
    pattern = INT if integer else NUMBER
    if text is None or not pattern.fullmatch(text):
        return _numeric_error(path, original)
    try:
        value = int(text) if integer or (preserve_integer and INT.fullmatch(text)) else float(text)
    except (ValueError, OverflowError):
        return _numeric_error(path, original)
    if isinstance(value, float) and not math.isfinite(value):
        return _numeric_error(path, original)
    return replace(original, field_path=path, value=value, data_type=_type(value), origin="source_token",
                   context={**original.context, "raw_text": original.value, "field_group": "auxiliary"})


def _ulog(record, context):
    expected = context.configuration["field_types"]
    for item in record.fields:
        if item.value_state == "absent":
            raise fail("PARSE_MISSING_FIELD", "A selected ULog field is absent.", MODULE,
                       locator=item.locator, details={"field": item.field_path})
        if item.data_type != expected[item.field_path]:
            raise fail("UNSUPPORTED_FORMAT", "The selected ULog field type differs from the supported schema.", MODULE,
                       locator=item.locator, details={"field": item.field_path, "actual_type": item.data_type})
    return replace(record, fields=_role(record.fields, "aircraft_sample", record.locator), record_kind="ulog_sample")


def _media(record, context):
    table = context.configuration["table"]
    if table == "MEDIADATA" and any(item.field_path == "uuid" and item.value_state != "present" for item in record.fields):
        raise fail("PARSE_SQLITE_CONSTRAINT", "MEDIADATA.uuid must not be NULL.", MODULE, locator=record.locator)
    fields = [replace(item, field_path=table + "." + item.field_path) for item in record.fields]
    if table == "MEDIADATA":
        fields.append(_aux("__parsed.media_time_semantics", "unconfirmed", record.locator))
    return replace(record, fields=_role(fields, "media_metadata", record.locator), record_kind="sqlite_row")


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
                    fields.append(_numeric_error("__parsed.Duration.value", original, "The duration requires an integer and ms suffix."))
            elif name == "VideoPath":
                basename = original.value.rsplit("/", 1)[-1]
                if basename:
                    fields.append(_aux("__parsed.video_path_basename", basename, locator))
                else:
                    fields.append(ParsedField("__parsed.video_path_basename", value_state="absent", locator=locator,
                                              context={"field_group": "auxiliary", "reason": "EMPTY_BASENAME"}))
        yield ReadRecord(_role(fields, "media_metadata", locator), locator, source_sequence=index, record_kind="sidecar_property")


def _waypoint(record):
    fields = []
    for item in record.fields:
        if item.field_path not in WAYPOINT_COLUMNS:
            continue
        parsed = _number(item, item.field_path, integer=item.field_path == "t")
        fields.append(replace(parsed, origin="source_value", context={**parsed.context, "field_group": "fields"}))
    return replace(record, fields=_role(fields, "waypoint", record.locator), record_kind="waypoint")


def _trajectory(record):
    fields = [item for item in record.fields if item.field_path in TRAJECTORY_COLUMNS]
    for item in fields[:]:
        if item.field_path in {"source", "gps_status"}:
            continue
        fields.append(_number(item, "__parsed.trajectory." + item.field_path, preserve_integer=True))
    return replace(record, fields=_role(fields, "aircraft_sample", record.locator), record_kind="trajectory_sample")


def _config(record):
    original = record.fields[0]
    if original.value_state != "present":
        raise fail("PARSE_DECODE_FAILED", "Trajectory settings are not readable UTF-8.", MODULE, locator=original.locator)
    text = original.value
    tree = parse_proto(text)
    selected = []
    for path, node in walk_nodes(tree):
        if path in CONFIG_PATHS:
            selected.append((path, node))
    if not selected:
        raise fail("PARSE_INVALID_HEADER", "No supported trajectory settings were found.", MODULE, locator=original.locator)
    for index, (path, node) in enumerate(selected):
        start = original.locator["byte_offset"] + len(text[:node.start].encode("utf-8"))
        end = original.locator["byte_offset"] + len(text[:node.end].encode("utf-8"))
        locator = {"kind": "text", "byte_offset": start, "byte_length": end - start,
                   "line_start": 1 + text[:node.start].count("\n"), "line_end": 1 + text[:node.end].count("\n")}
        value = node.to_value()
        item = ParsedField(path, value, data_type=_type(value), locator=locator,
                           context={"raw_token": text[node.start:node.end], "source_semantics": {}})
        yield ReadRecord(_role((item,), "stored_setting", locator), locator, source_sequence=index,
                         record_kind="config_property")


def _ulog_definitions(datasets):
    return tuple(ExtractionDefinition("primary", "ulog-v1", "ulog_sample",
                                     {"dataset": dataset, "fields": tuple(ULOG_FIELDS[dataset]),
                                      "required_datasets": (dataset,)}, decoder_with_context=_ulog,
                                     context={"field_types": ULOG_FIELDS[dataset]}) for dataset in datasets)


def _csv_options(columns):
    return {"encoding": "utf-8-sig", "delimiter": ",", "header": True, "required_headers": columns,
            "duplicate_header_policy": "error", "row_width_policy": "error"}


def get_profiles():
    return (
        profile("aircraft", "ffc_ulog", _ulog_definitions(("sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"))),
        profile("aircraft", "captain_ulog", _ulog_definitions(("RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"))),
        profile("aircraft", "app_log", (ExtractionDefinition("primary", "text-v1", "aircraft_message",
                {"encoding": "utf-8", "line_ending": "lf", "mode": "block", "block_start": r"^\[[0-9]+(?:\.[0-9]+)? \d{4}-", "max_block_bytes": 8 * 1024 * 1024}, decoder_with_context=_aircraft_log),)),
        profile("aircraft", "media_db", tuple(ExtractionDefinition("primary", "sqlite-v1", "sqlite_row",
                {"table": table, "columns": columns}, decoder_with_context=_media, context={"table": table})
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
