"""Verify HOVER log records before selecting a parser profile."""

import json
import math
import re
from collections.abc import Callable
from datetime import datetime, time
from pathlib import Path
from typing import BinaryIO

from .models import FormatProbe


_SAMPLE_BYTES = 4 * 1024 * 1024
_BLOCK_BYTES = 128 * 1024
_READ_BYTES = 8 * 1024
_TOKEN_LIMIT = 32
_ANDROID_CLOCK = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{1,3}(?=\s)"
_IOS_CLOCK = rb"\d{2}:\d{2}:\d{2}\.\d{3}(?=\s)"
_AIRCRAFT_START = re.compile(rb"^\[[0-9]+(?:\.[0-9]+)? \d{4}-", re.MULTILINE)
_ANDROID_START = re.compile(rb"^" + _ANDROID_CLOCK.encode("ascii"), re.MULTILINE)
_IOS_START = re.compile(rb"^" + _IOS_CLOCK, re.MULTILINE)
_AIRCRAFT_PREFIX = re.compile(
    r"^\[[0-9]+(?:\.[0-9]+)? (?P<clock>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[[A-Z]\|[^\]\r\n]+\]: ",
)
_ANDROID_TIMESTAMP = re.compile(_ANDROID_CLOCK)
_ANDROID_BASE = re.compile(_ANDROID_CLOCK + r"\s+\S+\s+[A-Z]+\s+\S+\s+BaseApplication\s+")
_ANDROID_WRAPPER = re.compile(
    r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|#\s*cn\.zerozero\.proto\.h130\.(?P<name>[A-Za-z_]\w*)@[a-fA-F0-9]+""",
    re.ASCII,
)
_IOS_WRAPPER = re.compile(
    r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|<H130PB(?P<name>[A-Za-z0-9_]+)\s+0x[a-fA-F0-9]+>:\s*(?=\{)""",
    re.ASCII,
)
_BASE_FIELDS = {
    "os": str, "osVersion": str, "phoneModel": str, "phoneBrand": str, "phoneHardware": str,
    "versionName": str, "versionCode": int,
}
_STATE_FIELDS = {
    **dict.fromkeys(("idle", "pre_takeoff", "taking_off", "flying_manual", "landing"), "object"),
    "flying_traj.substate": "string", "flying_traj.task": "string", "fly_back.condition": "string",
}
_VIDEO_FIELDS = {
    **dict.fromkeys(("file_name", "state", "video_file_name"), "string"),
    **dict.fromkeys(("start_timestamp", "system_boot_time_ms"), "integer"),
}
_REALTIME_FIELDS = {
    **dict.fromkeys(("timestamp", "boot_timestamp", "battery_info.percent", "battery_info.voltage",
                     "realtime_info.timestamp"), "integer"),
    **dict.fromkeys(("gimbal_pitch", "battery_info.power", "realtime_info.heading"), "float"),
    "allterrain_effective_state": "boolean", "flight_mode.type": "string", "fusing_source": "string",
}
_TIME_REQUEST = {
    "set_time_utc_request.time_utc": "integer", "set_time_utc_request.time_zone": "integer",
    "set_time_utc_request.time_zone_str": "string", "start_recording_sync_request": "object",
}
_TIME_RESPONSE = {
    "set_time_utc_response": "object", "start_recording_sync_response.timestamp": "integer",
    "start_recording_sync_response.monotonic_timestamp_ms": "integer",
}
_ACTIVATE_RESPONSE = {
    "get_activate_state_response.manufacture_info.sn": "string",
}
_ANDROID_FIELDS = {
    "FlightRealtimeLog": _REALTIME_FIELDS,
    "CaptainInfo": _STATE_FIELDS,
    "CanDynamicControl": {"can_dynamic_control": "boolean"},
    "HeartBeatInfo": {"system_state.battery_soc_pct": "integer", "flight_mode.type": "string",
                      "camera_state.state": "string", "can_dynamic_control.can_dynamic_control": "boolean"},
    "VideoRecording": {**_VIDEO_FIELDS, "state_value": "integer"},
    "RpcRequest": _TIME_REQUEST,
    "RpcResponse": {**_TIME_RESPONSE, **_ACTIVATE_RESPONSE, "get_flight_mode_response.type": "string",
                    "get_gps_status_info_response": "string", **{
                        "get_flight_status_response." + name: kind for name, kind in _STATE_FIELDS.items()
                    }},
}
_IOS_FIELDS = {
    "FlightRealtimeLog": _REALTIME_FIELDS,
    "CaptainInfo": _STATE_FIELDS,
    "EventPb": {
        **{"flight_status_change_event." + name: kind for name, kind in _STATE_FIELDS.items()},
        **{"camera_event.video_recording_state." + name: kind for name, kind in _VIDEO_FIELDS.items()},
        "can_dynamic_control_event.can_dynamic_control": "boolean",
    },
    "RpcRequest": {**_TIME_REQUEST, "takeoff_request": "object", "abort_flight_new_request.return_type": "string"},
    "RpcResponse": {**_TIME_RESPONSE, **_ACTIVATE_RESPONSE, "takeoff_response": "object",
                    "abort_flight_new_response": "object", "heartbeat_info_response.can_dynamic_control.can_dynamic_control":
                    "boolean", **{
                        "heartbeat_info_response.captain_info." + name: kind for name, kind in _STATE_FIELDS.items()
                    }},
    "VideoRecording": _VIDEO_FIELDS,
}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STRING = re.compile(r'''"(?:[^"\\\x00-\x1f]|\\.)*"|'(?:[^'\\\x00-\x1f]|\\.)*' ''', re.X)
_ADJACENT = re.compile(r"(true|false|[A-Z][A-Z0-9_]*)(?=[a-z][A-Za-z0-9_]*\s*[:{])")
_GAP = re.compile(r"(?:[\s,;]+|#[^\r\n]*)*")
_SPACE = re.compile(r"(?:\s+|#[^\r\n]*)*")
_RPC_HEADER = re.compile(r"^\[rpc\]\s+Req:\s*[0-9]+(?:[ \t]+Rep:\s*[0-9]+)?[ \t]+-[ \t]*")
_RPC_END = re.compile(r"(?:\.[ \t]*spent time:[0-9]+)?")
_RPC_OMITTED = re.compile(r"data length too long:\s*[0-9]+, ignore print\. spent time:[0-9]+")
_MISSION = re.compile(
    r"(?:Detected fc state changed to [A-Z0-9_]+|Enter Mission: [A-Za-z0-9_]+|"
    r"BT [A-Za-z0-9_]+ halt status: [A-Za-z0-9_]+)",
)
_DETECTION = "[det(cls score xyxywh)]"
_DETECTION_ITEM = re.compile(
    r"[A-Za-z][A-Za-z0-9_-]*-type:\s*[+-]?[0-9]+\s*,\s*(" + _NUMBER.pattern + r")"
    r"(?:\s*,\s*[+-]?[0-9]+){6}",
)


class _Message:
    def __init__(self, text: str):
        self.text = text
        self.position = 0
        self.fields: dict[str, set[str]] = {}

    def peek(self) -> str:
        self.position = _GAP.match(self.text, self.position).end()
        return self.text[self.position:self.position + 1]

    def object(self, base: str, depth: int, *, enclosed: bool) -> None:
        if enclosed:
            self.position += 1
        while char := self.peek():
            if char == "}" and enclosed:
                self.position += 1
                return
            name = self.match_name()
            separator = self.peek()
            if separator in (":", "="):
                self.position += 1
            elif separator != "{":
                raise ValueError
            self.value(base + name, depth + 1)
        if enclosed:
            raise ValueError

    def match_name(self) -> str:
        token = _STRING.match(self.text, self.position)
        if token:
            self.position = token.end()
            return token[0][1:-1]
        token = _NAME.match(self.text, self.position)
        if not token:
            raise ValueError
        self.position = token.end()
        return token[0]

    def value(self, path: str, depth: int) -> None:
        if depth > _TOKEN_LIMIT:
            raise ValueError
        char = self.peek()
        if char == "{":
            self.object(path + ".", depth, enclosed=True)
            kind = "object"
        elif char == "[":
            self.array(path, depth)
            return
        elif char in ('"', "'"):
            self.match_name()
            kind = "string"
        elif number := _NUMBER.match(self.text, self.position):
            self.position = number.end()
            kind = "float" if any(char in number[0] for char in ".eE") else "integer"
            if not math.isfinite(float(number[0])):
                raise ValueError
        else:
            adjacent = _ADJACENT.match(self.text, self.position)
            if adjacent:
                name = adjacent[0]
                self.position = adjacent.end()
            elif char:
                name = self.match_name()
            else:
                raise ValueError
            kind = {"true": "boolean", "false": "boolean", "null": "null"}.get(name, "string")
        self.fields.setdefault(path, set()).add(kind)

    def array(self, path: str, depth: int) -> None:
        self.fields.setdefault(path, set()).add("array")
        self.position += 1
        while True:
            self.position = _SPACE.match(self.text, self.position).end()
            char = self.text[self.position:self.position + 1]
            if char == "]":
                self.position += 1
                return
            if not char or char in ",;":
                raise ValueError
            self.value(path, depth + 1)
            end = self.position
            self.position = _SPACE.match(self.text, self.position).end()
            if self.text.startswith(",", self.position):
                self.position += 1
            elif not self.text.startswith("]", self.position) and end == self.position:
                raise ValueError


def _message(text: str, *, enclosed: bool = False) -> _Message | None:
    try:
        parsed = _Message(text)
        braced = parsed.peek() == "{"
        if enclosed and not braced:
            return None
        parsed.object("", 0, enclosed=braced)
        return parsed
    except ValueError:
        return None


def _schema_matches(parsed: _Message, schema: dict[str, str]) -> bool:
    identified = False
    for name in parsed.fields.keys() & schema.keys():
        observed = parsed.fields[name] - {"null"}
        expected = {"integer", "float"} if schema[name] == "float" else {schema[name]}
        if not observed <= expected:
            return False
        identified |= bool(observed)
    return identified


def _android_message(text: str, *, verify_base_application: bool) -> str | None:
    if verify_base_application and (base := _ANDROID_BASE.match(text)):
        start = text.find("{", base.end())
        if start != -1:
            try:
                data = json.loads(text[start:])
            except (ValueError, RecursionError):
                data = None
            if isinstance(data, dict) and all(type(data.get(key)) is kind for key, kind in _BASE_FIELDS.items()):
                return "BaseApplication"
    matches = [match for match in _ANDROID_WRAPPER.finditer(text) if match["name"]]
    for index, match in enumerate(matches):
        if not (schema := _ANDROID_FIELDS.get(match["name"])):
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()
        if body.endswith("]") and "[" in text[:match.start()]:
            parsed = _message(body[:-1])
            if parsed and not parsed.peek() and _schema_matches(parsed, schema):
                return match["name"]
        parsed = _message(body)
        if parsed and not parsed.peek() and _schema_matches(parsed, schema):
            return match["name"]
    return None


def _ios_message(text: str) -> str | None:
    for match in _IOS_WRAPPER.finditer(text):
        if (schema := _IOS_FIELDS.get(match["name"])) and (parsed := _message(text[match.end():], enclosed=True)):
            if _schema_matches(parsed, schema):
                return "H130PB" + match["name"]
    return None


def _aircraft_message(text: str, name: str, *, is_camera_log: bool) -> str | None:
    if (prefix := _AIRCRAFT_PREFIX.match(text)) is None:
        return None
    datetime.fromisoformat(prefix["clock"])
    body = text[prefix.end():].strip()
    if name in {"control_engine.log", "exception_manager.log"} and "\n\0" in body:
        content, _, tail = body.partition("\n\0")
        if not tail.strip("\0"):
            body = content
    if (wrapper := _RPC_HEADER.match(body)) is not None:
        payload = body[wrapper.end():]
        if _RPC_OMITTED.fullmatch(payload):
            return "aircraft_rpc_omission"
        parsed = _message(payload, enclosed=True)
        if parsed and parsed.fields and _RPC_END.fullmatch(payload[parsed.position:].strip()):
            return "aircraft_rpc"
    if body.startswith("Report captain info(") and body.endswith(")"):
        parsed = _message(body.removeprefix("Report captain info(")[:-1])
        if parsed and not parsed.peek() and _schema_matches(parsed, _STATE_FIELDS):
            return "aircraft_captain_info"
    if _MISSION.fullmatch(body):
        return "aircraft_mission_event"
    for marker, ending in (("PublishToModules:", r""), ("PublishToApp:", r"Size:[ \t]*[0-9]+")):
        if body.startswith(marker):
            payload = body.removeprefix(marker)
            parsed = _message(payload, enclosed=bool(ending))
            if parsed and parsed.fields and re.fullmatch(ending, payload[parsed.position:].strip()):
                return "aircraft_publication"
    if _DETECTION in body:
        items = body.split(_DETECTION, 1)[1].strip().strip("&").split("&")
        if all((match := _DETECTION_ITEM.fullmatch(item.strip())) and math.isfinite(float(match[1])) for item in items):
            return "aircraft_detection_list"
    if is_camera_log and body in {"StartVideo", "StartVideo Done", "StopVideo"}:
        return "aircraft_recording_state"
    return None


def _probe(
    stream: BinaryIO, start: re.Pattern[bytes], markers: tuple[bytes, ...], verify: Callable[[str], str | None],
) -> FormatProbe:
    scanned = 0
    block: bytearray | None = None
    partial = b""
    skip_line = False

    def validate(candidate: bytearray) -> FormatProbe | None:
        if not any(marker in candidate for marker in markers):
            return None
        try:
            structure = verify(candidate.decode("utf-8"))
        except ValueError:
            return None
        if structure:
            return FormatProbe(
                "text", None, "identified", "Verified a supported HOVER log record.",
                details={"matched_structure": structure, "sampled_bytes": scanned},
            )
        return None

    while scanned < _SAMPLE_BYTES:
        limit = min(_READ_BYTES, _SAMPLE_BYTES - scanned)
        chunk = stream.read(limit)
        eof = len(chunk) < limit
        first = not scanned
        scanned += len(chunk)
        if first:
            chunk = chunk.removeprefix(b"\xef\xbb\xbf")
        if skip_line:
            line_end = chunk.find(b"\n")
            if line_end < 0:
                if eof:
                    break
                continue
            chunk = chunk[line_end + 1:]
            skip_line = False
        data = partial + chunk
        complete = len(data) if eof else data.rfind(b"\n") + 1
        partial = data[complete:]
        previous = 0
        for boundary in start.finditer(data, 0, complete):
            position = boundary.start()
            if block is not None and len(block) + position - previous <= _BLOCK_BYTES:
                block.extend(data[previous:position])
                if probe := validate(block):
                    return probe
            block = bytearray()
            previous = position
        if block is not None and len(block) + complete - previous <= _BLOCK_BYTES:
            block.extend(data[previous:complete])
        else:
            block = None
        if len(partial) > _BLOCK_BYTES:
            partial = b""
            block = None
            skip_line = True
        if eof:
            if block and (probe := validate(block)):
                return probe
            break
    return FormatProbe(
        None, None, "unknown", "No complete supported HOVER log record was found in the sample.",
        details={"sampled_bytes": scanned, "sample_limited": scanned == _SAMPLE_BYTES},
    )


def hover_android_log_check(stream: BinaryIO, path: Path) -> FormatProbe:
    parts = tuple(part.casefold() for part in path.parts)
    scoped = parts[-4:-1] == ("files", "applog", "hoverx1") and parts[-1].endswith("_android_mx.log")

    def verify(text: str) -> str | None:
        datetime.fromisoformat(_ANDROID_TIMESTAMP.match(text)[0])
        return _android_message(text, verify_base_application=scoped)

    return _probe(stream, _ANDROID_START, (b"BaseApplication", b"cn.zerozero.proto.h130."), verify)


def hover_ios_log_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    def verify(text: str) -> str | None:
        time.fromisoformat(text[:12])
        return _ios_message(text)

    return _probe(stream, _IOS_START, (b"<H130PB",), verify)


def hover_aircraft_log_check(stream: BinaryIO, path: Path) -> FormatProbe:
    name = path.name.casefold()
    is_camera_log = name == "camera_service.log" and any(
        part.casefold() == "camera_service_log" for part in path.parts[:-1]
    )
    markers = (b"[rpc]", b"Report captain info(", b"Detected fc state changed to ", b"Enter Mission:", b"halt status:",
               b"PublishToModules:", b"PublishToApp:", b"[det(cls score xyxywh)]", b"StartVideo", b"StopVideo")
    return _probe(stream, _AIRCRAFT_START, markers, lambda text: _aircraft_message(text, name, is_camera_log=is_camera_log))
