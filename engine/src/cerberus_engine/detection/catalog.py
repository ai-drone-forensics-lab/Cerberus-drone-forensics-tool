"""Artifact detection criteria and parser selection policies."""

import codecs
import hashlib
import io
import json
import math
import os
import plistlib
import re
import sqlite3
import xml.etree.ElementTree as ET
from binascii import crc_hqx
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime, time
from fnmatch import fnmatchcase
from functools import lru_cache, partial, reduce
from io import BytesIO
from itertools import accumulate
from operator import xor
from pathlib import Path, PurePosixPath, PureWindowsPath
from struct import Struct
from typing import TYPE_CHECKING, BinaryIO, NamedTuple
from urllib.parse import unquote, urlsplit
from uuid import UUID
import re

import yaml
from yaml import events

from ..evidence.readers import _open_local
from .catalog_probes import formats_for, media_format, probe_for, signature_for
from .catalog_types import Artifact, CatalogProfile
from .format_rules import BytePattern, FormatRule, FrameLayout, FrameTerminal, VersionField
from .metadata_checks import (
    _path_parts, _unique_json_object, app_container_context, application_session_check, decode_plist,
    inventory_namespaces,
    json_member_array_check, plist_array_check, plist_preferences_check, session_device_context, settings_check,
    timed_caption_check, typed_xml_leaf_check,
)
from .models import (
    CompanionRule, DetectionContext, DetectionRule, FormatProbe, MatchStage, ParserProfile, ProbeStatus,
)
from .package_check import android_package_check
from .recording_media_checks import has_realm_signature, probe_image_or_video, probe_iso_media, probe_jpeg, probe_realm
from .sqlite_schema import inspect_sqlite_with_wal, sqlite_schema_rule

if TYPE_CHECKING:
    from ..persistence.detection_store import InventoryFile


# Give each artifact a unique ID. Set "profile" to an installed parser's key.
USER_RULES = [
    # {
    #     "id": "example.flight-log",
    #     "names": "flight-*.json",
    #     "format": "json",
    #     "keys": ["flight_id", "records"],
    #     "profile": "example.model.aircraft.flight_log",
    # },
]

# Add "paths" for original-path patterns. JSON and plist keys use dotted paths from the root.
# "columns" selects CSV headers, "tables" selects SQLite columns, and "markers" selects text.
# For versioned JSON or plist, set both "version_key" and "format_version".
# Use "check" for a dedicated format probe. A "signature" or "formats" can find renamed files.
# A ".meta" suffix on "capture.json" matches "capture.json.meta".


_CONTAINER_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".img", ".cpio")
_HOVER_ROTATED_TRACKER = re.compile(r"track_manager\.[0-9]+\.log\Z")
_PLATFORM_HINTS = {
    key: (platform,)
    for platform, keys in (
        ("aircraft", "HOV01 HOV02 HOV03 HOV04 HOV05 HOV06 HOV12 HOV14 POT01 POT02 POT15 POT16 POT17 POT18 "
                     "NEO01 NEO02 NEO03 NEO04 MAV01 MAV02 MAV03 MAV04 MAV05 FIM01 FIM08"),
        ("android", "HOV07 HOV08 HOV13 POT03 POT04 POT05 POT06 POT07 POT09 FLY02 FLY04 FLY05 FLY06 FLY09 FLY10 "
                    "FIM02 FIM04 FIM06 FIM09 FIM19"),
        ("ios", "HOV09 HOV10 HOV11 POT08 POT10 POT11 POT12 POT13 POT14 FLY03 FLY07 FIM03 FIM05 FIM07 FIM10 FIM11 FIM20"),
    )
    for key in keys.split()
}


def _parts(path: str) -> tuple[str, ...]:
    normalized = path.replace("\\", "/").replace("!", "/")
    return tuple(part.casefold() for part in normalized.split("/") if part and part != ".")


def _matches_suffix(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    return bool(pattern) and len(path) >= len(pattern) and all(
        fnmatchcase(component, glob) for component, glob in zip(path[-len(pattern):], pattern, strict=True)
    )


@lru_cache(maxsize=1)
def _path_variants(original: str, parents: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Reuse the path variants across rules checking the same entry."""
    path = _parts(original)
    if not path:
        return ()
    containers = [_parts(parent) for parent in parents]
    logical_parents = [parent[:-1] for parent in containers if parent and parent[-1].endswith(_CONTAINER_SUFFIXES)]
    return (
        path,
        *(parent + path for parent in containers),
        *(parent + path for parent in logical_parents),
        tuple(part for parent in reversed(logical_parents) for part in parent) + path,
    )


def _path_matcher(artifact: Artifact) -> Callable[[str, tuple[str, ...]], tuple[MatchStage, ...]]:
    paths = tuple(_parts(path) for path in artifact.paths)
    names = tuple(name.casefold() for name in artifact.names)
    hover_rotations = artifact.id == "HOV03"

    def match(original: str, parents: tuple[str, ...]) -> tuple[MatchStage, ...]:
        if not (paths or names):
            return ()
        variants = _path_variants(original, tuple(parents))
        if not variants:
            return ()
        basename = variants[0][-1]
        rotated_tracker = hover_rotations and _HOVER_ROTATED_TRACKER.fullmatch(basename) is not None
        stages: list[MatchStage] = []
        if (paths and any(_matches_suffix(candidate, suffix) for candidate in variants for suffix in paths)
                or rotated_tracker and any(len(candidate) > 1 and candidate[-2] == "track_manager_log"
                                           for candidate in variants)):
            stages.append("S1")
        if rotated_tracker or any(fnmatchcase(basename, name) for name in names):
            stages.append("S2")
        return tuple(stages)

    return match


def _compile(artifact: Artifact) -> DetectionRule:
    match = _path_matcher(artifact)
    kind = artifact.kind
    if kind == "sqlite" and artifact.evidence.get("tables"):
        schema = sqlite_schema_rule(
            artifact.id, tables=artifact.evidence["tables"], version=artifact.evidence.get("version"), match=match,
            declared_types=artifact.evidence.get("declared_types"),
            primary_keys=artifact.evidence.get("primary_keys"),
            not_null=artifact.evidence.get("not_null"),
        )
        probe, formats, signature = schema.probe, schema.formats, schema.signature
    elif kind in {"pending", "inventory", "sqlite"}:
        probe, formats, signature = None, (), None
    else:
        probe, formats, signature = probe_for(artifact), formats_for(artifact), signature_for(artifact)
    if artifact.check is not None:
        probe = artifact.check
    if artifact.signature is not None:
        signature = artifact.signature
    if artifact.formats is not None:
        formats = artifact.formats

    reason = artifact.pending
    if probe is None and reason is None and artifact.input_check is None and artifact.entry_check is None:
        reason = "The condition table does not define a verified structure for this artifact."
    if kind in {"media", "jpeg", "mp4", "zip"} and reason is None and artifact.context_check is None:
        reason = "The file signature alone does not establish the artifact's role or acquisition context."

    def inspect(stream: BinaryIO, path: Path) -> FormatProbe:
        details = {"condition_id": artifact.id}
        if artifact.note:
            details["condition_note"] = artifact.note
        if probe is None:
            return FormatProbe(None, None, "pending", reason, details={**details, "hold_kind": "condition_unspecified"})
        checked = probe(stream, path)
        details.update(checked.details)
        details.setdefault("condition_structure_match", checked.status == "identified")
        if reason and checked.status in {"identified", "unknown"}:
            return replace(checked, status="pending", basis=reason, details={
                **details, "probe_basis": checked.basis, "hold_kind": "condition_unspecified",
            })
        return replace(checked, details=details)

    input_only = not (artifact.paths or artifact.names or formats or signature is not None)
    return DetectionRule(
        key=artifact.id, match=match, probe=inspect, formats=formats, signature=signature, version=artifact.version,
        entry_types=() if input_only else artifact.entry_types, pending_reason=reason,
        context_check=artifact.context_check, input_check=artifact.input_check, requirements=artifact.requirements,
        context_check_on_unknown=artifact.context_check_on_unknown,
        input_source_rules=artifact.input_source_rules, model_condition=artifact.model_condition,
        companions=artifact.companions, platform_hints=artifact.platform_hints or _PLATFORM_HINTS.get(artifact.id, ()),
        signature_may_occur_later=artifact.extended_signature or kind in {"text", "mmkv"},
        extended_signature=artifact.extended_signature,
        entry_check=artifact.entry_check,
        redetect_versions=artifact.redetect_versions,
        require_observed_model=artifact.require_observed_model,
        normalize_observed_model=artifact.normalize_observed_model,
        readiness_check=artifact.readiness_check,
        integrity_formats=artifact.integrity_formats,
        profiles=tuple(ParserProfile(
            key=profile.key, version=profile.version, artifact_key=artifact.id, format_version=profile.format_version,
            aircraft_model=profile.aircraft_model, manufacturer=profile.manufacturer, data_format=profile.data_format,
            format_variant=profile.format_variant, companions=profile.companions,
            content_copy_safe=profile.content_copy_safe,
        ) for profile in artifact.profiles),
    )



# Hover log records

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


# Hover ULog topics and frame validation

_MAGIC = b"ULog\x01\x12\x35"
_HEADER_SIZE = 16
_MESSAGE = Struct("<HB")
_ID = Struct("<H")
_DATA = ord("D")
_HOVER_ULOG_MAX_BYTES = 64 * 1024 * 1024
_HOVER_ULOG_BLOCK_BYTES = 256 * 1024
_MAX_DEFINITION_BYTES = 1024 * 1024
_SYNC = b"\x2f\x73\x13\x20\x25\x0c\xbb\x12"
_MIN_PAYLOAD = {ord(kind): length for kind, length in (("L", 9), ("C", 11), ("M", 3), ("P", 2), ("Q", 3))}
_HOVER_ULOG_NAME = re.compile(rb"[a-zA-Z0-9_/-]+")
_FIELD = re.compile(rb"([a-zA-Z0-9_/-]+)(?:\[([1-9][0-9]{0,4})\])? ([a-zA-Z0-9_]+)")
_TYPE_SIZES = {
    b"bool": 1, b"char": 1, b"int8_t": 1, b"uint8_t": 1, b"int16_t": 2, b"uint16_t": 2,
    b"int32_t": 4, b"uint32_t": 4, b"float": 4, b"int64_t": 8, b"uint64_t": 8, b"double": 8,
}
_INT8_ALIASES = {b"bool": b"int8_t", b"char": b"int8_t"}
_TIMESTAMP = {b"timestamp": b"uint64_t"}
_FFC = {
    b"sensor_gps": {
        **_TIMESTAMP, b"lon": b"double", b"lat": b"double",
        **dict.fromkeys(b"height hacc vacc veln vele veld sacc pdop".split(), b"float"),
        b"fix_type": b"uint8_t", b"num_sv": b"uint8_t",
    },
    b"drone_fusion": {
        **_TIMESTAMP,
        **dict.fromkeys(b"position_x position_y position_z velocity_x velocity_y velocity_z yaw pitch roll".split(),
                        b"float"),
        **dict.fromkeys(b"is_hori_valid is_vert_valid using_fake_fusion fusing_source".split(), b"int8_t"),
    },
    b"fusion_gps": {
        **_TIMESTAMP, b"yaw": b"float",
        **dict.fromkeys(b"gps_status filter_gps_valid hori_valid vert_valid gps_health".split(), b"uint8_t"),
    },
    b"sensor_motor": {
        **_TIMESTAMP,
        **dict.fromkeys(b"motor_rpm_front_left motor_rpm_back_left motor_rpm_back_right motor_rpm_front_right".split(),
                        b"uint16_t"),
    },
    b"control_captain": {
        **_TIMESTAMP, **dict.fromkeys(b"x y z yaw".split(), b"float"),
        **dict.fromkeys(b"cmd_source cmd_frame hori_ctrl_type vert_ctrl_type yaw_ctrl_type".split(), b"uint8_t"),
    },
}
_CAPTAIN = {
    b"RCRecvInfo": {
        **_TIMESTAMP, **dict.fromkeys(b"diff_time recv_timestamp seq_num".split(), b"uint64_t"),
        b"control_src_type": b"int32_t",
        **dict.fromkeys(b"convert_gimbal convert_pitch convert_roll convert_thrust convert_yaw "
                        b"raw_gimbal raw_pitch raw_roll raw_thrust raw_yaw".split(), b"float"),
        b"is_sport_mode": b"int8_t",
    },
    b"TrackerFrame": {
        **_TIMESTAMP, **dict.fromkeys(b"frame_height frame_state frame_width id".split(), b"int32_t"),
        b"dist2camera": b"float", b"tracking_valid": b"int8_t",
    },
    b"TrackerFusionInfo": {**_TIMESTAMP, b"roi_targets_count": b"int16_t"},
}
_TOPICS = {**_FFC, **_CAPTAIN}
type Field = tuple[bytes, int, bytes]
type Formats = dict[bytes, list[Field]]
type Width = tuple[int, int]


def _definition(payload: bytes) -> tuple[bytes, list[Field]]:
    name, separator, layout = payload.partition(b":")
    if not separator or not _HOVER_ULOG_NAME.fullmatch(name) or name in _TYPE_SIZES:
        raise ValueError("Invalid ULog topic name.")
    fields = []
    names = set()
    for declaration in layout.removesuffix(b";").split(b";"):
        match = _FIELD.fullmatch(declaration)
        if match is None:
            raise ValueError("Invalid ULog field declaration.")
        kind, length, field = match.groups()
        if field in names:
            raise ValueError("A ULog topic defines a field twice.")
        names.add(field)
        fields.append((kind, int(length) if length else 0, field))
    return name, fields


def _supported_topics(formats: Formats) -> set[bytes]:
    supported = set()
    for name in formats.keys() & _TOPICS.keys():
        fields = {field: (_INT8_ALIASES.get(kind, kind), length) for kind, length, field in formats[name]}
        if any(fields.get(field) != (kind, 0) for field, kind in _TOPICS[name].items()):
            continue
        if name == b"TrackerFusionInfo":
            kind, length = fields.get(b"roi_bboxes", (None, 0))
            if kind != b"float" or length < 15:
                continue
        supported.add(name)
    return supported


def _width(name: bytes, formats: Formats, widths: dict[bytes, Width], nesting: tuple[bytes, ...] = ()) -> Width:
    if name in widths:
        return widths[name]
    if name not in formats or name in nesting or len(nesting) >= 32:
        raise ValueError("A ULog topic references an unavailable field layout.")
    minimum = maximum = 0
    for kind, length, field in formats[name]:
        width = _TYPE_SIZES.get(kind)
        if width is None:
            _, width = _width(kind, formats, widths, (*nesting, name))
        maximum += width * (length or 1)
        if maximum > 65533:
            raise ValueError("A ULog topic is wider than a logged data message.")
        if not field.startswith(b"_padding"):
            minimum = maximum
    widths[name] = minimum, maximum
    return minimum, maximum


def _inspect(stream: BinaryIO, variant: str, *, max_bytes: int, block_bytes: int) -> FormatProbe:
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    header = stream.read(_HEADER_SIZE)
    if len(header) != _HEADER_SIZE or not header.startswith(_MAGIC):
        return FormatProbe(None, None, "unknown", "No complete ULog header was observed.")
    if header[7] != 1:
        return FormatProbe("ulog", None, "unsupported", "The ULog header version is unsupported.")
    if size > max_bytes:
        return FormatProbe("ulog", None, "pending", "The ULog exceeds the parser's inspection limit.",
                           details={"sample_limit_reached": True})

    formats: Formats = {}
    widths: dict[bytes, Width] = {}
    subscriptions: dict[int, tuple[bytes | None, int, int]] = {}
    subscribed_ids: set[int] = set()
    supported: set[bytes] | None = None
    recorded: set[bytes] = set()
    captain_marker = False
    remaining = size - _HEADER_SIZE
    definition_bytes = 0
    block = b""
    offset = 0
    unpack_message = _MESSAGE.unpack_from
    unpack_id = _ID.unpack_from
    try:
        while remaining:
            chunk = stream.read(min(remaining, block_bytes))
            if not chunk:
                raise ValueError("The ULog ended before its recorded size.")
            remaining -= len(chunk)
            block = block[offset:] + chunk
            block_size = len(block)
            offset = 0
            while offset + _MESSAGE.size <= block_size:
                length, kind = unpack_message(block, offset)
                start = offset + _MESSAGE.size
                end = start + length
                if end > block_size:
                    break
                offset = end
                if kind == _DATA:
                    if length < 2:
                        raise ValueError("A ULog data message lacks its subscription ID.")
                    identifier, = unpack_id(block, start)
                    subscription = subscriptions.get(identifier)
                    if subscription is None:
                        raise ValueError("A ULog data message has no active subscription.")
                    name, minimum, maximum = subscription
                    if not minimum <= length - 2 <= maximum:
                        raise ValueError("A ULog data message does not fit its declared layout.")
                    if name is not None:
                        recorded.add(name)
                    continue
                payload = block[start:end]
                if supported is None and kind in b"ALC":
                    supported = _supported_topics(formats)
                    has_ffc = bool(supported & _FFC.keys())
                    match = (not captain_marker and has_ffc) if variant == "ffc" else (
                        (captain_marker or not has_ffc) and bool(supported & _CAPTAIN.keys())
                    )
                    if not match:
                        return FormatProbe("ulog", None, "unknown", "The declared topics do not identify this HOVER variant.")
                if kind == ord("F"):
                    definition_bytes += length
                    if definition_bytes > _MAX_DEFINITION_BYTES:
                        return FormatProbe("ulog", None, "pending", "The ULog exceeds the topic definition limit.",
                                           details={"sample_limit_reached": True})
                    name, fields = _definition(payload)
                    if supported is not None or name in formats:
                        raise ValueError("A ULog topic definition is out of order or repeated.")
                    formats[name] = fields
                elif kind == ord("A"):
                    if length <= 3:
                        raise ValueError("A ULog subscription has no topic name.")
                    identifier, = unpack_id(payload, 1)
                    name = payload[3:]
                    if identifier in subscribed_ids or not any(
                        field == (b"uint64_t", 0, b"timestamp") for field in formats.get(name, ())
                    ):
                        raise ValueError("A ULog subscription is repeated or lacks a timestamped topic.")
                    subscriptions[identifier] = (name if name in supported else None, *_width(name, formats, widths))
                    subscribed_ids.add(identifier)
                elif kind == ord("R"):
                    if length != 2 or subscriptions.pop(_ID.unpack(payload)[0], None) is None:
                        raise ValueError("A ULog unsubscription has no active subscription.")
                elif kind == ord("I"):
                    if not payload or not 0 < payload[0] < length:
                        raise ValueError("A ULog information key is incomplete.")
                    if supported is None and payload[1:1 + payload[0]].endswith(b" Captain"):
                        captain_marker = True
                elif kind == ord("B"):
                    message_start = size - remaining - block_size + start - _MESSAGE.size
                    if message_start != _HEADER_SIZE or length < 40:
                        raise ValueError("The ULog flag message is incomplete or out of order.")
                    if any(payload[8:40]):
                        return FormatProbe("ulog", None, "unsupported", "The ULog flags require an unsupported layout.")
                elif kind == ord("O") and length != 2:
                    raise ValueError("A ULog dropout message is incomplete.")
                elif kind == ord("S") and payload != _SYNC:
                    raise ValueError("A ULog synchronization message is invalid.")
                elif kind == 0 or not length or length < _MIN_PAYLOAD.get(kind, 0):
                    raise ValueError("A ULog message has an invalid header or length.")
        if offset != len(block):
            raise ValueError("The ULog ends inside a framed message.")
    except ValueError as error:
        return FormatProbe("ulog", None, "invalid", str(error))

    required = _FFC if variant == "ffc" else _CAPTAIN
    if variant == "captain" and recorded & _FFC.keys():
        return FormatProbe("ulog", None, "unknown", "The Captain metadata conflicts with recorded FFC topics.")
    if not recorded.intersection(required):
        return FormatProbe("ulog", None, "unknown", "No supported HOVER topic has recorded data.")
    return FormatProbe("ulog", None, "identified", "Verified HOVER topic layouts and logged data.",
                       details={"format_variant": variant, "matched_topics": sorted(name.decode() for name in recorded)})


def hover_ulog_check(
    variant: str, *, max_bytes: int | None = None, block_bytes: int | None = None,
) -> Callable[[BinaryIO, Path], FormatProbe]:
    if variant not in {"ffc", "captain"}:
        raise ValueError("Unsupported HOVER ULog variant.")

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        return _inspect(
            stream, variant, max_bytes=_HOVER_ULOG_MAX_BYTES if max_bytes is None else max_bytes,
            block_bytes=_HOVER_ULOG_BLOCK_BYTES if block_bytes is None else block_bytes,
        )

    return check


# Hover UBX navigation records

# u-blox UBXDOC-304424225-21635, sections 3.2, 3.4, and 3.14.12.
_UBX_SYNC = b"\xb5\x62"
_NAV_PVT_HEADER = _UBX_SYNC + b"\x01\x07"
_UBX_HEADER_SIZE = 6
_CHECKSUM_SIZE = 2
_NAV_PVT_SIZE = 92
_SAMPLE_LIMIT = 256 * 1024


def _match_ubx_candidate(original_path: str, parent_paths: tuple[str, ...]) -> MatchStage | tuple[MatchStage, ...] | None:
    name = PurePosixPath(original_path.replace("\\", "/")).name.casefold()
    if not name.endswith(".ubx"):
        return None
    if name != "gps_log.ubx":
        return "S2"

    for parent_path in parent_paths:
        parent = PurePosixPath(parent_path.replace("\\", "/"))
        if (
            len(parent.parts) >= 2 and ".." not in parent.parts
            and parent.parts[-2].casefold() == "remote_fly" and parent.suffix.casefold() == ".zip"
        ):
            return ("S1", "S2")
    return "S2"


def _checksum_matches(sample: bytes, offset: int, end: int) -> bool:
    # UBX checksum covers the class, message ID, length, and payload.
    checksum_a = checksum_b = 0
    for value in memoryview(sample)[offset + len(_UBX_SYNC):end - _CHECKSUM_SIZE]:
        checksum_a = (checksum_a + value) & 0xff
        checksum_b = (checksum_b + checksum_a) & 0xff
    return sample[end - _CHECKSUM_SIZE:end] == bytes((checksum_a, checksum_b))


def _probe_ubx_format(stream: BinaryIO) -> FormatProbe:
    sample = stream.read(_SAMPLE_LIMIT + 1)
    limited = len(sample) > _SAMPLE_LIMIT
    sample = sample[:_SAMPLE_LIMIT]
    details = {"sampled_bytes": len(sample), "sample_limit_reached": limited}
    checksum_budget = 2 * len(sample)
    unsupported: tuple[int, int] | None = None
    invalid: tuple[int, str] | None = None
    cursor = 0

    while (offset := sample.find(_UBX_SYNC, cursor)) >= 0:
        cursor = offset + len(_UBX_SYNC)
        nav_pvt = sample.startswith(_NAV_PVT_HEADER, offset)
        header_end = offset + _UBX_HEADER_SIZE
        if header_end > len(sample):
            if nav_pvt and not limited and invalid is None:
                invalid = offset, "The NAV-PVT header is truncated."
            break

        payload_size = int.from_bytes(sample[offset + 4:header_end], "little")
        end = header_end + payload_size + _CHECKSUM_SIZE
        nav_pvt_data = nav_pvt and payload_size > 0
        if end > len(sample):
            if nav_pvt_data and not limited and invalid is None:
                invalid = offset, "The NAV-PVT frame ends before its declared payload and checksum."
            continue

        # Cap checksum work for overlapping sync candidates.
        checksum_budget -= end - cursor - _CHECKSUM_SIZE
        if checksum_budget < 0:
            details["checksum_budget_exhausted"] = True
            break
        if not _checksum_matches(sample, offset, end):
            if nav_pvt_data and invalid is None:
                invalid = offset, "The NAV-PVT frame checksum does not match."
            continue
        cursor = end

        if not nav_pvt_data:
            continue
        if payload_size == _NAV_PVT_SIZE:
            return FormatProbe(
                format="ubx", version="NAV-PVT-92", status="identified",
                basis="Found a checksum-valid UBX NAV-PVT frame with a 92-byte payload.",
                details={**details, "frame_offset": offset, "payload_length": payload_size},
            )
        if unsupported is None:
            unsupported = offset, payload_size

    if unsupported is not None:
        offset, payload_size = unsupported
        return FormatProbe(
            format="ubx", version=f"NAV-PVT-{payload_size}", status="unsupported",
            basis="Found a checksum-valid UBX NAV-PVT frame with an unsupported payload length.",
            details={**details, "frame_offset": offset, "payload_length": payload_size},
        )
    if invalid is not None:
        offset, basis = invalid
        return FormatProbe(
            format=None, version=None, status="invalid", basis=basis,
            details={**details, "frame_offset": offset},
        )
    return FormatProbe(
        format=None, version=None, status="unknown",
        basis="No NAV-PVT frame was confirmed in the sample.", details=details,
    )


_UBX_NAV_PVT_RULE = DetectionRule(
    key="ubx.nav_pvt",
    match=_match_ubx_candidate,
    probe=lambda stream, _path: _probe_ubx_format(stream),
    signature=lambda prefix: _NAV_PVT_HEADER in prefix,
    signature_may_occur_later=True,
    platform_hints=("aircraft",),
)


# Capture logs, media roles, and acquisition context

_PREFIX = re.compile(rb"^[ \t]*\[(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]:[0-9]{3}\][ \t]+(.+)$", re.M)
_CAMERA_EVENT = re.compile(rb"\bQuick[ \t]+Shot\b|\buav_mode\b[ \t]*[:=][ \t]*[A-Za-z0-9_-]+", re.I)
_CAMLINUX_STAMP = re.compile(rb"^(?:\x1b\[m)?\x00?\[(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]:[0-9]{3}\]:", re.M)
_CAMLINUX_RECORD = re.compile(
    _CAMLINUX_STAMP.pattern + rb"[ \t]*[A-Za-z_][\w.:-]*\([0-9]+\):[ \t]*[^\x00\r\n \t]", re.M,
)
_CAMLINUX_XOR = bytes(value ^ 0x55 for value in range(256))
_UTF8_BOM = b"\xef\xbb\xbf"
_MAX_TEXT = 256 * 1024
_CAPTURE_NAME = re.compile(r"hover_x1pro_[0-9]+\.mp4", re.I)
_THUMBNAIL_NAME = re.compile(r"hover_x1pro_[0-9]+_still\.jpe?g", re.I)
_IMAGE_MIME = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
_HOVER_CONTAINER = app_container_context("com.zerozerorobotics.hover")
_HOVER_IDENTITY = settings_check(key_delimiter="=", required_keys=("hover", "board"))


def camera_log_signature(prefix: bytes) -> bool:
    return bool(_CAMLINUX_RECORD.search(prefix.removeprefix(_UTF8_BOM)) or _CAMERA_EVENT.search(prefix))


def _complete_camera_sample(sample: bytes, limited: bool) -> bytes:
    return sample[:sample.rfind(b"\n") + 1] if limited else sample


def camera_log_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_MAX_TEXT + 1)
    limited = len(sample) > _MAX_TEXT
    sample = sample[:_MAX_TEXT]
    for encoding in ("plaintext", "xor_0x55"):
        decoded = sample if encoding == "plaintext" else sample.translate(_CAMLINUX_XOR)
        data = _complete_camera_sample(decoded, limited)
        text = data.removeprefix(_UTF8_BOM)
        if not _CAMLINUX_RECORD.match(text):
            continue
        lines = [line for line in text.split(b"\n") if line.strip(b"\x00\r\t ")]
        stamped = sum(_CAMLINUX_STAMP.match(line) is not None for line in lines)
        if stamped * 10 >= len(lines) * 9:
            return FormatProbe("text", None, "identified", "Verified CAMLinux camera log records.", details={
                "encoding": encoding, "sample_limited": limited, "record_offset": len(data) - len(text),
                "stamped_lines": stamped, "sampled_lines": len(lines),
            })

    sample = _complete_camera_sample(sample, limited)
    if not sample or b"\0" in sample:
        return FormatProbe(None, None, "unknown", "No complete camera plaintext record was found.")
    try:
        sample.decode("utf-8-sig")
    except UnicodeDecodeError:
        return FormatProbe(None, None, "unknown", "The sample is not valid UTF-8 plaintext.")
    text = sample.removeprefix(_UTF8_BOM)
    for record in _PREFIX.finditer(text):
        if _CAMERA_EVENT.search(record[1]):
            return FormatProbe("text", None, "identified", "A bounded timestamped camera event was observed.", details={
                "sample_limited": limited, "record_offset": record.start() + len(sample) - len(text),
            })
    return FormatProbe(None, None, "unknown", "No timestamped Quick Shot or uav_mode record was found.")


def camera_log_context(platform: str, original_path: re.Pattern[str]) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    def matches_path(path: str) -> bool:
        return original_path.search(path.replace("\\", "/").replace("!", "/")) is not None

    def verify(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        if probe.details.get("encoding") == "xor_0x55":
            role = context.input_source_metadata.get("input_role")
            if role in (None, platform) and matches_path(context.original_path):
                return replace(probe, confirmed_platform=platform)
            return replace(probe, status="pending", basis="The registered path or input role does not match the encoded camera log.",
                           details={**probe.details, "hold_kind": "input_evidence"})
        if probe.status == "unknown":
            if matches_path(context.original_path):
                return replace(probe, status="pending", basis="The registered path has no verified CAMLinux records.",
                               details={**probe.details, "hold_kind": "input_evidence"})
            return probe
        matches = [link for link in context.original_links if link.get("original_input_role") == platform
                   and matches_path(str(link.get("original_path", "")))]
        if not matches or not context.inventory.processing.get("external_processing"):
            return replace(probe, status="pending", basis="Camera plaintext needs a verified original link and processing method.",
                           details={**probe.details, "hold_kind": "missing_processing_provenance",
                                    "condition_structure_match": not context.original_links})
        return replace(probe, confirmed_platform=platform, details={
            **probe.details, "matching_originals": matches, "verified_original_links": list(context.original_links),
        })

    return verify


def capture_media_check(stream: BinaryIO, path: Path) -> FormatProbe:
    prefix = stream.read(32)
    stream.seek(0)
    kind = media_format(prefix)
    if kind == "jpeg":
        return probe_jpeg(stream, path)
    if kind == "mp4":
        return probe_iso_media(stream, path, mp4_only=True)
    if kind == "png" and len(prefix) >= 29 and prefix[8:16] == b"\0\0\0\rIHDR" and all(
        int.from_bytes(prefix[offset:offset + 4], "big") for offset in (16, 20)
    ):
        return FormatProbe("png", None, "identified", "The PNG signature and IHDR dimensions match.")
    if kind == "webp" and prefix[12:16] in {b"VP8 ", b"VP8L", b"VP8X"} and len(prefix) >= 20:
        riff_size = int.from_bytes(prefix[4:8], "little") + 8
        chunk_size = int.from_bytes(prefix[16:20], "little")
        if chunk_size > 0 and 20 + chunk_size + (chunk_size % 2) <= riff_size <= stream.seek(0, 2):
            return FormatProbe("webp", None, "identified", "The WebP RIFF and first image chunk fit.")
    return FormatProbe(None, None, "unknown", "No supported capture-media header was verified.")


def capture_role(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    parts = context.original_path.replace("\\", "/").casefold().strip("/").split("/")
    platform = context.input_source_metadata.get("input_role")
    if platform == "aircraft" and context.input_source_metadata.get("input_format") == "img":
        file = context.inventory.files.get(context.file_id)
        parts = list(_image_member_path(context, file) or ()) if file is not None else []
    name = parts[-1] if parts else ""
    mime = _IMAGE_MIME.get(probe.format)
    role = None
    if platform == "aircraft" and len(parts) == 1 and _CAPTURE_NAME.fullmatch(name) and probe.format == "mp4":
        role, mime = "acquired_media_file", "video/mp4"
    elif platform == "aircraft" and len(parts) == 2 and parts[0] == ".mediathumb" and _THUMBNAIL_NAME.fullmatch(name) and mime:
        role = "acquired_thumbnail"
    elif platform == "android" and "com.zerozerorobotics.hover" in parts and mime:
        if parts[-4:-1] == ["cache", "thumb", "hover"]:
            role = "acquired_thumbnail"
        elif parts[-3:-1] == ["files", "preview_image_log"]:
            role = "acquired_preview_frame"
    elif platform == "ios" and parts[-3:-1] == ["library", "lastframe"] and mime:
        scoped = _HOVER_CONTAINER(context, probe)
        if scoped.status == "identified":
            role, probe = "acquired_preview_frame", scoped
    if role is None:
        return replace(probe, status="pending", basis="The media header matches, but the acquisition role is unverified.",
                       details={**probe.details, "condition_structure_match": False, "hold_kind": "input_evidence"})
    return replace(probe, basis="The media header matches its registered acquisition location and role.",
                   details={**probe.details, "mime": mime, "media_role": role, "format_variant": platform})


def _registered_ancestors(context: DetectionContext, file: "InventoryFile") -> Iterator["InventoryFile"]:
    seen = {file.file_id}
    while file.parent_id is not None and file.parent_id not in seen:
        parent = context.inventory.files.get(file.parent_id)
        if parent is None:
            return
        yield parent
        seen.add(parent.file_id)
        file = parent


def _image_member_path(context: DetectionContext, file: "InventoryFile") -> tuple[str, ...] | None:
    locator = file.metadata
    volume = locator.get("volume_number")
    internal = locator.get("internal_path")
    if (context.input_source_metadata.get("input_format") != "img" or locator.get("backend") != "dfvfs"
            or type(volume) is not int or volume < 1 or not isinstance(internal, str)):
        return None
    volume_name = f"volume-{volume:04d}"
    path = _path_parts(internal)
    if not path or _path_parts(file.original_path) != (volume_name, *path):
        return None
    if any(
        parent.entry_type == "directory" and parent.original_path.casefold() == volume_name
        and parent.metadata.get("backend") == "dfvfs" and parent.metadata.get("filesystem_root") is True
        and parent.metadata.get("volume_number") == volume
        for parent in _registered_ancestors(context, file)
    ):
        return path
    return None


def _hover_identity_file(context: DetectionContext, file: "InventoryFile") -> "InventoryFile | None":
    original_parts = _path_parts(file.original_path)
    image = _image_member_path(context, file) is not None
    container = next((parent.file_id for parent in _registered_ancestors(context, file) if parent.entry_type == "file"), None)
    markers = []
    for item in context.inventory.files.values():
        if item.entry_type != "file" or _path_parts(item.original_path)[-2:] != ("persist", "hover.sn"):
            continue
        if image:
            if _image_member_path(context, item) == ("persist", "hover.sn"):
                markers.append(item)
            continue
        scope = _path_parts(item.original_path)[:-2]
        if original_parts[:len(scope)] != scope:
            continue
        marker_container = next(
            (parent.file_id for parent in _registered_ancestors(context, item) if parent.entry_type == "file"), None,
        )
        if marker_container == container:
            markers.append(item)
    if len(markers) != 1:
        return None
    marker = markers[0]
    try:
        marker_path = context.resolve_related(marker.file_id)
        with marker_path.open("rb") as stream:
            result = _HOVER_IDENTITY(stream, marker_path)
    except (OSError, ValueError):
        return None
    return marker if result.status == "identified" else None


def hover_csv_acquisition(*, media_trajectory: bool = False) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    """Verify the CSV's registered Hover aircraft provenance."""
    def confirm(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        file = context.inventory.files.get(context.file_id)
        if file is not None and context.input_source_metadata.get("input_role") == "aircraft":
            image_path = _image_member_path(context, file)
            if media_trajectory and image_path and len(image_path) > 2 and image_path[:2] == (".hover", "trajectory"):
                return replace(probe, confirmed_platform="aircraft",
                               details={**probe.details, "acquisition_scope": "registered_hover_trajectory_volume",
                                        "volume_number": file.metadata["volume_number"]})
            marker = _hover_identity_file(context, file)
            if marker is not None:
                return replace(probe, confirmed_platform="aircraft",
                               details={**probe.details, "acquisition_scope": "verified_hover_identity",
                                        "hover_identity_file_id": str(marker.file_id)})
        return replace(probe, status="pending",
                       basis="The CSV structure matches, but its Hover aircraft acquisition was not verified.",
                       details={**probe.details, "hold_kind": "input_evidence", "condition_structure_match": True})

    return confirm


# Potensic app and wire records

_LIMIT = 1024 * 1024
_NATIVE_UTF8_BOM = b"\xef\xbb\xbf"
_WIRE_TIMESTAMP = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}"
_WIRE_TIMESTAMP_LENGTH = 23
_WIRE_HEX = r"(f{3}[de][\da-f* \t]*)"
_WIRE_FIELD_END = {"flight": 6, "camera": 7}
_WIRE_LINE = re.compile(
    rf"^{_WIRE_TIMESTAMP}:\s*.*?\b(Send|Receive)\b[ \t:]+{_WIRE_HEX}$", re.I | re.ASCII,
)
_TAGGED_WIRE_LINE = re.compile(
    rf"^{_WIRE_TIMESTAMP}:[ \t]*\[(Send|Receive)_(flight|camera|fpv)\][ \t]+"
    r"[^\r\n]*?\bmsgID:[ \t]*(?:\([ \t]*[^()\s][^()\r\n]*\)|[A-Za-z0-9_]+)[ \t]+"
    rf"[^\r\n]*?\bdata:[ \t]*{_WIRE_HEX}$", re.I | re.ASCII,
)
_WIRE_ENTRY_PREFIX = re.compile(
    rf"^{_WIRE_TIMESTAMP}:[ \t]*(?:\[(?:Send|Receive)_(?:flight|camera|fpv)\]"
    r"|.*?\b(?:Send|Receive)\b[ \t:]+f{3}[de])", re.I | re.ASCII,
)
_IOS_APP_HEADER = re.compile(
    rf"^{_WIRE_TIMESTAMP}:[ \t]*add header[ \t]+(appVersion|phoneType|timesZone)[ \t]+\S.*$",
    re.I | re.ASCII,
)
_IOS_APP_FIELDS = frozenset({"appversion", "phonetype", "timeszone"})
_ANDROID_ENTRY = re.compile(
    rf"^({_WIRE_TIMESTAMP})[ \t]+[VDIWEFA]/([^:\r\n]+):[ \t]*(\S.*)$", re.ASCII,
)
_ANDROID_FLIGHT_RECORD = re.compile(
    r"\b(FlightRevGps|FlightRevRecord)[ \t]*[:=]?[ \t]*(\([^()]*\)|\{[^{}]*\})$", re.ASCII,
)
_ANDROID_FLIGHT_PREFIX = re.compile(r"\b(?:FlightRevGps|FlightRevRecord)[ \t]*[:=]?[ \t]*[({]", re.ASCII)
_ANDROID_RECORD_FIELDS = {
    "FlightRevGps": ("lat", "lng", "horizontalSpeed", "verticalSpeed"),
    "FlightRevRecord": ("sorties", "singleFlightStartTime", "singleFlightDuration"),
}
_ANDROID_STARTUP_FIELDS = {
    "GlobalDataManager": "countryCode",
    "MyApplication": "onCreate",
    "FirmLogRecorder": "connect",
    "FpvLogWriter": "realWriteData",
}
_ANDROID_STARTUP_REQUIRED = frozenset({"GlobalDataManager", "MyApplication", "FirmLogRecorder"})
_DECIMAL = re.compile(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", re.ASCII)
_APP_LOG_PATHS = {
    "android": "files/logs/app_log_*.log",
    "ios": "documents/applogs/ios_app_log_*.log",
}


def native_log_check(
    *, header_values: Mapping[str, int | str], lengths: Mapping[int, int], version: str,
) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        prefix = stream.read(3)
        if len(prefix) != 3 or prefix[0] != 0:
            return FormatProbe(None, None, "unknown", "No Native type 0 header frame was found.")
        length = int.from_bytes(prefix[1:], "little")
        body = stream.read(length)
        if len(body) != length:
            return FormatProbe(None, None, "unknown", "The declared Native header body is incomplete.")
        try:
            header = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            return FormatProbe(None, None, "unknown", "The Native header body is not a UTF-8 JSON object.")
        layout_key = next(iter(header_values))
        if type(header) is not dict or type(header.get(layout_key)) is not type(header_values[layout_key]):
            return FormatProbe(None, None, "unknown", "The Native JSON header lacks its layout identifier.")
        if header[layout_key] != header_values[layout_key]:
            return FormatProbe(None, None, "unknown", "The Native JSON layout identifier belongs to another rule.")
        if any(type(header.get(key)) is not type(value) for key, value in header_values.items()):
            return FormatProbe(None, None, "unknown", "The Native JSON header lacks a typed app or firmware version.")
        details = {"condition_structure_match": True, "header_fields": list(header_values)}
        if any(header[key] != value for key, value in header_values.items()):
            return FormatProbe(
                "binary", None, "unsupported", "The Native layout uses an unverified app or firmware version.",
                details=details,
            )
        size_examined = length + 3
        matched_types: set[int] = set()
        while size_examined + 3 <= _LIMIT:
            frame = stream.read(3)
            if not frame:
                break
            if len(frame) != 3:
                return FormatProbe("binary", version, "invalid", "A Native record header is truncated.", details=details)
            kind, body_length = frame[0], int.from_bytes(frame[1:], "little")
            expected_length = lengths.get(kind)
            if expected_length is not None and body_length != expected_length:
                return FormatProbe(
                    "binary", version, "invalid", "A known Native record type declares the wrong payload length.",
                    details={**details, "record_type": kind, "declared_length": body_length},
                )
            if size_examined + 3 + body_length > _LIMIT:
                break
            if len(stream.read(body_length)) != body_length:
                return FormatProbe("binary", version, "invalid", "A Native record body is truncated.", details=details)
            if expected_length is not None:
                matched_types.add(kind)
            size_examined += body_length + 3
        details.update(record_types=sorted(matched_types), bytes_examined=size_examined)
        if not matched_types:
            return FormatProbe(
                "binary", version, "pending", "The Native header matched, but no supported record was verified.",
                details=details,
            )
        return FormatProbe(
            "binary", version, "identified", "The Native JSON header and known record lengths match.", details=details,
        )

    return check


def _read_varint(buffer: memoryview, start: int) -> tuple[int, int] | None:
    value = 0
    for shift in range(0, 35, 7):
        if start == len(buffer):
            return None
        byte = buffer[start]
        value |= (byte & 0x7f) << shift
        start += 1
        if byte < 128:
            return (value, start) if value <= 0xffffffff else None
    return None


def _length_delimited(buffer: memoryview, start: int) -> tuple[memoryview, int] | None:
    result = _read_varint(buffer, start)
    if result is None:
        return None
    size, start = result
    end = start + size
    return (buffer[start:end], end) if end <= len(buffer) else None


def _mmkv_readable_string(value: memoryview) -> bool:
    found = _length_delimited(value, 0)
    if found is None or found[1] != len(value):
        return False
    try:
        return bool(bytes(found[0]).decode("utf-8"))
    except UnicodeDecodeError:
        return False


def mmkv_account_check(*keys: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    expected = {key.encode("utf-8"): key for key in keys}

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        prefix = stream.read(4)
        length = int.from_bytes(prefix, "little")
        if len(prefix) != 4 or not 0 < length <= _LIMIT:
            return FormatProbe(None, None, "unknown", "No bounded, nonempty MMKV data range was identified.")
        buffer = memoryview(stream.read(length))
        if len(buffer) != length:
            return FormatProbe(None, None, "unknown", "The MMKV data range exceeds the available bytes.")
        holder = _read_varint(buffer, 0)
        if holder is None:
            return FormatProbe(None, None, "unknown", "The MMKV leading varint is malformed.")
        offset = holder[1]
        records: set[str] = set()
        while offset < len(buffer):
            key = _length_delimited(buffer, offset)
            value = _length_delimited(buffer, key[1]) if key is not None else None
            if key is None or value is None or not key[0]:
                return FormatProbe(None, None, "unknown", "An MMKV key or value exceeds the declared data range.")
            offset = value[1]
            if (name := expected.get(bytes(key[0]))) is not None and _mmkv_readable_string(value[0]):
                records.add(name)
        if not records:
            return FormatProbe(None, None, "unknown", "No supported plaintext MMKV account key and value matched.")
        return FormatProbe(
            "mmkv", None, "identified", "The MMKV data range and plaintext account record boundaries match.",
            details={"matched_keys": sorted(records), "bytes_examined": length + 4, "crc_checked": False},
        )

    return check


def _sample_lines(stream: BinaryIO) -> tuple[list[bytes], bool]:
    sample = stream.read(_LIMIT + 1)
    sample_limited = len(sample) > _LIMIT
    sample = sample[:_LIMIT]
    lines = sample.splitlines()
    if sample_limited and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    return lines, sample_limited


def _valid_timestamp(timestamp: str) -> bool:
    try:
        datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    return True


def _android_record_fields(message: str) -> str | None:
    if (record := _ANDROID_FLIGHT_RECORD.search(message)) is None:
        return None
    name, body = record.groups()
    fields: dict[str, str] = {}
    for field in body[1:-1].split(","):
        key, separator, value = field.partition("=")
        key = key.strip()
        if not separator or not key or key in fields:
            return None
        fields[key] = value.strip()
    if all(_DECIMAL.fullmatch(fields.get(key, "")) for key in _ANDROID_RECORD_FIELDS[name]):
        return name
    return None


def android_app_log_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    lines, sample_limited = _sample_lines(stream)
    header_fields: set[str] = set()
    has_flight_entry = False
    for raw in lines:
        if len(raw) > 65536:
            continue
        try:
            line = raw.removeprefix(_NATIVE_UTF8_BOM).decode("utf-8")
        except UnicodeDecodeError:
            continue
        entry = _ANDROID_ENTRY.fullmatch(line)
        if not entry or not _valid_timestamp(entry[1]):
            continue
        tag, message = entry[2].strip(), entry[3]
        if tag == "Atom" and _ANDROID_FLIGHT_PREFIX.search(message):
            has_flight_entry = True
            if (kind := _android_record_fields(message)) is not None:
                return FormatProbe(
                    "text", None, "identified", "A timestamped Android flight record has the required fields.",
                    details={"record_type": kind, "sample_limited": sample_limited},
                )
        label = re.match(r"[A-Za-z][A-Za-z0-9_]*", message)
        if label and _ANDROID_STARTUP_FIELDS.get(tag) == label[0]:
            header_fields.add(tag)
    return FormatProbe(
        None, None, "unknown", "No complete Android flight record was observed.",
        details={
            "app_header_verified": _ANDROID_STARTUP_REQUIRED <= header_fields and not has_flight_entry,
            "app_header_fields": sorted(header_fields),
            "sample_limited": sample_limited,
        },
    )


def wire_log_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    lines, sample_limited = _sample_lines(stream)
    counts = {"valid": 0, "masked": 0, "length_errors": 0, "checksum_errors": 0, "bounds_errors": 0}
    first_problem_lines: dict[str, int] = {}
    header_fields: set[str] = set()
    has_wire_entry = False
    for line_number, raw in enumerate(lines, start=1):
        if len(raw) > 65536:
            continue
        raw = raw.removeprefix(_NATIVE_UTF8_BOM)
        if raw[_WIRE_TIMESTAMP_LENGTH:_WIRE_TIMESTAMP_LENGTH + 1] != b":":
            continue
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if header := _IOS_APP_HEADER.fullmatch(line):
            if _valid_timestamp(line[:_WIRE_TIMESTAMP_LENGTH]):
                header_fields.add(header[1].casefold())
            continue
        tagged = _TAGGED_WIRE_LINE.fullmatch(line)
        if tagged:
            direction, channel, value = (part.casefold() for part in tagged.groups())
        else:
            plain = _WIRE_LINE.fullmatch(line)
            if not plain:
                has_wire_entry |= bool(_WIRE_ENTRY_PREFIX.match(line))
                continue
            direction, value = (part.casefold() for part in plain.groups())
            channel = ""
        if not _valid_timestamp(line[:_WIRE_TIMESTAMP_LENGTH]):
            continue
        has_wire_entry = True
        value = "".join(value.split())
        if value[:4] != ("fffd" if direction == "send" else "fffe"):
            continue
        if "*" in value:
            outcome = "masked"
        elif len(value) % 2:
            outcome = "length_errors"
        else:
            frame = bytes.fromhex(value)
            field_end = _WIRE_FIELD_END.get(channel)
            minimum_length = 7 if field_end is None else 5
            if len(frame) < minimum_length or int.from_bytes(frame[2:4], "little") + 4 != len(frame):
                outcome = "length_errors"
            elif reduce(xor, frame[2:-1], 0) != frame[-1]:
                outcome = "checksum_errors"
            elif field_end is not None and field_end > len(frame) - 1:
                outcome = "bounds_errors"
            else:
                outcome = "valid"
        counts[outcome] += 1
        if outcome != "valid":
            first_problem_lines.setdefault(outcome, line_number)
    details = {**counts, "sample_limited": sample_limited, "first_problem_lines": first_problem_lines}
    if counts["valid"]:
        return FormatProbe("text", None, "identified", "A timestamped wire record passed length, bounds, and XOR checks.",
                           details=details)
    if counts["bounds_errors"]:
        return FormatProbe("text", None, "invalid", "A channel field reaches past the wire body.",
                           details={**details, "condition_structure_match": True})
    if counts["length_errors"] or counts["checksum_errors"]:
        return FormatProbe("text", None, "invalid", "Timestamped wire records failed length or XOR checks.",
                           details={**details, "condition_structure_match": True})
    if counts["masked"]:
        return FormatProbe("text", None, "pending", "Masked wire records could not be verified.",
                           details={**details, "condition_structure_match": True})
    return FormatProbe(
        None, None, "unknown", "No complete, valid timestamped wire record was observed.",
        details={
            **details, "app_header_verified": _IOS_APP_FIELDS <= header_fields and not has_wire_entry,
            "app_header_fields": sorted(header_fields),
        },
    )


def app_log_context(platform: str) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    pattern = _APP_LOG_PATHS[platform]

    def check(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        if probe.status != "unknown" or not probe.details.get("app_header_verified"):
            return probe
        path = context.original_path.replace("\\", "/").replace("!", "/").casefold()
        parts = [part for part in path.split("/") if part and part != "."]
        if not fnmatchcase("/".join(parts[-3:]), pattern):
            return probe
        return replace(
            probe, format="text", status="identified", basis="The registered app log path and timestamped headers match.",
        )

    return check


def log_header_check(expression: str, evidence_name: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    pattern = re.compile(expression)

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_LIMIT + 1)
        data = sample[:_LIMIT]
        if len(sample) > _LIMIT:
            data = data[:data.rfind(b"\n") + 1]
        for line in data.splitlines():
            if len(line) > 65536:
                continue
            try:
                decoded = line.removeprefix(_NATIVE_UTF8_BOM).decode("utf-8")
            except UnicodeError:
                continue
            if pattern.search(decoded):
                return FormatProbe(
                    "text", None, "identified", "A documented log header or wrapper was found.",
                    details={"matched_structure": evidence_name, "sample_limited": len(sample) > _LIMIT},
                )
        return FormatProbe(None, None, "unknown", "No documented log header or wrapper was observed.")

    return check


# Potensic tracking configuration

_MAX_YAML_BYTES = 256 * 1024
_MAX_YAML_EVENTS = 8192
_MAX_YAML_DEPTH = 64
_TRACKING_XML_TYPES = {
    "config_name": "text",
    "min_resp_select": "float",
    "min_resp_detect": "float",
    "learning_rate": "float",
    "padding_size": "float",
    "max_lost_count": "int",
}


@dataclass(slots=True)
class _MappingScope:
    keys: set[str] = field(default_factory=set)
    expecting_key: bool = True
    duplicate: bool = False


def _xml_prefix(prefix: bytes) -> bool:
    text_prefix = prefix.replace(b"\0", b"")
    for marker in (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"):
        text_prefix = text_prefix.removeprefix(marker)
    return text_prefix.lstrip().startswith(b"<")


def tracking_settings_signature(yaml_keys: tuple[str, ...]) -> Callable[[bytes], bool]:
    keys = tuple(key.encode("utf-8") for key in yaml_keys)
    return lambda prefix: _xml_prefix(prefix) or any(key in prefix for key in keys)


def _yaml_result(sample: bytes, keys: frozenset[str]) -> FormatProbe:
    stack: list[tuple[_MappingScope | None, bool]] = []
    best = _MappingScope()
    best_depth = 0
    key_observed = False
    details = {"bytes_examined": len(sample)}
    try:
        # Inspect keys without constructing values or resolving aliases.
        with closing(yaml.parse(sample, Loader=yaml.BaseLoader)) as parsed:
            for index, event in enumerate(parsed):
                if index >= _MAX_YAML_EVENTS or len(stack) > _MAX_YAML_DEPTH:
                    return FormatProbe(
                        "yaml" if key_observed else None, None, "pending", "The YAML structure check reached its limit.",
                        details={**details, "hold_kind": "inspection_limit", "condition_structure_match": key_observed},
                    )
                if isinstance(event, (events.MappingEndEvent, events.SequenceEndEvent)):
                    scope, in_key = stack.pop()
                    if scope and not in_key and (len(scope.keys), not scope.duplicate) > (len(best.keys), not best.duplicate):
                        best, best_depth = scope, len(stack)
                    continue
                if isinstance(event, (events.ScalarEvent, events.AliasEvent, events.MappingStartEvent, events.SequenceStartEvent)):
                    parent, in_key = stack[-1] if stack else (None, False)
                    child_in_key = in_key or (parent is not None and parent.expecting_key)
                    if parent is not None:
                        if (not in_key and parent.expecting_key and isinstance(event, events.ScalarEvent)
                                and event.tag in (None, "tag:yaml.org,2002:str") and event.value in keys):
                            parent.duplicate |= event.value in parent.keys
                            parent.keys.add(event.value)
                            key_observed = True
                        parent.expecting_key = not parent.expecting_key
                    if isinstance(event, events.MappingStartEvent):
                        stack.append((_MappingScope(), child_in_key))
                    elif isinstance(event, events.SequenceStartEvent):
                        stack.append((None, child_in_key))
    except yaml.YAMLError:
        return FormatProbe(
            "yaml" if key_observed else None, None, "invalid" if key_observed else "unknown",
            "The YAML parser could not read the settings syntax.",
            details={**details, "condition_structure_match": key_observed},
        )
    if not best.keys:
        return FormatProbe(None, None, "unknown", "No documented YAML settings keys were observed.", details=details)
    details.update(matched_keys=sorted(best.keys), missing_keys=sorted(keys - best.keys), mapping_depth=best_depth,
                   condition_structure_match=True)
    if best.duplicate:
        return FormatProbe(
            "yaml", None, "invalid", "A documented YAML key occurs more than once in the same mapping.", details=details,
        )
    if best.keys != keys:
        return FormatProbe(
            "yaml", None, "pending", "Only a subset of the documented keys occurs in one YAML mapping.",
            details={**details, "hold_kind": "condition_unspecified"},
        )
    return FormatProbe(
        "yaml", None, "identified", "One YAML mapping contains all documented tracking settings keys.", details=details,
    )


def tracking_settings_check(*, yaml_keys: tuple[str, ...], xml_root: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    expected = frozenset(yaml_keys)
    xml_check = typed_xml_leaf_check(xml_root, required_types=_TRACKING_XML_TYPES)

    def check(stream: BinaryIO, path: Path) -> FormatProbe:
        prefix = stream.read(512)
        stream.seek(0)
        if _xml_prefix(prefix):
            return xml_check(stream, path)
        data = stream.read(_MAX_YAML_BYTES + 1)
        if len(data) > _MAX_YAML_BYTES:
            return FormatProbe(
                None, None, "pending", "The file exceeds the YAML structure check size limit.",
                details={"byte_limit": _MAX_YAML_BYTES, "hold_kind": "inspection_limit"},
            )
        return _yaml_result(data, expected)

    return check


# Hover and Potensic artifact rules

_HOVER_PACKAGE = "com.zerozerorobotics.hover"
_HOVER_SETTINGS = settings_check(key_delimiter="=", required_keys=("hover", "board"),
                                 prototxt_paths=(("unit_info", "version"), ("captain_trajectory_settings",)))
_HOVER_PREFERENCES = plist_preferences_check(
    embedded_key="UserInfoModel", embedded_fields={"email": str},
    preference_groups=({"loginAccount": str},), container_identifier=_HOVER_PACKAGE, identify_variant=True,
)
_HOVER_SESSION_CONTEXT = session_device_context(_HOVER_PACKAGE)
_HOVER_SESSION_VARIANTS = {
    "stored_app_session_metadata": "stored_app",
    "stored_crash_session_device": "stored_device",
}
_ATOM_ANDROID = "com.ipotensic.atom"
_ATOM_IOS = "com.ipotensic.potensiceve"
_ATOM_DUMPSYS_HEADER = re.compile(
    rb"^[ \t]*Package \[com\.ipotensic\.atom\](?: \([0-9a-fA-F]+\))?:[ \t]*\r?$", re.M,
)
_URL_CACHE_TABLES = {
    "cfurl_cache_response": ["entry_ID", "version", "hash_value", "storage_policy", "request_key", "time_stamp",
                             "partition"],
    "cfurl_cache_blob_data": ["entry_ID", "response_object", "request_object", "proto_props", "user_info"],
    "cfurl_cache_receiver_data": ["entry_ID", "isDataOnFS", "receiver_data"],
}
_ATOM_IOS_CONTEXT = app_container_context(_ATOM_IOS)
_TRACKING_YAML_KEYS = ("model_parameters", "tracker_configs", "state_configs")


def _hover_settings_check(stream: BinaryIO, path: Path) -> FormatProbe:
    probe = _HOVER_SETTINGS(stream, path)
    if probe.status == "identified":
        variant = "serial" if probe.format == "text" else "trajectory_settings"
        return replace(probe, details={**probe.details, "format_variant": variant})
    return probe


def _hover_preferences_check(stream: BinaryIO, path: Path) -> FormatProbe:
    probe = _HOVER_PREFERENCES(stream, path)
    if probe.status == "identified" and "format_variant" not in probe.details:
        return replace(probe, status="pending", basis="The plist matches both preferences and container metadata.",
                       details={**probe.details, "condition_structure_match": True})
    return probe


def _hover_session_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    checked = _HOVER_SESSION_CONTEXT(context, probe)
    variant = _HOVER_SESSION_VARIANTS.get(checked.details.get("metadata_role"))
    if checked.status == "identified" and variant is not None:
        return replace(checked, details={**checked.details, "format_variant": variant})
    return checked


def _native_signature(prefix: bytes) -> bool:
    return len(prefix) >= 4 and prefix[0] == 0 and prefix[3:].lstrip().startswith(b"{")


def _dumpsys_signature(prefix: bytes) -> bool:
    text = prefix.removeprefix(b"\xef\xbb\xbf")
    return not text.startswith(b"PK") and b"\0" not in text and _ATOM_DUMPSYS_HEADER.search(text) is not None


def _url_cache_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    original = context.original_path.casefold()
    basename = original.replace("\\", "/").rsplit("/", 1)[-1]
    if probe.status == "unknown" and basename != "cache.db" and _ATOM_IOS not in original:
        return probe
    scoped = _ATOM_IOS_CONTEXT(context, probe)
    if scoped.status == "pending":
        return scoped
    checked = inspect_sqlite_with_wal(context, tables=_URL_CACHE_TABLES)
    structure_known = checked.status == "identified" or (checked.status == "pending" and probe.status == "identified")
    return replace(checked, details={**scoped.details, **checked.details,
                                     "condition_structure_match": structure_known})


def _sd_media_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    entry = context.inventory.files[context.file_id]
    fs_type = entry.metadata.get("file_system_type")
    fat = entry.metadata.get("backend") == "dfvfs" and fs_type in ("fat12", "fat16", "fat32")
    source = context.inventory.acquisition_source or ""
    sd = re.fullmatch(r"(?:aircraft[\s_-]+)?sd(?:[\s_-]*card)?", source, re.I) is not None
    original_parts = entry.original_path.casefold().replace("\\", "/").split("/")
    sd_location = original_parts[-3:-1] == ["atom_001", "dcim"]
    sd_export = sd and re.fullmatch(r"ptsc_.+\.mp4", original_parts[-1]) is not None
    offset = entry.metadata.get("fat_directory_entry_offset")
    modified_at = entry.metadata.get("fat_modified_at") if fat and type(offset) is int and offset > 0 else None
    modified_at = modified_at if isinstance(modified_at, str) and modified_at else None
    details = {**probe.details, "fat_modified_at": modified_at, "fat_metadata_available": modified_at is not None}
    if fat:
        details["fat_filesystem_type"] = fs_type
    if modified_at is not None:
        details.update(fat_directory_entry_offset=offset, fat_modified_time_is_local=True, fat_time_precision_seconds=2)
    else:
        details["fat_metadata_reason"] = (
            "The original FAT directory timestamp could not be verified." if fat else
            "No original FAT volume is recorded for this file."
        )
    if probe.details.get("brand") in {"qt  ", "avif", "avis", "heic", "heix", "mif1", "msf1"}:
        return replace(probe, status="unknown", basis="The file type box names another media representation.")
    if not ((sd_location and (fat or sd)) or sd_export):
        return replace(probe, status="pending", basis="The MP4 structure matches, but its SD provenance is unverified.",
                       details=details)
    return replace(probe, details=details)


def _potensic_profile(
    name: str, *, format_version: str | None = None, data_format: str | None = None,
    format_variant: str | None = None,
) -> CatalogProfile:
    return CatalogProfile(
        f"potensic.atom2.{name}", "1", format_version,
        aircraft_model="Potensic Atom2", manufacturer="Potensic",
        data_format=data_format, format_variant=format_variant,
    )


_MOBILE_ARTIFACTS = (
    Artifact(
        "HOV01",
        paths=("ffc_log/ffc_data_log.ulg", "ffc_log/ffc_data_log.ulg.zip/ffc_data_log.ulg"),
        names=("ffc_data_log.ulg",),
        kind="ulog",
        evidence={"topics": [
            "sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain", "RCRecvInfo", "TrackerFrame",
        ]},
        check=hover_ulog_check("ffc"),
        version="2",
    ),
    Artifact(
        "HOV02",
        paths=("captain_log/captain.[0-9]*.ulg", "captain_log/captain.[0-9]*.ulg.zip/captain.[0-9]*.ulg"),
        names=("captain.[0-9]*.ulg",),
        kind="ulog",
        evidence={"topics": ["RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"]},
        check=hover_ulog_check("captain"),
        version="2",
    ),
    Artifact(
        "HOV03",
        paths=(
            "control_engine_log/control_engine.log", "control_engine_log/control_engine.log.zip/control_engine.log",
            "captain_log/captain.log", "captain_log/captain.log.zip/captain.log",
            "track_manager_log/track_manager.log", "track_manager_log/track_manager.log.zip/track_manager.log",
            "obstacle_avoidance_log/obstacle_avoidance.log",
            "obstacle_avoidance_log/obstacle_avoidance.log.zip/obstacle_avoidance.log",
            "exception_manager_log/exception_manager.log",
            "exception_manager_log/exception_manager.log.zip/exception_manager.log",
            "camera_service_log/camera_service.log", "camera_service_log/camera_service.log.zip/camera_service.log",
        ),
        names=("control_engine.log", "captain.log", "track_manager.log", "exception_manager.log", "camera_service.log",
               "obstacle_avoidance.log"),
        kind="text",
        signature=lambda prefix: b"[" in prefix and b"] [" in prefix and b"]:" in prefix,
        check=hover_aircraft_log_check,
        version="3",
    ),
    Artifact(
        "HOV04",
        paths=("data/misc/.media-v10.db",),
        names=(".media-v10.db",),
        kind="sqlite",
        evidence={"tables": {"MEDIADATA": [], "MEDIATOTAL": []}},
        pending="The table pair is documented, but its minimum identifying columns are unverified.",
    ),
    Artifact(
        "HOV05",
        paths=("persist/hover.sn", "persist/configs/captain_trajectory_settings.prototxt"),
        names=("hover.sn", "captain_trajectory_settings.prototxt"),
        kind="text",
        evidence={"marker_groups": [["hover", "board"], ["unit_info", "captain_trajectory_settings"]]},
        check=_hover_settings_check,
        version="2",
    ),
    Artifact(
        "HOV06",
        paths=("system_log/hover_x1pro_*.txt", "system_log/hover_x1pro_*.txt.zip/hover_x1pro_*.txt"),
        names=("hover_x1pro_*.txt",),
        kind="text",
        evidence={"marker_groups": [["VideoPath", "StartSystime"]]},
        check=settings_check(key_delimiter=":", required_keys=("VideoPath", "StartSystime")),
    ),
    Artifact(
        "HOV07",
        paths=("files/applog/hoverx1/*_android_mx.log",),
        names=("*_android_mx.log",),
        kind="text",
        evidence={"marker_groups": [["cn.zerozero.proto.h130."], ["BaseApplication"]]},
        check=hover_android_log_check,
        version="2",
    ),
    Artifact(
        "HOV08",
        paths=("files/mmkv/mmkv.default", "files/mmkv/mmkv.default.crc"),
        names=("mmkv.default", "mmkv.default.crc"),
        kind="mmkv",
        signature=lambda prefix: b"KEY_LATEST_LOGIN_ACCOUNT" in prefix or b"KEY_LOGIN_INFO" in prefix,
        check=mmkv_account_check("KEY_LATEST_LOGIN_ACCOUNT", "KEY_LOGIN_INFO"),
        note="CRC validation and encrypted MMKV are outside this check.",
    ),
    Artifact(
        "HOV09",
        paths=("library/caches/logs/*.log",),
        names=("[0-9]*.log",),
        kind="text",
        evidence={"marker_groups": [["<H130PB"]]},
        check=hover_ios_log_check,
        version="2",
    ),
    Artifact(
        "HOV10",
        paths=("library/preferences/com.zerozerorobotics.hover.plist",),
        names=("com.zerozerorobotics.hover.plist", ".com.apple.mobile_container_manager.metadata.plist"),
        kind="plist",
        evidence={"key_groups": [["UserInfoModel"], ["loginAccount"], ["MCMMetadataIdentifier"]]},
        check=_hover_preferences_check,
        context_check=app_container_context(_HOVER_PACKAGE),
        note="Container MCMMetadataIdentifier is separate from the account preferences.",
        version="2",
    ),
    Artifact(
        "HOV11",
        paths=("library/caches/zzanalytics/analytics.sqlite",),
        names=("analytics.sqlite",),
        kind="sqlite",
        evidence={
            "tables": {"ZZDataCache": ["id", "timeStamp", "content", "type"]},
            "declared_types": {"ZZDataCache": {"id": "INTEGER", "timeStamp": "TEXT", "content": "TEXT", "type": "INTEGER"}},
        },
        context_check=app_container_context(_HOVER_PACKAGE, require_metadata=True), version="2",
        note="The schema is recognizable with zero rows. JSON content is outside this probe.",
        redetect_versions=("1",),
    ),
    Artifact(
        "HOV12",
        names=("trajectory_wp.csv",),
        kind="csv",
        evidence={
            "column_groups": [["t", "x", "y", "z", "yaw"]],
            "column_types": {"t": "int", "x": "float", "y": "float", "z": "float", "yaw": "float"},
        },
        context_check=hover_csv_acquisition(), version="2",
        note="The typed waypoint layout identifies the structure. Aircraft provenance is a separate observation.",
        redetect_versions=("1",),
    ),
    Artifact(
        "HOV13",
        paths=(
            "data/user/0/com.zerozerorobotics.hover", "storage/emulated/0/android/data/com.zerozerorobotics.hover",
            "files/.crashlytics.v3/*/open-sessions/*/native/app.json",
            "files/.crashlytics.v3/*/open-sessions/*/native/device.json",
            "open-sessions/*/native/app.json", "open-sessions/*/native/device.json",
        ),
        names=("app.json", "device.json"),
        kind="json",
        evidence={"key_groups": [["app_identifier", "version_name", "version_code"], ["build_model"]]},
        check=application_session_check(_HOVER_PACKAGE),
        context_check=_hover_session_context,
        companions=(CompanionRule(None, "session_app", True, "SAME_CRASH_SESSION",
                                  verified_file_key="companion_app_file_id"),),
        input_check=inventory_namespaces(
            "data/user/0/com.zerozerorobotics.hover", "storage/emulated/0/android/data/com.zerozerorobotics.hover",
        ),
        note="The directory names provide extraction namespace observations.",
        entry_types=("file", "directory"),
        version="2",
    ),
    Artifact(
        "HOV14",
        paths=(".hover/trajectory/*.csv",),
        names=("*.csv",),
        kind="csv",
        evidence={"column_groups": [[
            "utc_time", "presentation_time", "flight_time", "altitude", "source", "gps_status",
            "latitude", "longitude", "flight_speed", "flight_distance",
        ]]},
        context_check=hover_csv_acquisition(media_trajectory=True), version="2",
        note="This header identifies the media trajectory structure. Aircraft provenance is a separate observation.",
        redetect_versions=("1",),
    ),
    Artifact(
        "HOV15",
        paths=(
            ".mediathumb/hover_x1pro_*_still.jpg", "cache/thumb/hover/*", "files/preview_image_log/*",
            "library/lastframe/*",
        ),
        names=("hover_x1pro_*.mp4", "hover_x1pro_*_still.jpg"),
        kind="media",
        evidence={"formats": ["jpeg", "png", "webp", "mp4"]},
        check=capture_media_check,
        context_check=capture_role, version="4",
        redetect_versions=("1", "2"),
    ),
    Artifact(
        "POT01",
        paths=("track_configs/*",),
        names=(
            "feature_check_config_free_track.xml", "feature_check_config_quick_shot.xml",
            "tracking_config_free_track.xml", "tracking_config_quick_shot.xml", "nano_tracker_config_quick_shotv3.yaml",
            "nano_tracker_config_quick_shot.yaml", "nano_tracker_config_free_track.yaml",
        ),
        kind="xml",
        formats=("xml", "yaml"),
        signature=tracking_settings_signature(_TRACKING_YAML_KEYS),
        check=tracking_settings_check(yaml_keys=_TRACKING_YAML_KEYS, xml_root="tracking_config"),
        note="The settings check applies to prepared XML and YAML files.",
        version="3",
        profiles=(
            _potensic_profile("aircraft.tracking_config_xml", data_format="xml"),
            _potensic_profile("aircraft.tracker_yaml", data_format="yaml"),
        ),
    ),
    Artifact(
        "POT02",
        paths=("config/rf_power_offset",),
        names=("rf_power_offset",),
        kind="text",
        signature=lambda prefix: prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b'"pwr_offset"'),
        check=json_member_array_check("pwr_offset"),
        profiles=(_potensic_profile("aircraft.rf_power_offset"),),
    ),
    Artifact(
        "POT03",
        paths=("storage/emulated/0/android/data/com.ipotensic.atom/files/flightreplay/*.txt", "files/flightreplay/*.txt"),
        kind="binary",
        evidence={"frames": [{
            "magic_hex": "00", "header_size": 3, "length_offset": 1, "length_size": 2, "body_prefixes": ["7b"],
            "length_includes_header": False,
        }]},
        signature=_native_signature,
        check=native_log_check(header_values={"lv": 2, "av": "3.4.2", "fv": "4.5.2"},
                               lengths={1: 52, 3: 34, 4: 68}, version="native-lv2"),
        note="Observed av=3.4.2, fv=4.5.2, and a 68-byte type 4 body. The type 0 length is variable.",
        version="2",
        profiles=(_potensic_profile("android.flight_replay", format_version="native-lv2"),),
    ),
    Artifact(
        "POT04",
        paths=("files/logs/app_log_*.log",),
        names=("app_log_*.log",),
        kind="text",
        evidence={"marker_groups": [["FlightRevGps"], ["FlightRevRecord"]]},
        check=android_app_log_check,
        context_check=app_log_context("android"),
        context_check_on_unknown=True,
        version="2",
        profiles=(_potensic_profile("android.app_log"),),
    ),
    Artifact(
        "POT05",
        paths=("data/user/0/com.ipotensic.atom/databases/map.db", "databases/map.db"),
        names=("map.db",),
        kind="sqlite",
        evidence={"tables": {
            "flightitemheader": ["id", "date", "flightsn", "flightlogfile"],
            "localfileitem": ["id", "localabspath", "latitude", "longitude"],
        }},
        companions=(CompanionRule("-journal", "journal", False, "HAS_JOURNAL", require_adjacent_name=True,
                                  block_if_registered=True),),
        version="2",
        profiles=(_potensic_profile("android.map_db"),),
    ),
    Artifact(
        "POT06",
        paths=("files/mmkv/mmkv.default", "files/mmkv/mmkv.default.crc"),
        names=("mmkv.default", "mmkv.default.crc"),
        kind="mmkv",
        signature=lambda prefix: b"key_login_account" in prefix,
        check=mmkv_account_check("key_login_account"),
        note="A related CRC file does not itself provide a validation result.",
        profiles=(_potensic_profile("android.mmkv"),),
    ),
    Artifact(
        "POT07",
        paths=("files/flightlog/*/*-camlinux.bin",),
        names=("*-camlinux.bin",),
        kind="text",
        signature=camera_log_signature,
        check=camera_log_check,
        context_check=camera_log_context(
            "android", re.compile(r"(?:^|/)files/flightlog/[^/]+/[^/]+-camlinux\.bin$", re.I),
        ),
        context_check_on_unknown=True,
        version="2",
        profiles=(_potensic_profile("android.camlinux"),),
    ),
    Artifact(
        "POT08",
        paths=("documents/flightlogfiles/*/*.txt",),
        kind="binary",
        evidence={"frames": [{
            "magic_hex": "00", "header_size": 3, "length_offset": 1, "length_size": 2, "body_prefixes": ["7b"],
            "length_includes_header": False,
        }]},
        signature=_native_signature,
        check=native_log_check(header_values={"lv": 0, "av": "2.0.4(501)", "fv": "4.5.2"},
                               lengths={1: 52, 3: 34, 4: 71}, version="native-lv0"),
        note="Observed av=2.0.4(501), fv=4.5.2, and a 71-byte type 4 body. The type 0 length is variable.",
        version="2",
        profiles=(_potensic_profile("ios.flight_log", format_version="native-lv0"),),
    ),
    Artifact(
        "POT09",
        paths=("meta/dumpsys_package.txt",),
        names=("dumpsys_package.txt",),
        kind="text",
        signature=_dumpsys_signature,
        check=android_package_check(_ATOM_ANDROID, include_manifest=False),
        version="2",
        profiles=(_potensic_profile("android.dumpsys_package"),),
    ),
    Artifact(
        "POT10",
        paths=("library/preferences/com.ipotensic.potensiceve.plist",),
        names=("com.ipotensic.potensiceve.plist", ".com.apple.mobile_container_manager.metadata.plist"),
        kind="plist",
        evidence={"key_groups": [["accountUserInfo"], ["preAcount"], ["ATUserDafaultManageKey"], ["MCMMetadataIdentifier"]]},
        check=plist_preferences_check(
            embedded_key="accountUserInfo", embedded_fields={"mail": str, "userId": int},
            preference_groups=({"preAcount": str}, {"preAccountWay": int}),
            container_identifier=_ATOM_IOS, integer_list="connectDeviceID", identify_variant=True,
        ),
        context_check=_ATOM_IOS_CONTEXT,
        note="The stored-location settings shape is outside the typed account and container checks.",
        version="2",
        profiles=(
            _potensic_profile("ios.preferences", format_variant="preferences"),
            _potensic_profile("ios.container_metadata", format_variant="container_metadata"),
        ),
    ),
    Artifact(
        "POT11",
        paths=("documents/p1profiles/identifermodel.data",),
        names=("identifermodel.data",),
        kind="plist",
        evidence={"key_groups": [["identifer", "file", "mediaAllType"]],
                  "key_types": {"identifer": "str", "file": "str", "mediaAllType": "int"}},
        check=plist_array_check(required={"identifer": str, "file": str, "mediaAllType": int},
                                optional={"filesize": str, "fps": str, "width": str, "height": str}),
        context_check=_ATOM_IOS_CONTEXT,
        profiles=(_potensic_profile("ios.identifer_model"),),
    ),
    Artifact(
        "POT12",
        paths=("library/caches/com.ipotensic.potensiceve/cache.db",),
        names=("cache.db",),
        kind="sqlite",
        evidence={"tables": _URL_CACHE_TABLES},
        context_check=_url_cache_context,
        context_check_on_unknown=True,
        companions=(
            CompanionRule("-wal", "wal", True, "HAS_WAL", require_adjacent_name=True,
                          verified_file_key="verified_wal_file_id"),
            CompanionRule("-shm", "shm", False, "HAS_SHM", require_adjacent_name=True, block_if_registered=True),
        ),
        version="2",
        redetect_versions=("1",),
        profiles=(_potensic_profile("ios.cache_db"),),
    ),
    Artifact(
        "POT13",
        paths=("documents/applogs/ios_app_log_*.log",),
        names=("ios_app_log_*.log",),
        kind="text",
        evidence={"marker_groups": [["Send", "fffd"], ["Receive", "fffe"]]},
        check=wire_log_check,
        context_check=app_log_context("ios"),
        context_check_on_unknown=True,
        extended_signature=True,
        version="4",
        redetect_versions=("1", "2"),
        profiles=(_potensic_profile("ios.app_log"),),
    ),
    Artifact(
        "POT14",
        paths=("documents/fcfpvlogsfiles/*-atom-drone/*-camlinux.bin",),
        names=("*-camlinux.bin",),
        kind="text",
        signature=camera_log_signature,
        check=camera_log_check,
        context_check=camera_log_context(
            "ios", re.compile(r"(?:^|/)documents/fcfpvlogsfiles/[^/]+-atom-drone/[^/]+-camlinux\.bin$", re.I),
        ),
        context_check_on_unknown=True,
        version="2",
        profiles=(_potensic_profile("ios.camlinux"),),
    ),
    Artifact(
        "POT15",
        paths=("app/sd/atom_001/dcim/ptsc_*.srt", "atom_001/dcim/ptsc_*.srt"),
        names=("ptsc_*.srt",),
        kind="text",
        evidence={"marker_groups": [[" --> ", "H:", "D:", "HS:", "DS:", "GPS:("]]},
        check=timed_caption_check(measurements=(("H", "m"), ("D", "m"), ("HS", "m/s"), ("DS", "m/s")),
                                  coordinate_key="GPS", allow_surrounding_text=True),
        version="2",
        profiles=(_potensic_profile("aircraft.srt"),),
    ),
    Artifact(
        "POT16",
        paths=("app/sd/.atom_media.db",),
        names=(".atom_media.db",),
        kind="sqlite",
        evidence={
            "tables": {"media_info": ["ID", "key", "mtype", "time", "path"]},
            "declared_types": {"media_info": {"ID": "INTEGER", "key": "INT", "mtype": "INT",
                                               "time": "UNSIGNED BIGINT", "path": ("VARCHAR", "VARCHAR(255)")}},
            "primary_keys": {"media_info": ("ID",)}, "not_null": {"media_info": ("path",)},
        },
        version="2",
        profiles=(_potensic_profile("aircraft.media_db"),),
    ),
    Artifact(
        "POT17",
        paths=("app/sd/atom_001/dcim/ptsc_*.mp4", "atom_001/dcim/ptsc_*.mp4"),
        names=("ptsc_*.mp4",),
        kind="media",
        evidence={"formats": ["mp4"]},
        signature=lambda prefix: len(prefix) >= 16 and prefix[4:8] == b"ftyp",
        check=probe_iso_media,
        context_check=_sd_media_context,
        profiles=(_potensic_profile("aircraft.dcim_mp4"),),
    ),
    Artifact(
        "POT18",
        paths=("tmp/atom2_probe_result.txt", "app/sd/atom2_probe_result.txt"),
        names=("atom2_probe_result.txt",),
        kind="text",
        evidence={"marker_groups": [["start_rtl8821", "RemoteID"]]},
        check=log_header_check(
            r"^[ \t]*[0-9]+[ \t]+\S+[ \t]+[0-9]+:[0-9]{2}[ \t]+"
            r"(?:\{[^{}]+\}[ \t]+)?(?:/bin/sh[ \t]+)?(?:\S+/)?start_rtl8821(?:\.sh)?"
            r"[ \t]+RemoteID[ \t]+(?:2\.4G|5G)[ \t]+\S+[ \t]+\S+(?:[ \t]|$)",
            "remote_id_process_arguments",
        ),
        note="This is acquisition metadata. A process argument alone does not establish the aircraft serial number.",
        version="2",
        profiles=(_potensic_profile("aircraft.probe_result"),),
    ),
)


# Additional Potensic aircraft rules

_TEXT_LIMIT = 64 * 1024
_AIRCRAFT = ("aircraft",)


def _setting_check(pattern: str, basis: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    match = re.compile(pattern, re.MULTILINE)

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_TEXT_LIMIT + 1)
        limited = len(sample) > _TEXT_LIMIT
        details = {"sampled_bytes": len(sample), "sample_limited": limited}
        if limited:
            return FormatProbe(None, None, "unknown", "The aircraft setting exceeds the sample limit.", details=details)
        try:
            text = sample.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = ""
        printable = all(char.isprintable() or char in "\r\n\t" for char in text)
        if not printable or match.search(text) is None:
            return FormatProbe(None, None, "unknown", "The expected aircraft setting was not found.", details=details)
        return FormatProbe("text", None, "identified", basis, details=details)

    return check


def _index_scope(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    member = context.original_path.replace("\\", "/").lstrip("/")
    if PurePosixPath(member).parts != ("last_index",):
        return FormatProbe(None, None, "unknown", "LastIndex is outside the data root.", details=probe.details)
    return probe


def _symlink_check(entry: "InventoryFile") -> FormatProbe:
    target = entry.link_target
    if entry.entry_type not in {"symlink", "link"} or not target or "\0" in target:
        return FormatProbe(None, None, "unknown", "No registered symbolic link target was found.")
    return FormatProbe("symlink", None, "identified", "The symbolic link target is recorded in evidence metadata.",
                       details={"link_target": target})


def _raw_byte_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    if not stream.read(1):
        return FormatProbe(None, None, "unknown", "No byte was found at offset zero.")
    return FormatProbe("binary", None, "identified", "Found a byte at offset zero.")


_ATOM2_ARTIFACTS = (
    Artifact(
        "POT19",
        paths=("config/wifi/hostapd_2.4g.conf", "config/wifi/hostapd_5g.conf", "config/wifi/hostapd_rid.conf"),
        kind="text",
        check=_setting_check(r"^ssid=", "Found an SSID setting line."),
        platform_hints=_AIRCRAFT,
        profiles=(_potensic_profile("aircraft.hostapd_conf"),),
    ),
    Artifact(
        "POT20",
        paths=("last_index",),
        kind="text",
        check=_setting_check(r"\ALastIndex=[0-9]+;(?:\r?\n)?\Z", "Found a LastIndex setting."),
        context_check=_index_scope,
        platform_hints=_AIRCRAFT,
        profiles=(_potensic_profile("aircraft.last_index"),),
    ),
    Artifact(
        "POT21",
        paths=("config/cellphone_id", "config/token", "config/wifi/country_code.txt", "upgrading/big_pack_md5",
               "upgrading/big_pack_version", "etc/fs-version"),
        kind="text",
        check=_setting_check(r"\S", "Found a non-empty aircraft setting."),
        platform_hints=_AIRCRAFT,
        profiles=(_potensic_profile("aircraft.single_value"),),
    ),
    Artifact(
        "POT22",
        paths=("config/rid",),
        kind="symlink",
        entry_types=("symlink", "link"),
        entry_check=_symlink_check,
        platform_hints=_AIRCRAFT,
        profiles=(_potensic_profile("aircraft.symlink"),),
    ),
    Artifact(
        "POT23",
        paths=("upgrading/dev_id/esc",),
        kind="binary",
        check=_raw_byte_check,
        platform_hints=_AIRCRAFT,
        profiles=(_potensic_profile("aircraft.raw_byte"),),
    ),
)


# DJI logs and decoded flight records

_FLIGHT_LOG_SAMPLE_LIMIT = 256 * 1024
_JSON_BOM = b"\xef\xbb\xbf"
_FLIGHT_LOG_JSON_SPACE = b" \t\r\n"
_LOGCAT = re.compile(
    r"^(?:\s*\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+(?:\d+\s+){0,2}[VDIWEFAS]\s+[^:]+:\s*"
    r"|\s*[VDIWEFAS]/[^:]+:\s*)"
)
_PRODUCT_SERIAL = re.compile(r"(?:get product SN:|\[SEC activate\] production sn:)\s*\S", re.IGNORECASE)
_TRACK_VARIANTS = re.compile(r"\b(?:AppMultiObjectBox95|SOT_INDEX)\b")
_PACKAGE_BLOCK = re.compile(r"^\s*Package\s+\[([^\]]+)\]")
_V3_HEADER = b"DJI_LOG_V3"
_V3_DATA_OFFSET = 0x100
_V3_FRAME_MIN_BYTES = 12
_V3_DECLARATION_TYPE = 65533
# GPS type 2096 with 72 payload bytes does not distinguish Neo from Mavic Air 2.
_V3_FLIGHT_LAYOUTS = {
    "Neo": ((12, 84), frozenset({(2104, 76), (1125, 119), (49000, 402)})),
    "Neo 2": ((12, 85), frozenset({(1125, 128), (49000, 412)})),
    "Mavic Air 2": ((12, 70), frozenset({(1000, 57), (1700, 38), (20560, 35)})),
}
_V3_LAYOUT_MARKERS = frozenset(
    marker for osd, others in _V3_FLIGHT_LAYOUTS.values() for marker in (osd, *others)
)
_REFLECTED_BYTES = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))
_VIO_HEADERS = (b"\x55\xaa", b"\xaa\x55")


def _flight_log_sample(stream: BinaryIO) -> tuple[bytes, bool]:
    data = stream.read(_FLIGHT_LOG_SAMPLE_LIMIT + 1)
    return data[:_FLIGHT_LOG_SAMPLE_LIMIT], len(data) > _FLIGHT_LOG_SAMPLE_LIMIT


def _flight_log_strict_json(data: bytes):
    def invalid_constant(_value):
        raise ValueError("Non-JSON constant")

    return json.loads(data, parse_constant=invalid_constant, object_pairs_hook=_unique_json_object)


def raw_flight_record_reference(_stream: BinaryIO, _path: Path) -> FormatProbe:
    return FormatProbe(
        None, None, "unknown", "Provide a supported externally decoded input linked to this FlightRecord candidate.",
        details={"hold_kind": "external_processing_required", "protection_state": "unconfirmed"},
    )


def decoded_record_signature(prefix: bytes) -> bool:
    leading = prefix.removeprefix(_JSON_BOM).lstrip(_FLIGHT_LOG_JSON_SPACE)
    return bool(prefix) and (not leading or leading.startswith((b"{", b"[")))


def decoded_android_records(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    if limited:
        leading = sample.removeprefix(_JSON_BOM).lstrip(_FLIGHT_LOG_JSON_SPACE)
        possible_array = not leading or leading.startswith(b"[")
        return FormatProbe(
            None, None, "unknown", "No complete decoded Android record array was confirmed.",
            details={"sample_limited": possible_array},
        )
    try:
        tree = _flight_log_strict_json(sample)
    except (ValueError, RecursionError):
        tree = None
    if not isinstance(tree, list) or not tree or not all(
        isinstance(record, dict) and {"record_index", "type", "data"} <= record.keys() for record in tree
    ):
        return FormatProbe(None, None, "unknown", "No top-level array of record_index/type/data objects was confirmed.")
    return FormatProbe("json", None, "pending", "The record envelope matches; the supported data leaf structure is unspecified.",
                       details={"condition_structure_match": True, "sampled_records": len(tree),
                                "hold_kind": "condition_unspecified"})


def decoded_ios_record(line: bytes) -> dict | None:
    try:
        record = _flight_log_strict_json(line)
    except (ValueError, RecursionError):
        return None
    if isinstance(record, dict) and (
        isinstance(record.get("parsedClass"), str) and bool(record["parsedClass"].strip())
        and isinstance(record.get("parsed"), dict)
        and all(type(record.get(key)) is int and record[key] >= 0 for key in ("index", "offset"))
        and type(record.get("recordType")) in {str, int}
    ):
        return record
    return None


def decoded_ios_records(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    lines = sample.splitlines()
    if limited and not sample.endswith((b"\r", b"\n")):
        lines = lines[:-1]
    count = 0
    for line in lines:
        if not line.strip():
            continue
        if decoded_ios_record(line) is None:
            return FormatProbe(None, None, "unknown", "A complete line lacks the decoded object and typed source record fields.")
        count += 1
    if not count:
        return FormatProbe(None, None, "unknown", "No complete decoded JSONL records were available.",
                           details={"sample_limited": limited})
    return FormatProbe("jsonl", None, "identified", "Each sampled line has a decoded object and source record fields.",
                       details={"sampled_records": count, "sample_limited": limited})


def logcat_serial(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    try:
        lines = sample.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = []
    if limited and lines and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    for line in lines:
        prefix = _LOGCAT.match(line)
        if prefix is not None and _PRODUCT_SERIAL.search(line, prefix.end()):
            return FormatProbe("text", None, "identified", "A logcat record contains the documented product serial marker.",
                               details={"log_variant": "product_serial", "sample_limited": limited})
    return FormatProbe(None, None, "unknown", "The product serial markers did not occur in a verified logcat record.")


def camera_text_context(context, probe: FormatProbe) -> FormatProbe:
    basename = PurePosixPath(context.original_path.replace("\\", "/")).name.casefold()
    if probe.status == "unknown" and basename == "cam.log":
        return replace(probe, status="pending", basis="The camera recording message grammar is unspecified.",
                       details={**probe.details, "hold_kind": "condition_unspecified"})
    return probe


def tracking_text(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    try:
        tokens = sorted(set(_TRACK_VARIANTS.findall(sample.decode("utf-8-sig"))))
    except UnicodeDecodeError:
        tokens = []
    basis = "The focus state and target parent/index grammars are unspecified."
    return FormatProbe("text" if tokens else None, None, "pending", basis,
                       details={"condition_structure_match": bool(tokens), "matched_markers": tokens,
                                "sample_limited": limited, "hold_kind": "condition_unspecified"})


def android_installation_metadata(package: str, stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    try:
        lines = sample.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = []
    if limited and lines and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    current: dict[str, str] = {}
    blocks: list[dict[str, str]] = [current]
    model_present = False
    for line in lines:
        block = _PACKAGE_BLOCK.match(line)
        if block:
            current = {"package": block[1]}
            blocks.append(current)
            continue
        key, separator, value = line.strip().partition("=")
        if not separator or not value.strip():
            continue
        if key == "ro.product.model":
            model_present = True
        elif key in {"package", "versionName", "versionCode"}:
            if key == "package" and "package" in current:
                current = {}
                blocks.append(current)
            current[key] = value
    for block in blocks:
        if block.get("package") != package:
            continue
        version_code = block.get("versionCode", "").split(maxsplit=1)
        if "versionName" in block or (version_code and re.fullmatch(r"[0-9]+", version_code[0])):
            return FormatProbe("text", None, "identified", "Package and versions occur together in an installation block.",
                               details={"metadata_role": "installed_package", "sample_limited": limited})
    if model_present:
        return FormatProbe("text", None, "identified", "An acquisition-time device model property is present.",
                           details={"metadata_role": "device_property", "sample_limited": limited})
    return FormatProbe(None, None, "unknown", "No supported device property or matching package block was confirmed.")


def dji_v3_signature(prefix: bytes) -> bool:
    return _V3_HEADER in prefix[:_V3_DATA_OFFSET]


def _reflect_crc_word(value: int) -> int:
    return (_REFLECTED_BYTES[value & 0xFF] << 8) | _REFLECTED_BYTES[value >> 8]


_V3_REFLECTED_SEED = _reflect_crc_word(0x3692)


def _v3_crc(frame: memoryview) -> int:
    # Reflect both values because crc_hqx processes the high bit first.
    return _reflect_crc_word(crc_hqx(frame.tobytes().translate(_REFLECTED_BYTES), _V3_REFLECTED_SEED))


def dji_v3_framing(family: str, stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _flight_log_sample(stream)
    if not dji_v3_signature(sample):
        return FormatProbe(None, None, "unknown", "No DJI_LOG_V3 header was confirmed.")

    view = memoryview(sample)
    cursor = _V3_DATA_OFFSET
    checksum_budget = 8 * len(sample)
    checksum_budget_exhausted = False
    boundary_failures = checksum_failures = verified_frames = declaration_frames = 0
    first_frame = None
    markers = set()
    while (offset := sample.find(b"\x55", cursor)) >= 0:
        cursor = offset + 1
        if offset + 3 > len(sample):
            if not limited:
                boundary_failures += 1
            break
        length = int.from_bytes(view[offset + 1:offset + 3], "little")
        end = offset + length
        if length < _V3_FRAME_MIN_BYTES:
            boundary_failures += 1
            continue
        if end > len(sample):
            if not limited:
                boundary_failures += 1
            continue
        # Cap checksum work during resynchronization.
        if length - 2 > checksum_budget:
            checksum_budget_exhausted = True
            break
        checksum_budget -= length - 2
        if _v3_crc(view[offset:end - 2]) != int.from_bytes(view[end - 2:end], "little"):
            checksum_failures += 1
            continue
        if first_frame is None:
            first_frame = (offset, length)
        verified_frames += 1
        record_type = int.from_bytes(view[offset + 4:offset + 6], "little")
        payload_bytes = length - _V3_FRAME_MIN_BYTES
        if record_type == _V3_DECLARATION_TYPE and payload_bytes:
            declaration_frames += 1
        marker = (record_type, payload_bytes)
        if marker in _V3_LAYOUT_MARKERS:
            markers.add(marker)
        cursor = end

    details = {
        "representation": "dji_log_v3",
        "condition_structure_match": False,
        "sampled_bytes": len(sample),
        "sample_limited": limited,
        "checksum_budget_exhausted": checksum_budget_exhausted,
        "verified_frame_count": verified_frames,
        "checksum_failed_candidates": checksum_failures,
        "boundary_failed_candidates": boundary_failures,
        "declaration_type_frames": declaration_frames,
        "declaration_schema_status": "unverified",
        "observed_layouts": sorted(markers),
    }
    if first_frame is None:
        status = "invalid" if not (limited or checksum_budget_exhausted) and (checksum_failures or boundary_failures) else "unknown"
        return FormatProbe("binary" if status == "invalid" else None, None, status,
                           "No complete CRC-verified DJI Log v3 frame was found in the inspected range.", details=details)
    details.update(frame_offset=first_frame[0], declared_frame_bytes=first_frame[1])

    osd_families = {name for name, (osd, _) in _V3_FLIGHT_LAYOUTS.items() if osd in markers}
    if checksum_budget_exhausted:
        basis = "CRC-verified frames were found. The checksum budget was exhausted before checking the layout evidence."
    elif len(osd_families) > 1:
        families = sorted(osd_families)
        return FormatProbe("binary", None, "pending",
                           f"CRC-verified frames contain conflicting OSD layouts for {', '.join(families)}.", details={
                               **details, "condition_structure_match": True, "observed_layout_families": families,
                               "hold_kind": "conflicting_layout_evidence",
                           })
    elif not declaration_frames:
        basis = "CRC-verified frames were found. The sample lacks a CRC-verified, nonempty type 65533 record."
    else:
        observed_family = next(iter(osd_families), None)
        if observed_family is not None and markers & _V3_FLIGHT_LAYOUTS[observed_family][1]:
            details["observed_layout_family"] = observed_family
            if observed_family != family:
                return FormatProbe(None, None, "unknown", f"The sample supports the {observed_family} layout family.",
                                   details=details)
            return FormatProbe(
                "binary", None, "identified",
                f"CRC-verified {family} OSD and corroborating layouts occur with a type 65533 record.",
                details={**details, "condition_structure_match": True},
            )
        basis = "CRC-verified frames and a type 65533 record were found. The sample lacks corroborating family layouts."
    return FormatProbe("binary", None, "pending", basis, details={**details, "hold_kind": "condition_unspecified"})


def vio_signature(prefix: bytes) -> bool:
    return prefix.startswith(_VIO_HEADERS)


def vio_header(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(50)
    if not vio_signature(sample) or len(sample) < 50:
        return FormatProbe(None, None, "unknown", "No VIO marker with enough bytes for a 48-byte payload was confirmed.")
    return FormatProbe(
        "binary", None, "pending", "The VIO marker matches; the type 151 and length field offsets are unspecified.",
        details={"condition_structure_match": True, "hold_kind": "condition_unspecified"},
    )


def nav_declaration_context(context, probe: FormatProbe) -> FormatProbe:
    inventory = context.inventory
    active = inventory.files[context.file_id]
    path = PurePosixPath(active.original_path.replace("\\", "/"))
    declaration = path.name.casefold() == "navi_config.vc"
    siblings = []
    for file in inventory.files.values():
        if file.file_id == active.file_id or file.parent_id != active.parent_id or file.entry_type != "file":
            continue
        candidate = PurePosixPath(file.original_path.replace("\\", "/"))
        if candidate.parent != path.parent:
            continue
        name_matches = (candidate.name.casefold().startswith("navi_viewer_data.bin") if declaration else
                        candidate.name.casefold() == "navi_config.vc")
        if name_matches:
            try:
                context.resolve_related(file.file_id)
            except (OSError, ValueError):
                continue
            siblings.append(str(file.file_id))
    if len(siblings) != 1:
        basis = "The matching NAV declaration or data file is missing or ambiguous in the same original session."
        hold_kind = "input_evidence"
    else:
        basis = "The NAV companion is present; the declaration and BOX_detection_flag layout are unspecified."
        hold_kind = "condition_unspecified"
    return replace(probe, status="pending", basis=basis, details={
        **probe.details, "nav_companion_candidates": siblings, "hold_kind": hold_kind,
    })


# DJI registered acquisition context

_ACQUISITION_SAMPLE_LIMIT = 256 * 1024
_RECOVER_SCAN_BYTES = 8 * 1024 * 1024
_ROW_LIMIT = 2_000
_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_ACQUISITION_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_RECOVER_MODELS = {model.casefold(): model for model in ("DJI NEO 2", "DJI NEO", "Mavic Air 2")}


def _acquisition_path_parts(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not value:
        return ()
    parts = PurePosixPath(value.replace("\\", "/")).parts
    if any(part == ".." or ":" in part for part in parts):
        return ()
    return tuple(part for part in parts if part != "/")


def _invalid_constant(_value):
    raise ValueError("Non-JSON constant")


def _acquisition_strict_json(data: bytes | str):
    return json.loads(data, parse_constant=_invalid_constant)


def _acquisition_sample(stream: BinaryIO) -> tuple[bytes, bool]:
    data = stream.read(_ACQUISITION_SAMPLE_LIMIT + 1)
    return data[:_ACQUISITION_SAMPLE_LIMIT], len(data) > _ACQUISITION_SAMPLE_LIMIT


def _unknown(reason: str, **details) -> FormatProbe:
    return FormatProbe(None, None, "unknown", reason, details=details)


def _pending(probe: FormatProbe, reason: str, **details) -> FormatProbe:
    return replace(probe, status="pending", basis=reason, details={**probe.details, **details})


def _acquisition_manifest_rows(tree: object, key: str) -> list[dict]:
    pending = [tree]
    records = []
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            if key in node:
                records.append(node)
                if len(records) > _ROW_LIMIT:
                    return records
            else:
                pending.extend(reversed(tuple(node.values())))
    return records


def _digest_row(row: dict, *, state: str, path: str, with_attempt: bool = False) -> bool:
    return (
        bool(_acquisition_path_parts(row.get(path))) and isinstance(row.get("remote"), str) and bool(row["remote"])
        and isinstance(row.get(state), str) and bool(row[state])
        and type(row.get("bytes")) is int and row["bytes"] >= 0
        and isinstance(row.get("sha256"), str) and _SHA256.fullmatch(row["sha256"]) is not None
        and (not with_attempt or type(row.get("attempt")) is int and row["attempt"] >= 0)
    )


def _manifest_prefix_value(sample: bytes, *, key: str | None = None, first_item: bool = False) -> object:
    """Read a complete value from a truncated JSON document."""
    decoder = json.JSONDecoder(parse_constant=_invalid_constant)
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(sample, final=False)
        position = _ACQUISITION_JSON_SPACE.match(text).end()
        if key is not None:
            if text[position:position + 1] != "{":
                return None
            position = _ACQUISITION_JSON_SPACE.match(text, position + 1).end()
            while True:
                name, end = decoder.raw_decode(text, position)
                end = _ACQUISITION_JSON_SPACE.match(text, end).end()
                if not isinstance(name, str) or text[end:end + 1] != ":":
                    return None
                position = _ACQUISITION_JSON_SPACE.match(text, end + 1).end()
                if name == key:
                    break
                _, end = decoder.raw_decode(text, position)
                end = _ACQUISITION_JSON_SPACE.match(text, end).end()
                if text[end:end + 1] != ",":
                    return None
                position = _ACQUISITION_JSON_SPACE.match(text, end + 1).end()
        if first_item:
            if text[position:position + 1] != "[":
                return None
            position = _ACQUISITION_JSON_SPACE.match(text, position + 1).end()
        value, end = decoder.raw_decode(text, position)
        end = _ACQUISITION_JSON_SPACE.match(text, end).end()
        closing_delimiter = "]" if first_item else "}"
        if text[end:end + 1] in {",", closing_delimiter}:
            return value
    except (ValueError, RecursionError):
        pass
    return None


def _limited_manifest(reason: str, sample: bytes, *, named: bool, manifest_role: str | None = None,
                      data_format: str = "json", **details) -> FormatProbe:
    if not named and manifest_role is None:
        return _unknown(reason)
    scope = {"sample_limited": True, "sampled_bytes": len(sample), **details}
    if manifest_role is None:
        return _unknown(reason, **scope)
    return FormatProbe(data_format, None, "pending", reason, details={
        **scope, "manifest_role": manifest_role, "condition_structure_match": True, "hold_kind": "inspection_limit",
    })


def copy_manifest(stream: BinaryIO, path: Path) -> FormatProbe:
    sample, limited = _acquisition_sample(stream)
    if limited:
        item = _manifest_prefix_value(sample, first_item=True) if b'"relative_destination"' in sample else None
        role = "copy_verification" if isinstance(item, dict) and _digest_row(
            item, state="acquisition_status", path="relative_destination",
        ) else None
        if role is None and b'"production_sn"' in sample:
            common = _manifest_prefix_value(sample, key="common")
            if isinstance(common, dict) and isinstance(common.get("production_sn"), str) and common["production_sn"].strip():
                role = "product_info"
        name = path.name.casefold()
        return _limited_manifest(
            "The copy-verification document exceeds the inspection limit.", sample,
            named=name == "획득파일_복사검증.json" or fnmatchcase(name, "info*.json"), manifest_role=role,
        )
    try:
        tree = _acquisition_strict_json(sample)
    except (ValueError, RecursionError):
        return _unknown("The copy-verification JSON is unavailable.")
    common = tree.get("common") if isinstance(tree, dict) else None
    if isinstance(common, dict) and isinstance(common.get("production_sn"), str) and common["production_sn"].strip():
        return FormatProbe("json", None, "identified", "The product document has /common/production_sn.",
                           details={"manifest_role": "product_info"})
    rows = _acquisition_manifest_rows(tree, "relative_destination")
    if not rows or not all(_digest_row(row, state="acquisition_status", path="relative_destination") for row in rows):
        return _unknown("No copy-verification record has the required path, status, byte count and SHA-256.")
    if len(rows) > _ROW_LIMIT:
        return _limited_manifest("The copy-verification document exceeds the row inspection limit.", sample, named=False,
                                 manifest_role="copy_verification", sampled_rows=_ROW_LIMIT, row_limit_reached=True)
    return FormatProbe("json", None, "identified", "Copy-verification records have their required fields.",
                       details={"manifest_role": "copy_verification", "sampled_rows": len(rows)})


def _inventory_row(row: object) -> bool:
    return isinstance(row, dict) and bool(_acquisition_path_parts(row.get("path"))) and row.get("kind") in ("file", "dir", "directory")


def _acquisition_sample_rows(sample: bytes, *, limited: bool) -> tuple[int, bool]:
    lines = sample.splitlines(keepends=True)
    if limited and lines and not lines[-1].endswith((b"\r", b"\n")):
        lines.pop()
    count = 0
    try:
        for line in lines:
            if not line.strip():
                continue
            row = _acquisition_strict_json(line)
            if not (isinstance(row, dict) and type(row.get("attempt")) is int and row["attempt"] >= 0
                    and _acquisition_path_parts(row.get("remote")) and isinstance(row.get("status"), str) and row["status"]
                    and (row["status"] != "complete" or _digest_row(row, state="status", path="remote", with_attempt=True))):
                return 0, False
            if count == _ROW_LIMIT:
                return count, True
            count += 1
    except (ValueError, RecursionError):
        return 0, False
    return count, False


def acquisition_manifest(stream: BinaryIO, path: Path) -> FormatProbe:
    sample, limited = _acquisition_sample(stream)
    if limited:
        count, row_limited = _acquisition_sample_rows(sample, limited=True)
        reason = "The acquisition manifest exceeds the inspection limit."
        if count:
            return _limited_manifest(reason, sample, named=False, manifest_role="acquisition", data_format="jsonl",
                                     sampled_rows=count, row_limit_reached=row_limited)
        item = _manifest_prefix_value(sample, key="entries", first_item=True) if b'"entries"' in sample else None
        return _limited_manifest(reason, sample, named=path.name.casefold() in {
            "inventory.json", "acquisition.jsonl", "summary.json",
        }, manifest_role="inventory" if _inventory_row(item) else None)
    try:
        tree = _acquisition_strict_json(sample)
    except (ValueError, RecursionError):
        tree = None
    entries = tree.get("entries") if isinstance(tree, dict) else None
    if isinstance(entries, list) and entries and all(map(_inventory_row, entries)):
        return FormatProbe("json", None, "identified", "Inventory entries have original paths and kinds.",
                           details={"manifest_role": "inventory", "sampled_rows": len(entries)})
    count, row_limited = _acquisition_sample_rows(sample, limited=False)
    if row_limited:
        return _limited_manifest("The acquisition manifest exceeds the row inspection limit.", sample, named=False,
                                 manifest_role="acquisition", data_format="jsonl", sampled_rows=count,
                                 row_limit_reached=True)
    if count:
        return FormatProbe("jsonl", None, "identified", "Acquisition rows have paths, attempts and states.",
                           details={"manifest_role": "acquisition", "sampled_rows": count})
    if path.name.casefold() == "summary.json":
        return FormatProbe(None, None, "pending", "The summary's identifying final-state fields are unspecified.",
                           details={"hold_kind": "condition_unspecified"})
    return _unknown("No acquisition inventory or attempt records matched the documented structure.")


def _container(inventory, item) -> UUID | None:
    seen = {item.file_id}
    parent_id = item.parent_id
    while parent_id is not None and parent_id not in seen:
        seen.add(parent_id)
        parent = inventory.files.get(parent_id)
        if parent is None:
            return None
        if parent.entry_type == "file":
            return parent_id
        parent_id = parent.parent_id
    return None


def _manifest_index(context) -> dict:
    inventory = context.inventory
    source = inventory.files[context.file_id]
    folder = _acquisition_path_parts(source.original_path)[:-1]
    container = _container(inventory, source)
    index = {}
    for item in inventory.files.values():
        if item.file_id == context.file_id or _container(inventory, item) != container:
            continue
        parts = _acquisition_path_parts(item.original_path)
        if parts[:len(folder)] != folder or len(parts) <= len(folder):
            continue
        relative = parts[len(folder):]
        index.setdefault((item.entry_type, relative), []).append(item)
        if relative[0] == "files" and len(relative) > 1:
            index.setdefault((item.entry_type, relative[1:]), []).append(item)
    return index


def _manifest_candidates(index: dict, path: str, *, remote: bool = False, kind: str = "file"):
    expected = _acquisition_path_parts(path)
    if not expected:
        return []
    matches = index.get((kind, expected))
    if matches or not remote:
        return matches or []
    for start in range(1, len(expected) - 1):
        matches = index.get((kind, expected[start:]))
        if matches:
            return matches
    return []


def manifest_provenance(context, probe: FormatProbe) -> FormatProbe:
    if probe.status == "unknown" and PurePosixPath(context.original_path).name.casefold() == "summary.json":
        return _pending(probe, "The summary's identifying final-state fields are unspecified.")
    if probe.status != "identified" or probe.details.get("manifest_role") == "product_info":
        return probe
    role = probe.details["manifest_role"]
    try:
        with context.work_path.open("rb") as stream:
            sample, limited = _acquisition_sample(stream)
        if limited:
            return _pending(probe, "The manifest exceeds the inspection limit.")
        if context.sha256 is None or hashlib.sha256(sample).hexdigest() != context.sha256.casefold():
            return _pending(probe, "The manifest no longer matches its registered hash.")
        if role == "inventory":
            rows = _acquisition_strict_json(sample)["entries"]
        elif role == "acquisition":
            rows = [_acquisition_strict_json(line) for line in sample.splitlines() if line.strip()]
        else:
            rows = _acquisition_manifest_rows(_acquisition_strict_json(sample), "relative_destination")
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        return _pending(probe, "Could not reopen the manifest in the verified workspace.")

    index = _manifest_index(context)
    if role == "inventory":
        expected = [_manifest_candidates(index, row["path"], remote=True,
                                         kind="file" if row["kind"] == "file" else "directory") for row in rows]
        confirmed = sum(len(matches) == 1 for matches in expected)
        if confirmed != len(rows):
            return _pending(probe, "Some inventory entries lack a unique acquired path and kind.",
                            matched_acquired_entries=confirmed)
        return replace(probe, basis="Inventory paths and kinds match registered entries in the same acquisition.",
                       details={**probe.details, "matched_acquired_entries": confirmed})

    if role == "acquisition":
        selected = {}
        for row in rows:
            if row["status"] == "complete" and (row["remote"] not in selected
                                               or row["attempt"] >= selected[row["remote"]]["attempt"]):
                selected[row["remote"]] = row
        rows = list(selected.values())
    if not rows:
        return _pending(probe, "The manifest contains no final completed acquisition to verify.")
    confirmed = []
    for row in rows:
        remote = role == "acquisition"
        candidates = _manifest_candidates(index, row["remote" if remote else "relative_destination"], remote=remote)
        matches = [item for item in candidates if item.sha256 and item.sha256.casefold() == row["sha256"].casefold()]
        if len(matches) != 1:
            continue
        try:
            if context.resolve_related(matches[0].file_id).stat().st_size == row["bytes"]:
                confirmed.append(str(matches[0].file_id))
        except (OSError, ValueError):
            continue
    if len(confirmed) != len(rows):
        return _pending(probe, "Some completed acquisitions lack a unique working file with matching path, size and SHA-256.",
                        matched_acquired_file_ids=confirmed, attempted_cross_checks=len(rows))
    return replace(probe, basis="Manifest records match registered and prepared files by path, size and SHA-256.",
                   details={**probe.details, "matched_acquired_file_ids": confirmed})


def _recover_models(context: DetectionContext) -> tuple[list[dict], str | None, dict]:
    findings: dict[str, dict] = {}
    try:
        with _open_local(context.work_path, context.work_path.lstat()) as stream:
            sample = stream.read(_RECOVER_SCAN_BYTES + 1)
    except OSError:
        return [], "The registered decoded FlightRecord could not be read.", {}
    limited = len(sample) > _RECOVER_SCAN_BYTES
    if limited:
        sample = sample[:sample.rfind(b"\n", 0, _RECOVER_SCAN_BYTES) + 1]
    scope = {"sampled_bytes": len(sample), "sample_limited": limited}
    if not limited and hashlib.sha256(sample).hexdigest() != context.sha256:
        return [], "The decoded FlightRecord no longer matches its registered SHA-256.", scope

    stream = io.BytesIO(sample)
    line_number = typed_rows = 0
    while line := stream.readline(_ACQUISITION_SAMPLE_LIMIT + 1):
        line_number += 1
        if len(line) > _ACQUISITION_SAMPLE_LIMIT:
            return [], "A line exceeds the FlightRecord inspection limit.", scope
        if not line.strip():
            continue
        record = decoded_ios_record(line)
        if record is None:
            return [], "A line lacks the typed FlightRecord envelope." if typed_rows else None, scope
        typed_rows += 1
        if record["parsedClass"] != "Recover":
            continue
        value = record["parsed"].get("aircraft_name")
        if not isinstance(value, str) or not value:
            continue
        if len(value) > 128 or not value.isprintable():
            return [], "A Recover record has an unreadable aircraft name.", scope
        findings.setdefault(value.casefold(), {
            "raw_value": value,
            "file_id": str(context.file_id),
            "original_path": context.original_path,
            "sha256": context.sha256,
            "location": {"line": line_number, "byte_offset": stream.tell() - len(line), "json_pointer": "/parsed/aircraft_name"},
            "declared_original_record": {key: record[key] for key in ("index", "offset", "recordType")},
            "original_links": list(context.original_links),
        })
        if len(findings) > 1:
            return list(findings.values()), None, scope
    return list(findings.values()), None, scope


def model_attribution(inventory, contexts: Iterable[DetectionContext]) -> dict:
    observations = []
    inspection_issues = []
    inspected = []
    if inventory.processing.get("external_processing"):
        for context in contexts:
            if not context.original_links:
                continue
            models, issue, scope = _recover_models(context)
            observations.extend(models)
            inspected.append({"file_id": str(context.file_id), **scope})
            if issue is None and scope.get("sample_limited"):
                issue = "The decoded FlightRecord exceeds the model inspection limit."
            if issue:
                inspection_issues.append({"file_id": str(context.file_id), "reason": issue})

    observed = {item["raw_value"].casefold(): item["raw_value"] for item in observations}
    details = {"observations": observations, "observed_values": sorted(observed.values()), "inspected_files": inspected}
    if len(observed) > 1:
        return {"status": "pending", "basis": "Linked Recover records report conflicting aircraft names.",
                "hold_kind": "conflicting_model_evidence", **details}
    if inspection_issues:
        return {"status": "pending", "basis": "The linked decoded FlightRecord inspection is incomplete.",
                "hold_kind": "incomplete_model_evidence", "inspection_issues": inspection_issues, **details}
    if not observed:
        return {"status": "pending", "basis": "No linked FLY03 Recover aircraft_name was verified.", **details}
    model = _RECOVER_MODELS.get(next(iter(observed)))
    if model is None:
        return {"status": "pending", "basis": "The Recover aircraft name is outside the documented exact names.",
                **details}
    return {"status": "identified", "basis": "A linked FLY03 Recover aircraft_name matches the full documented name.",
            "model": model, **details}


def album_provenance(context, probe: FormatProbe) -> FormatProbe:
    if probe.status != "identified":
        return probe
    inventory = context.inventory
    current = inventory.files[context.file_id]
    seen = set()
    original_uri_path = unquote(urlsplit(inventory.original_uri).path)
    candidates = [_acquisition_path_parts(re.sub(r"^/[A-Za-z]:", "", original_uri_path))]
    while current is not None and current.file_id not in seen:
        seen.add(current.file_id)
        candidates.append(_acquisition_path_parts(current.original_path))
        current = inventory.files.get(current.parent_id)
    for path in candidates:
        parts = tuple(part.casefold() for part in path)
        if "sdcard_dcim_djialbum.tar" in parts or any(
            pair == ("dcim", "djialbum") for pair in zip(parts, parts[1:])
        ):
            return replace(probe, basis="A JPEG working file is linked to the registered acquired album.",
                           details={**probe.details, "acquired_album_context": True})
    return _pending(probe, "The verified JPEG has no registered DJIAlbum location or album-container reference.")


# DJI media and analytics

_FLIGHT_MEDIA_SAMPLE_LIMIT = 256 * 1024
_SOF_MARKERS = frozenset((0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf))
_ANALYTICS_SCHEMA = sqlite_schema_rule("FLY05", tables={"com_dji_analytics": ("Message", "Timestamp")})


class _MessagePack:
    def __init__(self, data: bytes):
        self.data = memoryview(data)
        self.offset = 0
        self.nodes = 4_000

    def read(self, size: int) -> bytes:
        end = self.offset + size
        if end > len(self.data):
            raise ValueError("Incomplete MessagePack value")
        result = bytes(self.data[self.offset:end])
        self.offset = end
        return result

    def number(self, size: int) -> int:
        return int.from_bytes(self.read(size), "big")

    def value(self, depth: int = 0):
        self.nodes -= 1
        if depth > 20 or self.nodes < 0:
            raise ValueError("MessagePack inspection limit reached")
        marker = self.number(1)
        if marker < 0x80 or marker >= 0xe0 or marker in (0xc0, 0xc2, 0xc3):
            return None
        if 0x80 <= marker <= 0x8f or marker in (0xde, 0xdf):
            count = marker & 15 if marker <= 0x8f else self.number(2 if marker == 0xde else 4)
            mapping = {}
            for _ in range(count):
                key = self.value(depth + 1)
                value = self.value(depth + 1)
                if isinstance(key, str):
                    if key in mapping:
                        raise ValueError("Duplicate MessagePack key")
                    mapping[key] = value
            return mapping
        if 0x90 <= marker <= 0x9f or marker in (0xdc, 0xdd):
            count = marker & 15 if marker <= 0x9f else self.number(2 if marker == 0xdc else 4)
            return [self.value(depth + 1) for _ in range(count)]
        if 0xa0 <= marker <= 0xbf:
            return self.read(marker & 31).decode("utf-8")
        if marker in (0xd9, 0xda, 0xdb):
            return self.read(self.number((1, 2, 4)[marker - 0xd9])).decode("utf-8")
        if marker in (0xc4, 0xc5, 0xc6):
            return self.read(self.number((1, 2, 4)[marker - 0xc4]))
        if marker in (0xc7, 0xc8, 0xc9):
            self.read(1 + self.number((1, 2, 4)[marker - 0xc7]))
            return None
        if marker in (0xca, 0xcb):
            self.read(4 if marker == 0xca else 8)
            return None
        if 0xcc <= marker <= 0xd3:
            self.read((1, 2, 4, 8)[(marker - 0xcc) % 4])
            return None
        if 0xd4 <= marker <= 0xd8:
            self.read(1 + (1 << (marker - 0xd4)))
            return None
        raise ValueError("Unsupported MessagePack marker")


def _eventvalue_json(data: bytes) -> bool:
    def invalid_constant(_value):
        raise ValueError("Non-JSON constant")

    reader = _MessagePack(data)
    try:
        root = reader.value()
        if not isinstance(root, dict) or reader.offset != len(data):
            return False
        pending = [root]
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                value = node.get("eventvalue")
                if isinstance(value, (str, bytes)):
                    try:
                        json.loads(value, parse_constant=invalid_constant)
                    except (ValueError, RecursionError):
                        pass
                    else:
                        return True
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
    except (ValueError, RecursionError):
        return False
    return False


def sqlite_analytics(stream: BinaryIO, path: Path) -> FormatProbe:
    schema = _ANALYTICS_SCHEMA.probe(stream, path)
    if schema.status != "identified":
        return schema
    sampled = 0
    remaining = 200

    def limit() -> int:
        nonlocal remaining
        remaining -= 1
        return int(remaining <= 0)

    uri = f"{path.absolute().as_uri()}?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            db.set_progress_handler(limit, 500)
            rows = db.execute(
                "SELECT Message FROM com_dji_analytics WHERE typeof(Message) = 'blob' AND length(Message) <= ? LIMIT 16",
                (_FLIGHT_MEDIA_SAMPLE_LIMIT,),
            )
            for (payload,) in rows:
                sampled += 1
                if _eventvalue_json(payload):
                    return replace(schema, basis="A bounded Message BLOB sample is a MessagePack map with eventvalue JSON.",
                                   details={**schema.details, "sampled_messages": sampled})
    except sqlite3.Error:
        basis = "The schema matches; the Message sample could not be read within the inspection limit."
    else:
        basis = "The schema matches; no sampled Message BLOB confirmed the MessagePack map and eventvalue JSON."
    return replace(schema, status="pending", basis=basis,
                   details={**schema.details, "condition_structure_match": True, "sampled_messages": sampled})


def _exif_date_state(data: bytes) -> str:
    if not data.startswith(b"Exif\0\0"):
        return "absent"
    tiff = data[6:]
    order = {b"II": "little", b"MM": "big"}.get(tiff[:2])
    if order is None:
        return "unreadable"

    def number(offset: int, size: int) -> int:
        if offset < 0 or offset + size > len(tiff):
            raise ValueError("Invalid EXIF offset")
        return int.from_bytes(tiff[offset:offset + size], order)

    def tag(directory: int, wanted: int) -> int | None:
        entries = number(directory, 2)
        for offset in range(directory + 2, directory + 2 + entries * 12, 12):
            if number(offset, 2) == wanted:
                return offset
        return None

    try:
        if number(2, 2) != 42:
            return "unreadable"
        exif_pointer = tag(number(4, 4), 0x8769)
        if exif_pointer is None:
            return "absent"
        if (number(exif_pointer + 2, 2), number(exif_pointer + 4, 4)) != (4, 1):
            return "unreadable"
        entry = tag(number(exif_pointer + 8, 4), 0x9003)
        if entry is None:
            return "absent"
        length = number(entry + 4, 4)
        offset = entry + 8 if length <= 4 else number(entry + 8, 4)
        if number(entry + 2, 2) != 2 or not length or offset + length > len(tiff):
            return "unreadable"
        value = tiff[offset:offset + length].rstrip(b"\0").decode("ascii")
        return "present" if value else "unreadable"
    except (ValueError, UnicodeError):
        return "unreadable"


def jpeg_album_file(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_FLIGHT_MEDIA_SAMPLE_LIMIT)
    if not sample.startswith(b"\xff\xd8\xff"):
        return FormatProbe(None, None, "unknown", "No JPEG start marker was confirmed.")
    cursor = 2
    has_frame = False
    date = "absent"
    while cursor < len(sample) and sample[cursor] == 0xff:
        while cursor < len(sample) and sample[cursor] == 0xff:
            cursor += 1
        if cursor + 3 > len(sample):
            break
        marker = sample[cursor]
        if marker in (0xd9, 0xda):
            break
        size = int.from_bytes(sample[cursor + 1:cursor + 3], "big")
        end = cursor + 1 + size
        if size < 2 or end > len(sample):
            break
        payload = sample[cursor + 3:end]
        if marker in _SOF_MARKERS and len(payload) >= 6 and payload[5] > 0:
            has_frame = (len(payload) == 6 + payload[5] * 3
                         and int.from_bytes(payload[1:3], "big") > 0 and int.from_bytes(payload[3:5], "big") > 0)
        elif marker == 0xe1 and date != "present":
            checked = _exif_date_state(payload)
            if checked != "absent":
                date = checked
        cursor = end
    if not has_frame:
        return FormatProbe(None, None, "unknown", "The JPEG sample did not contain a readable frame header.")
    return FormatProbe("jpeg", None, "identified", "A JPEG frame header is present in the working file.",
                       details={"exif_datetime_original": date, "header_sample_bytes": len(sample)})


# DJI external FlightRecord bundle

_PACKAGE_FORMAT = "CERBERUS-DJI-FR-DECRYPTED/1"
_DATA_FORMAT = "dji_flightrecord_intermediate"
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_INDEX_BYTES = 16 * 1024 * 1024
_MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_MAX_RECORDS = 25_000
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
_RECORD_STATES = {"aes_plaintext", "outer_xor_decoded_inner_unverified", "encrypted_original_payload"}


class _BundleLimit(ValueError):
    pass


def _logical_path(value: str) -> PurePosixPath:
    return PurePosixPath(value.replace("\\", "/").casefold())


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _hash(value: object) -> str | None:
    return value.casefold() if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _registered_bytes(context: DetectionContext, item, limit: int, role: str) -> bytes:
    if not _count(item.size_bytes) or item.size_bytes > limit:
        raise _BundleLimit(f"The {role} exceeds the bundle inspection limit.")
    path = context.work_path if item.file_id == context.file_id else context.resolve_related(item.file_id)
    with _open_local(path, path.lstat()) as stream:
        data = stream.read(item.size_bytes + 1)
    if len(data) != item.size_bytes or hashlib.sha256(data).hexdigest() != _hash(item.sha256):
        raise ValueError(f"The {role} does not match its registered size and SHA-256.")
    return data


def _document(context: DetectionContext, item, limit: int, role: str) -> dict:
    data = _registered_bytes(context, item, limit, role)
    try:
        value = json.loads(data, object_pairs_hook=_unique_json_object)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"The {role} is not a valid JSON object.") from error
    if not isinstance(value, dict):
        raise ValueError(f"The {role} is not a valid JSON object.")
    return value


def _named(value: object, expected: str) -> bool:
    return isinstance(value, str) and value.casefold() == expected


def _flight_bundle_manifest_rows(manifest: dict, name: str) -> list[dict]:
    entries = manifest.get("files")
    if not isinstance(entries, list):
        return []
    return [row for row in entries if isinstance(row, dict) and _named(row.get("file"), name)]


def _record_counts(data: bytes, index: dict, declared: dict) -> dict:
    start, end = index.get("recordStartOffset"), index.get("recordEndOffset")
    if not _count(start) or not _count(end) or not start < end <= len(data):
        raise ValueError("The indexed record range falls outside the bundle output.")
    trailer = index.get("trailerHex")
    trailer_offset = index.get("trailerOffset")
    if not _count(trailer_offset) or trailer_offset != end or not isinstance(trailer, str) or trailer.casefold() != data[end:].hex():
        raise ValueError("The output trailer does not match the index.")

    records, count = index.get("records"), declared.get("records")
    if not isinstance(records, list) or not _count(count) or not records or len(records) != count:
        raise ValueError("The manifest record count does not match the index.")
    if len(records) > _MAX_RECORDS:
        raise _BundleLimit("The record count exceeds the bundle inspection limit.")

    offset = start
    counts = Counter()
    view = memoryview(data)
    for ordinal, row in enumerate(records):
        if not isinstance(row, dict) or type(row.get("index")) is not int or row["index"] != ordinal:
            raise ValueError("The record index is not a contiguous sequence.")
        size = row.get("outputPayloadLength")
        kind = row.get("recordType")
        state = row.get("status")
        payload = offset + 3
        if not _count(size) or size > 65535 or not _count(kind) or kind > 255 or not isinstance(state, str):
            raise ValueError(f"Invalid record metadata at index {ordinal}.")
        tail = payload + size
        frame_offset, payload_offset = row.get("outputOffset"), row.get("outputPayloadOffset")
        if (tail >= end or not _count(frame_offset) or frame_offset != offset
                or not _count(payload_offset) or payload_offset != payload
                or data[offset] != kind or int.from_bytes(view[offset + 1:payload], "little") != size or data[tail] != 255):
            raise ValueError(f"The frame at index {ordinal} does not match the indexed bounds, type or terminator.")
        if hashlib.sha256(view[payload:tail]).hexdigest() != _hash(row.get("outputPayloadSha256")):
            raise ValueError(f"The payload SHA-256 differs at index {ordinal}.")
        if state not in _RECORD_STATES:
            raise ValueError(f"Unrecognized record status at index {ordinal}.")
        counts[state] += 1
        offset = tail + 1
    expected = declared.get("counts")
    if (offset != end or not isinstance(expected, dict)
            or any(key not in _RECORD_STATES or not _count(value) for key, value in expected.items())
            or counts != Counter(expected)):
        raise ValueError("The indexed records do not cover the declared range and status counts.")
    return {
        "record_count": count,
        "record_status_counts": dict(counts),
        "record_start_offset": start,
        "record_end_offset": end,
    }


def flight_record_bundle_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    """Check the intermediate format, sidecars, and original link."""
    current = context.inventory.files.get(context.file_id)
    if current is None:
        return replace(probe, status="pending")
    logical = _logical_path(current.original_path)
    if not logical.name.endswith(".txt"):
        return replace(probe, status="pending")
    manifest_name = "format-manifest.json"
    index_name = logical.name.removesuffix(".txt") + ".index.json"
    siblings = {manifest_name: [], index_name: []}
    for item in context.inventory.files.values():
        if item.entry_type != "file" or item.parent_id != current.parent_id:
            continue
        path = _logical_path(item.original_path)
        if path.parent == logical.parent and path.name in siblings:
            siblings[path.name].append(item)
    manifests, indices = siblings[manifest_name], siblings[index_name]
    if not indices and len(manifests) != 1:
        return replace(probe, status="pending")

    details = dict(probe.details)
    try:
        if len(manifests) > 1 or len(indices) > 1:
            raise ValueError("Multiple manifest or index files match the bundle directory.")
        manifest = _document(context, manifests[0], _MAX_MANIFEST_BYTES, "manifest") if manifests else {}
        rows = _flight_bundle_manifest_rows(manifest, logical.name)
        if not indices and (manifest.get("format") != _PACKAGE_FORMAT or not rows):
            return replace(probe, status="pending")
        index = _document(context, indices[0], _MAX_INDEX_BYTES, "index") if indices else {}
        if _PACKAGE_FORMAT not in (manifest.get("format"), index.get("format")):
            return replace(probe, status="pending")
        details["package_format"] = _PACKAGE_FORMAT
        if not indices or not manifests:
            details["hold_kind"] = "intermediate_bundle_incomplete"
            return replace(probe, status="pending", basis="The intermediate bundle requires both same-directory sidecars.",
                           details=details)
        if (any(doc.get("format") != _PACKAGE_FORMAT or doc.get("nativeDjiCompatible") is not False
                for doc in (manifest, index)) or len(rows) != 1 or not _named(rows[0].get("index"), index_name)
                or not _named(index.get("outputFile"), logical.name)):
            raise ValueError("The bundle manifest and index do not identify the same supported output.")
        declared = rows[0]
        data = _registered_bytes(context, current, _MAX_OUTPUT_BYTES, "output")
        if (not _count(declared.get("bytes")) or declared["bytes"] != len(data)
                or _hash(current.sha256) != _hash(declared.get("sha256"))
                or _hash(current.sha256) != _hash(index.get("outputSha256"))):
            raise ValueError("The output size or SHA-256 disagrees with the manifest or index.")
        details.update(_record_counts(data, index, declared))
    except _BundleLimit as error:
        if not indices:
            return replace(probe, status="pending")
        details.update(hold_kind="intermediate_bundle_incomplete", sample_limited=True)
        return replace(probe, status="pending", basis=str(error), details=details)
    except OSError:
        if not indices:
            return replace(probe, status="pending")
        details.update(hold_kind="intermediate_bundle_incomplete", inspection_failed=True)
        return replace(probe, status="pending", basis="A registered intermediate bundle file could not be read.",
                       details=details)
    except ValueError as error:
        if not indices:
            return replace(probe, status="pending")
        return replace(probe, status="invalid", basis=str(error),
                       details={**details, "condition_structure_match": False})

    details.update(condition_structure_match=True, manifest_file_id=str(manifests[0].file_id),
                   index_file_id=str(indices[0].file_id))
    source_sha256, source_file = _hash(index.get("sourceSha256")), index.get("sourceFile")
    declared_archive, source_member = index.get("sourceTar"), index.get("sourceMember")
    source_archive = PureWindowsPath(declared_archive).name if isinstance(declared_archive, str) else None
    lookup = context.find_original_file
    original_verified = bool(
        lookup is not None and source_sha256 and isinstance(source_file, str) and source_file.strip()
        and (declared_archive is None or bool(source_archive))
        and (source_member is None or isinstance(source_member, str) and bool(source_member.strip()))
        and bool(source_archive) == bool(source_member)
        and lookup(source_sha256, source_file, source_archive, source_member)
    )
    details["original_verified"] = original_verified
    if not original_verified:
        details["hold_kind"] = "missing_processing_provenance"
        return FormatProbe(_DATA_FORMAT, None, "pending",
                           "The intermediate bundle is verified, but its linked original was not verified.", details=details)
    details.pop("hold_kind", None)
    return FormatProbe(_DATA_FORMAT, None, "unsupported",
                       "The intermediate bundle and original link are verified. Supply an interpreted FLY02 or FLY03 export.",
                       details=details)


# DJI aircraft and DJI Fly artifact rules

_FLY_ACCOUNT_TABLES = {"notch_data": ("id", "mail")}


def _fly_account_schema(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if "required_tables" not in probe.details:
        return probe
    effective = inspect_sqlite_with_wal(context, tables=_FLY_ACCOUNT_TABLES, main_file_probe=probe)
    if effective is probe:
        return probe
    main_matched = probe.status == "identified"
    wal_unverified = effective.status == "pending" and bool(effective.details.get("wal_candidate_ids"))
    return replace(
        effective,
        details={**effective.details, "main_file_schema_matched": main_matched,
                 "condition_structure_match": main_matched or effective.status == "identified" or wal_unverified},
    )


def _dji_model_name(model: str) -> str:
    return model.casefold().removeprefix("dji ")


def _dji_dat_readiness(probe: FormatProbe) -> tuple[str, str] | None:
    if probe.details.get("declaration_schema_status") != "verified":
        return "The DJI DAT declaration schema was not verified.", "declaration_schema_unverified"
    return None


_FLIGHT_ARTIFACTS = (
    Artifact(
        "NEO01",
        names=("inventory.json", "acquisition.jsonl", "summary.json"),
        kind="json",
        evidence={"key_groups": [["entries"], ["remote", "attempt", "status"]]},
        check=acquisition_manifest,
        context_check=manifest_provenance,
        context_check_on_unknown=True,
        version="2",
        note=(
            "Inventory entries carry path and kind. Acquisition rows carry remote, status, attempt, bytes, and sha256. "
            "Link the final complete record to the acquired files and retain incomplete attempts. The package root varies."
        ),
    ),
    Artifact(
        "NEO02",
        paths=("flight*/flyctrl/*.dat",),
        names=("fly-*.dat",),
        check=partial(dji_v3_framing, "Neo"),
        signature=dji_v3_signature,
        version="4",
        note=(
            "The optional files directory is acquisition packaging. Verify build information, 0x55 frames after 0x100, "
            "the U16LE total length of at least 12 bytes, and supported declarations. Known payloads include "
            "OSD 12 (84B), GNSS0 2104 (76B), Core 1125 (119B), and Extend 49000 (402B, "
            "fmu_fly_extend.in_air_time). Detection verifies frame CRCs and observed layout markers. "
            "Handoff requires verification against a supported declaration schema."
        ),
        redetect_versions=("1", "2", "3"),
        readiness_check=_dji_dat_readiness,
    ),
    Artifact(
        "NEO2_DAT",
        paths=("flight*/flyctrl/*.dat",),
        names=("fly-*.dat",),
        check=partial(dji_v3_framing, "Neo 2"),
        signature=dji_v3_signature,
        platform_hints=_AIRCRAFT,
        note=(
            "Verify OSD 12 (85B) with Core 1125 (128B) or Extend 49000 (412B). "
            "The shared GNSS0 layout does not confirm the Neo 2 family. Handoff requires a verified declaration schema."
        ),
        readiness_check=_dji_dat_readiness,
    ),
    Artifact(
        "NEO03",
        paths=("flight*/camera/log/*.log", "flight*/system/*.log"),
        names=("cam.log", "system.log"),
        kind="text",
        evidence={"marker_groups": [["get product SN:"], ["[SEC activate] production sn:"]]},
        check=logcat_serial,
        context_check=camera_text_context,
        context_check_on_unknown=True,
        note="The camera recording and filename messages use a separate grammar from system serial-number messages.",
    ),
    Artifact(
        "NEO04",
        paths=("flight*/dji_perception/1/*.log",),
        names=("focus_track.log", "target_manager.log"),
        kind="text",
        evidence={"marker_groups": [["AppMultiObjectBox95"], ["SOT_INDEX"]]},
        check=tracking_text,
        note="Preserve the focus-track status and target-manager record types separately.",
    ),
    Artifact(
        "MAV01",
        paths=("info/info*.json",),
        names=("획득파일_복사검증.json", "info*.json"),
        kind="json",
        evidence={"key_groups": [["relative_destination", "remote", "acquisition_status", "bytes", "sha256"],
                                 ["common.production_sn"]]},
        check=copy_manifest,
        context_check=manifest_provenance,
        version="2",
        note=(
            "Compare a copy-verification record's bytes and SHA-256 to the acquired file and retain the processing "
            "history. Product info uses the separate /common/production_sn structure."
        ),
    ),
    Artifact(
        "MAV02",
        paths=("flyctrl/fly*.dat",),
        names=("fly*.dat",),
        check=partial(dji_v3_framing, "Mavic Air 2"),
        signature=dji_v3_signature,
        version="4",
        note=(
            "FLY056.DAT and FLY057.DAT are the documented samples. Other numbers are candidates. Verify OSD 12 (70B), "
            "mr_controller 1000 (57B), rc_debug_info 1700 (38B), GPS 2096 (72B, same-record date/time), "
            "drone_pos_valid 20560 (35B), and the 32768 diagnostic/API/FSM message role where present. "
            "GPS records can overlap with Neo, so the detector uses the Air 2 OSD and corroborating layouts. "
            "Handoff requires verification against a supported declaration schema."
        ),
        redetect_versions=("1", "2", "3"),
        readiness_check=_dji_dat_readiness,
    ),
    Artifact(
        "MAV03",
        paths=("dji_perception/*/vio_pose.log",),
        names=("vio_pose.log",),
        check=vio_header,
        signature=vio_signature,
        note="Sessions 55 and 56 are documented samples. A .log extension does not identify the binary layout.",
    ),
    Artifact(
        "MAV04",
        paths=("navigation/*/navi_config.vc", "navigation/*/navi_viewer_data.bin*"),
        names=("navi_config.vc", "navi_viewer_data.bin*"),
        kind="binary",
        context_check=nav_declaration_context,
        context_check_on_unknown=True,
        note="The documented samples use sessions 55/56 and navi_viewer_data.bin.1. Retain declaration ID 28 and its data link.",
    ),
    Artifact(
        "MAV05",
        paths=(
            "navigation/*/navi_tracking_info.txt",
            "navigation/*/target_manager.log",
            "system/kmsg.log*",
            "system/system.log*",
            "camera/log/timestamp_check_log_index_*.log",
        ),
        names=(
            "navi_tracking_info.txt", "target_manager.log", "kmsg.log*", "system.log*",
            "timestamp_check_log_index_*.log",
        ),
        pending="Requires the corresponding tracking, request, uptime, media, or recording start/stop message grammar.",
        note="Sessions 55 and 56 are documented samples. Keep the distinct log types and their record roles.",
    ),
    Artifact(
        "FLY01",
        names=("*flightrecord_*.txt",),
        check=raw_flight_record_reference,
        context_check=flight_record_bundle_context,
        context_check_on_unknown=True,
        version="2",
        note=(
            "The filename alone leaves protection unresolved. Verify intermediate output with its index and manifest."
        ),
    ),
    Artifact(
        "FLY02",
        kind="json",
        evidence={"key_groups": [["record_index", "type", "data"]]},
        check=decoded_android_records,
        signature=decoded_record_signature,
        requirements=("processing_provenance", "processing_tool_version"),
        model_condition="FLY08",
        version="2",
        note=(
            "The external Android record has no fixed filename or suffix. Retain TAR/member/hash, decoder version, "
            "output location and hash."
        ),
        redetect_versions=("1",),
        require_observed_model=True, normalize_observed_model=_dji_model_name,
    ),
    Artifact(
        "FLY03",
        kind="json",
        evidence={"json_lines": True, "key_groups": [["parsedClass", "parsed", "index", "offset", "recordType"]]},
        check=decoded_ios_records,
        signature=decoded_record_signature,
        requirements=("processing_provenance", "processing_tool_version"),
        model_condition="FLY08",
        version="3",
        note="The output has no fixed name or suffix.",
        redetect_versions=("1", "2"),
        require_observed_model=True, normalize_observed_model=_dji_model_name,
    ),
    Artifact(
        "FLY04",
        paths=("dji.go.v5/databases/notch_data.db",),
        names=("notch_data.db",),
        kind="sqlite",
        evidence={"tables": _FLY_ACCOUNT_TABLES},
        context_check=_fly_account_schema,
        context_check_on_unknown=True,
        companions=(
            CompanionRule("-wal", "wal", False, "HAS_WAL", require_adjacent_name=True, block_if_registered=True,
                          verified_file_key="verified_wal_file_id"),
            CompanionRule("-shm", "shm", False, "HAS_SHM", require_adjacent_name=True, block_if_registered=True),
        ),
        note="Verify the effective schema with the acquired WAL when present. Keep any acquired SHM as a companion.",
        version="2",
        redetect_versions=("1",),
    ),
    Artifact(
        "FLY05",
        paths=("dji.go.v5/files/analytics.db",),
        names=("analytics.db",),
        kind="sqlite",
        evidence={"tables": {"com_dji_analytics": ["Message", "Timestamp"]}},
        check=sqlite_analytics,
        note="Confirm both the main database schema and the supported payload variant before selecting a reader.",
    ),
    Artifact(
        "FLY06",
        paths=("dji.go.v5/databases/media_provider.db",),
        names=("media_provider.db",),
        kind="sqlite",
        evidence={"tables": {"files": ["_id", "file_guid", "file_path"]}},
        pending="The source table does not name the exact required media-type column.",
        note="files.file_path is the recorded path. An acquired file requires its own inventory entry and provenance.",
    ),
    Artifact(
        "FLY07",
        paths=("documents/djiplaybackdatabase.sqlite",),
        names=("djiplaybackdatabase.sqlite",),
        kind="sqlite",
        evidence={"tables": {"DJIPlayback_MediaMap": ["_id", "file_guid", "file_name", "phasset_path", "file_type"]}},
        note="Keep any acquired database companions in their original context. TAR packaging and a leading ./ are optional.",
    ),
    Artifact(
        "FLY08",
        kind="inventory",
        input_check=model_attribution,
        input_source_rules=("FLY03",),
        version="2",
        note="Read the exact aircraft_name in a linked decoded FlightRecord Recover record. Other record layouts are unspecified.",
    ),
    Artifact(
        "FLY09",
        paths=("meta/device.txt", "meta/dumpsys_package*.txt"),
        names=("device.txt", "dumpsys_package*.txt"),
        kind="text",
        evidence={"marker_groups": [["ro.product.model="], ["package=", "versionName=", "versionCode="],
                                    ["Package [dji.go.v5]", "versionName=", "versionCode="]]},
        check=partial(android_installation_metadata, "dji.go.v5"),
        note=(
            "Retain the complete value after the first equals sign. Device properties and package installations "
            "are independent observations from acquisition time. minSdk and targetSdk are separate from versionCode."
        ),
    ),
    Artifact(
        "FLY10",
        paths=("dcim/djialbum/*", "sdcard_dcim_djialbum.tar/*", "external/sdcard_dcim_djialbum.tar"),
        names=("sdcard_dcim_djialbum.tar",),
        kind="media",
        evidence={"formats": ("jpeg",)},
        check=jpeg_album_file,
        context_check=album_provenance,
        note=(
            "Use real files from the acquired album and retain their name, size, hash, and source/member location. "
            "The TAR is sample packaging. Preserve acquired_path separately from FLY06 recorded_path. A JPEG may lack "
            "EXIF DateTimeOriginal. The attachment gives no specific format rule for other album media."
        ),
    ),
)


# FIMI recording and account structures

_FIMI_SAMPLE_BYTES = 256 * 1024
_BOX_LAYOUTS = {(0x0A, 431), (0x0A, 533), (0x32, 519), (0x64, 66)}
_BOX_MAX_FRAME_BYTES = 0xFFFF
_BOX_MAX_SUPPORTED_BYTES = max(length for _, length in _BOX_LAYOUTS)
_ADDITIONAL_LAYOUTS = {(b"\x0e\x05", 19): "relay", (b"\xff\x5a", 52): "ar1002"}
_FC_MESSAGES = {b"\x0a\x30", b"\x0a\x31", b"\x0a\x32"}
_ACCOUNT_KEYS = ("sp_key_user_info_email_or_iphone", "sp_key_user_detail.email")
_MISSING = object()


class _BoxFrame(NamedTuple):
    offset: int
    length: int
    kind: int
    checksum_status: str

    @property
    def supported(self) -> bool:
        return (self.kind, self.length) in _BOX_LAYOUTS


def _box_frames(sample: bytes, search_end: int) -> Iterator[_BoxFrame]:
    offset = sample.find(b"\xaa", 0, search_end)
    byte_sums = None
    while offset >= 0:
        next_offset = offset + 1
        if sample[offset + 4:offset + 7] == b"\x02\x00\x00":
            length = int.from_bytes(sample[offset + 1:offset + 3], "little")
            kind = sample[offset + 3]
            end = offset + length
            if length >= 13 and end <= len(sample):
                stored = int.from_bytes(sample[end - 2:end], "little")
                if length <= _BOX_MAX_SUPPORTED_BYTES:
                    calculated = sum(sample[offset:end - 2])
                else:
                    if byte_sums is None:
                        byte_sums = list(accumulate(sample, initial=0))
                    calculated = byte_sums[end - 2] - byte_sums[offset]
                if calculated & 0xFFFF == stored:
                    yield _BoxFrame(offset, length, kind, "verified")
                    next_offset = end
                elif (kind, length) in _BOX_LAYOUTS:
                    yield _BoxFrame(offset, length, kind, "mismatch")
            elif (kind, length) in _BOX_LAYOUTS:
                yield _BoxFrame(offset, length, kind, "truncated")
        offset = sample.find(b"\xaa", next_offset, search_end)


def has_box_signature(prefix: bytes) -> bool:
    return any(frame.checksum_status == "verified" for frame in _box_frames(prefix, len(prefix)))


def probe_box(stream: BinaryIO, _path: Path) -> FormatProbe:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    sample = stream.read(_FIMI_SAMPLE_BYTES + _BOX_MAX_FRAME_BYTES)
    search_end = min(size, _FIMI_SAMPLE_BYTES)
    verified_layouts = {}
    frame_failures = {}
    supported = unknown_layout = failed = None
    for frame in _box_frames(sample, search_end):
        if frame.checksum_status != "verified":
            failures = frame_failures.setdefault(frame.checksum_status, {"count": 0, "first_offset": frame.offset})
            failures["count"] += 1
            failed = failed or frame
            continue
        known_layout = frame.supported
        layout = verified_layouts.setdefault((frame.kind, frame.length), {
            "frame_type": frame.kind, "frame_length": frame.length, "known_layout": known_layout,
            "count": 0, "first_offset": frame.offset,
        })
        layout["count"] += 1
        if known_layout:
            supported = supported or frame
        else:
            unknown_layout = unknown_layout or frame
    details = {
        "search_end": search_end, "sample_limited": search_end < size,
        "verified_layouts": list(verified_layouts.values()), "frame_failures": frame_failures,
    }
    if supported is not None:
        return _box_probe(supported, "identified", "A BOX frame passed the layout and checksum checks.", details)
    if unknown_layout is not None:
        return _box_probe(unknown_layout, "unsupported", "A checksummed frame uses an unsupported BOX layout.", details)
    if failed is not None:
        basis = "A BOX frame is truncated." if failed.checksum_status == "truncated" else "A BOX frame failed its checksum."
        return _box_probe(failed, "invalid", basis, details)
    return FormatProbe(None, None, "unknown", "No supported BOX boundary was found in the inspected range.",
                       details=details)


def _box_probe(frame: _BoxFrame, status: ProbeStatus, basis: str, details: dict) -> FormatProbe:
    return FormatProbe("binary", None, status, basis, details={
        **details, "frame_offset": frame.offset, "frame_length": frame.length, "frame_type": frame.kind,
        "payload_offset": frame.offset + 11, "checksum_offset": frame.offset + frame.length - 2,
        "checksum_status": frame.checksum_status, "condition_structure_match": frame.checksum_status == "verified",
    })


def probe_playback(stream: BinaryIO, _path: Path) -> FormatProbe:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    prefix = stream.read(4)
    if not prefix.startswith((b"\xfd\x00", b"\xfd\x01")):
        return FormatProbe(None, None, "unknown", "No playback envelope was found at the start of the file.")

    offset = 0
    data_frames = inner_frames = 0
    inner_types: set[str] = set()
    terminal = False
    for _ in range(256):
        if offset >= min(size, _FIMI_SAMPLE_BYTES):
            break
        stream.seek(offset)
        header = stream.read(18)
        marker = header[:2]
        length = int.from_bytes(header[2:4], "little")
        if (len(header) < 4 or marker not in {b"\xfd\x00", b"\xfd\x01"} or offset + length > size
                or (marker == b"\xfd\x00" and length < 8) or (marker == b"\xfd\x01" and length != 12)):
            return FormatProbe("binary", None, "invalid", "A playback envelope is truncated or malformed.", details={
                "frame_offset": offset, "outer_data_frames": data_frames, "condition_structure_match": bool(offset),
            })
        offset += length
        if marker == b"\xfd\x01":
            terminal = True
            break
        data_frames += 1
        if length >= 18 and header[8] == 0xFE:
            inner_frames += 1
            inner_types.add(header[16:18].hex())

    details = {"outer_data_frames": data_frames, "terminal_frame_seen": terminal, "checked_until": offset,
               "sample_limited": offset < size, "inner_frame_candidates": inner_frames,
               "inner_message_types": sorted(inner_types), "inner_crc_status": "unspecified",
               "condition_structure_match": bool(data_frames or terminal)}
    if not inner_frames:
        return FormatProbe("binary", None, "pending", "Playback envelopes fit. The readable FE structure is unconfirmed.",
                           details=details)
    return FormatProbe("binary", None, "identified", "Playback envelopes and sampled FE message boundaries fit.",
                       details=details)


def _at_path(document: object, path: str) -> object:
    for part in path.split("."):
        if not isinstance(document, dict) or part not in document:
            return _MISSING
        document = document[part]
    return document


def json_signature(prefix: bytes) -> bool:
    return prefix.startswith(b"\xfd") or prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{")


def settings_probe(*paths: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    def probe(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_FIMI_SAMPLE_BYTES + 1)
        wrapped = sample.startswith(b"\xfd")
        details = {"representation": "fd_json" if wrapped else "json", "sampled_bytes": len(sample)}
        if len(sample) > _FIMI_SAMPLE_BYTES:
            return FormatProbe(None, None, "unknown", "Settings sample exceeds the inspection limit.", details=details)
        if wrapped:
            if len(sample) < 3 or int.from_bytes(sample[1:3], "little") != len(sample):
                return FormatProbe(None, None, "unknown", "The settings envelope length differs from the file size.",
                                   details=details)
            sample = sample[3:]
        try:
            document = json.loads(sample.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            return FormatProbe(None, None, "unknown", "The settings JSON object could not be read.", details=details)
        present = [path for path in paths if _at_path(document, path) is not _MISSING]
        details["matched_keys"] = present
        if len(present) != len(paths):
            return FormatProbe(None, None, "unknown", "The expected settings keys are missing.", details=details)
        return FormatProbe("json", None, "identified", "The expected settings keys and JSON boundary fit.", details=details)

    return probe


def has_account_signature(prefix: bytes) -> bool:
    if not prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
        return False
    return any(f'"{key.split(".", 1)[0]}"'.encode("utf-8") in prefix for key in _ACCOUNT_KEYS)


def probe_account(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_FIMI_SAMPLE_BYTES + 1)
    if len(sample) > _FIMI_SAMPLE_BYTES:
        return FormatProbe(None, None, "unknown", "Account sample exceeds the inspection limit.")
    if not sample.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        try:
            document = json.loads(sample.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            return FormatProbe(None, None, "unknown", "No recognized account representation was found.")
        matched = [key for key in _ACCOUNT_KEYS if isinstance(_at_path(document, key), str)]
        if not matched:
            return FormatProbe(None, None, "unknown", "No known account key was found.")
        return FormatProbe("json", None, "pending", "The account key lacks a verified original entry mapping.", details={
            "matched_keys": matched, "representation": "external_json", "condition_structure_match": True,
        })

    # Reject DTD and entity declarations after decoding UTF-8.
    try:
        xml = sample.decode("utf-8-sig")
        if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
            return FormatProbe(None, None, "invalid", "An XML declaration requires external processing review.")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError, ValueError):
        return FormatProbe(None, None, "unknown", "The account preferences XML could not be read.")
    entries = [entry for entry in root if entry.tag == "string" and entry.get("name") and entry.text]
    if root.tag != "map" or not entries:
        return FormatProbe(None, None, "unknown", "No named Android preference strings were found.")
    try:
        from plugins.fimi_x8_se.parsing.account_crypto import inspect_accounts, FORMAT
        verified = inspect_accounts(root)
    except ImportError:
        pass
    except (ValueError, UnicodeError, RecursionError):
        pass
    else:
        return FormatProbe("xml", FORMAT, "identified", "Known account key hashes and all value HMACs verify.",
                           details={"representation": "secure_preferences", "condition_structure_match": True,
                                    "verified_entries": verified['verified_entries'],
                                    "integrity_scope": verified['integrity_scope']})
    return FormatProbe("xml", None, "pending", "Named preferences were found. Account entry mapping is unverified.",
                       details={"named_string_entries": len(entries), "representation": "preferences_xml",
                                "condition_structure_match": True})


def probe_account_plist(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_FIMI_SAMPLE_BYTES + 1)
    if len(sample) > _FIMI_SAMPLE_BYTES:
        return FormatProbe(None, None, "unknown", "Plist sample exceeds the inspection limit.")
    if not sample.startswith(b"bplist") and (b"<!ENTITY" in sample.upper() or b"\0" in sample[:8]):
        return FormatProbe(None, None, "unknown", "The plist encoding or entity declaration is unsupported.")
    try:
        document = decode_plist(sample)
    except plistlib.InvalidFileException:
        return FormatProbe(None, None, "unknown", "The property list could not be read.")
    if not isinstance(document, dict):
        return FormatProbe("plist", None, "unknown", "No property list dictionary was found.")
    outcomes = {"set-device-sn": "missing", "lastEmail": "missing"}
    for key, expected in (("set-device-sn", str), ("lastEmail", bytes)):
        if key not in document:
            continue
        value = document[key]
        outcomes[key] = "wrong_type"
        if isinstance(value, expected):
            outcomes[key] = "matched"
            if isinstance(value, bytes):
                try:
                    value.decode("utf-8")
                except UnicodeDecodeError:
                    outcomes[key] = "invalid_utf8"
    matched = [key for key, outcome in outcomes.items() if outcome == "matched"]
    details = {"matched_keys": matched, "key_outcomes": outcomes}
    if not matched:
        return FormatProbe("plist", None, "unknown", "No expected property list key has a supported type.", details=details)
    return FormatProbe("plist", None, "identified", "An expected property list key and value type match.", details=details)


def probe_fimi_backup_info(stream: BinaryIO, _path: Path) -> FormatProbe:
    try:
        from plugins.fimi_x8_se.parsing.app_metadata import backup_fields, BACKUP_FORMAT, MAX_METADATA_BYTES
        values = backup_fields(stream.read(MAX_METADATA_BYTES + 1))
    except ImportError:
        return FormatProbe('plist', None, 'pending', 'The FIMI backup metadata decoder is unavailable.')
    except (ValueError, TypeError, OverflowError, RecursionError):
        return FormatProbe(None, None, 'unknown', 'No supported FIMI backup metadata was found.')
    return FormatProbe('plist', BACKUP_FORMAT, 'identified', 'Backup device and FIMI app metadata match.',
                       details={'condition_structure_match': True, 'app_id': values['app_id']})


def probe_additional_log(stream: BinaryIO, _path: Path) -> FormatProbe:
    header = stream.read(5)
    if len(header) != 5 or header[0] != 0xFD:
        return FormatProbe(None, None, "unknown", "No additional log envelope was found.")
    size = stream.seek(0, os.SEEK_END)
    length = int.from_bytes(header[1:3], "little")
    message = header[3:5]
    if not 5 <= length <= size:
        return FormatProbe(None, None, "unknown", "The additional log envelope exceeds the file bounds.")
    details = {"frame_length": length, "body_length": length - 3, "group_message": message.hex(),
               "inner_crc_status": "unspecified", "condition_structure_match": True}
    if message in _FC_MESSAGES:
        return FormatProbe("binary", None, "pending", "An FC message marker matches. Its expected length is unspecified.",
                           details={**details, "layout": "fc", "hold_kind": "condition_unspecified"})
    layout = _ADDITIONAL_LAYOUTS.get((message, length - 3))
    if layout is None:
        return FormatProbe(None, None, "unknown", "No supported additional log layout was found.")
    return FormatProbe("binary", None, "identified", "The known additional log frame boundary fits.",
                       details={**details, "layout": layout})


# FIMI acquisition context and artifact rules

_ANDROID_PACKAGE = "com.fimi.app.x8h"
_IOS_DOMAIN = "appdomain-com.fimi.x8h"
_ANDROID_PLAYBACK = "cache/fimilogger/x8se2022/flightplayback-*/*/*.playback"
_IOS_PLAYBACK = "documents/uavx8/flightrecord/*/*/*.playback"
_ANDROID_SETTINGS = "cache/fimilogger/x8se2022/box/*/*.setting"
_IOS_SETTINGS = "documents/uavx8sdk/flightlog/*/*/*.setting"
_IOS_PREFERENCES = ("library/preferences/uavx8/setting.plist", "library/preferences/login/userinfo.plist")
_AIRCRAFT_MEDIA = "dcim/*/*"
_ANDROID_THUMBNAILS = "cache/x8se2022/media/thum/*"
_FIMI_INSTALL_CACHE = "lib-main/dso_deps"
_IOS_MEDIA = "documents/servicekit/medias/*"
_PROCESSING = ("processing_provenance",)
_ADDITIONAL_PATHS = tuple(f"documents/uavx8sdk/flightlog/*/*/*.{suffix}" for suffix in ("fc", "relay", "ar1002"))


def _fimi_parts(path: str) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.replace("\\", "/").replace("!", "/").split("/") if part)


def _matches(path: tuple[str, ...], pattern: str) -> bool:
    parts = tuple(pattern.split("/"))
    return len(path) >= len(parts) and all(
        fnmatchcase(actual, expected) for actual, expected in zip(path[-len(parts):], parts, strict=True)
    )


def _source_paths(context: DetectionContext) -> tuple[tuple[str, ...], ...]:
    current = _fimi_parts(context.original_path)
    file = context.inventory.files.get(context.file_id)
    seen = {context.file_id}
    while file is not None and file.parent_id is not None and file.parent_id not in seen:
        seen.add(file.parent_id)
        file = context.inventory.files.get(file.parent_id)
        if file is not None:
            current = _fimi_parts(file.original_path) + current
    source = _fimi_parts(unquote(urlsplit(context.inventory.original_uri).path))
    linked = tuple(_fimi_parts(link["original_path"]) for link in context.original_links
                   if isinstance(link.get("original_path"), str))
    return (source + current, current, *linked)


def _app_scope(
    platform: str, *roles: str, structure_requires_package: bool = False,
) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    package = _ANDROID_PACKAGE if platform == "android" else _IOS_DOMAIN
    directories = tuple(dict.fromkeys(role.rsplit("/", 1)[0] + "/*" for role in roles))

    def check(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        package_paths = tuple(path for path in _source_paths(context) if package in path)
        if any(_matches(path, directory) for path in package_paths for directory in directories):
            return replace(probe, confirmed_platform=platform, details={**probe.details, "app_scope": package})
        details = {**probe.details, "hold_kind": "missing_acquisition_context"}
        if structure_requires_package and not package_paths:
            details["condition_structure_match"] = False
        return replace(probe, status="pending", basis="The registered path does not establish the expected app scope.",
                       details=details)

    return check


def _fimi_account_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if probe.version != 'secure-preferences-aes128-hmac256-v1':
        return probe
    if (context.input_source_metadata.get('input_role') != 'android'
            or context.inventory.processing.get('external_processing') or context.original_links):
        return replace(probe, status='pending', basis='Verified account parsing requires the registered Android original.',
                       details={**probe.details, 'hold_kind': 'missing_acquisition_context'})
    return _app_scope('android', 'shared_prefs/spstoremanager.xml', structure_requires_package=True)(context, probe)


def _fimi_backup_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if (context.input_source_metadata.get('input_role') != 'ios'
            or context.inventory.processing.get('external_processing') or context.original_links):
        return replace(probe, status='pending', basis='Backup metadata requires a registered iOS original.',
                       details={**probe.details, 'hold_kind': 'missing_acquisition_context'})
    return replace(probe, confirmed_platform='ios')


_FIMI_CACHE_SCOPE = _app_scope("android", _FIMI_INSTALL_CACHE, structure_requires_package=True)
_PARCEL_V2_TAG = b"\x02\0\0\0"
_PARCEL_STRING_LIMIT = 4096
_FIMI_CACHE_LIMIT = 2 * (4 + 2 * _PARCEL_STRING_LIMIT + 4) + 28
_FIMI_APK_PACKAGE_MARKER = ("/" + _ANDROID_PACKAGE + "-").encode("utf-16-le")


def _parcel_string(data: bytes, start: int) -> tuple[str, int]:
    length_end = start + 4
    if length_end > len(data):
        raise ValueError("The Parcel string length is truncated.")
    units = int.from_bytes(data[start:length_end], "little", signed=True)
    end = length_end + 2 * units
    aligned = (end + 5) & ~3
    if not 1 <= units <= _PARCEL_STRING_LIMIT or aligned > len(data) or any(data[end:aligned]):
        raise ValueError("The Parcel string boundary or padding is invalid.")
    value = data[length_end:end].decode("utf-16-le")
    if "\0" in value:
        raise ValueError("The Parcel string contains an embedded NUL.")
    return value, aligned


def _fimi_cache_signature(prefix: bytes) -> bool:
    return prefix.startswith(_PARCEL_V2_TAG) and _FIMI_APK_PACKAGE_MARKER in prefix


def _fimi_cache_probe(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_FIMI_CACHE_LIMIT + 1)
    if len(sample) > _FIMI_CACHE_LIMIT or not _fimi_cache_signature(sample):
        return FormatProbe(None, None, "unknown", "No bounded FIMI APK dependency cache was found.")
    try:
        apk, offset = _parcel_string(sample, 4)
        parts = apk.split("/")
        package_prefix = _ANDROID_PACKAGE + "-"
        if (len(parts) < 5 or parts[:3] != ["", "data", "app"] or parts[-1] != "base.apk"
                or any(part in ("", ".", "..") for part in parts[3:])
                or not parts[-2].startswith(package_prefix) or parts[-2] == package_prefix):
            raise ValueError("The APK path does not belong to the FIMI Android app.")

        # The final flag selects the cache's optional native library directory.
        end = offset + 16
        if end > len(sample):
            raise ValueError("The fixed cache fields are truncated.")
        directory_state = int.from_bytes(sample[offset + 12:end], "little", signed=True)
        if directory_state == 2:
            _, end = _parcel_string(sample, end)
            end += 8
        elif directory_state not in (0, 1):
            raise ValueError("The native library directory flag is unsupported.")
        if end != len(sample):
            raise ValueError("The cache fields do not end at the file boundary.")
    except ValueError as error:
        return FormatProbe(None, None, "unknown", str(error))

    return FormatProbe("binary", "parcel-v2", "identified",
                       "Parcel v2 fields match the FIMI Android APK dependency cache.",
                       details={"package": _ANDROID_PACKAGE, "native_directory_state": directory_state})


def _fimi_cache_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if context.inventory.processing.get("external_processing") or context.original_links:
        return replace(probe, status="pending", basis="The profile requires the original installation cache.",
                       details={**probe.details, "hold_kind": "missing_acquisition_context"})
    return _FIMI_CACHE_SCOPE(context, probe)


def _aircraft_media(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if not ((context.input_source_metadata.get("input_role") == "aircraft"
             and any(_matches(path, _AIRCRAFT_MEDIA) for path in _source_paths(context)))
            or any(link.get("original_input_role") == "aircraft"
                   and _matches(_fimi_parts(link.get("original_path") or ""), _AIRCRAFT_MEDIA)
                   for link in context.original_links)):
        return replace(probe, status="pending", basis="The registered source does not establish aircraft media acquisition.",
                       details={**probe.details, "hold_kind": "missing_acquisition_context"})

    current = context.inventory.files.get(context.file_id)
    candidates = []
    if current is not None:
        path = PurePosixPath(current.original_path.replace("\\", "/"))
        counterpart = {".mp4": ".lrv", ".lrv": ".mp4", ".jpg": ".thm", ".thm": ".jpg"}.get(path.suffix.casefold())
        if counterpart is not None:
            expected = str(path.with_suffix(counterpart)).casefold()
            candidates = sorted(
                str(file.file_id) for file in context.inventory.files.values()
                if file.file_id != current.file_id and file.parent_id == current.parent_id and file.entry_type == "file"
                and file.original_path.replace("\\", "/").casefold() == expected
            )
    details = {**probe.details, "acquisition_scope": "aircraft_dcim", "preview_candidates": candidates}
    if candidates:
        details["preview_candidate_basis"] = "Same stem and directory in the registered input."
    return replace(probe, details=details)



_FIMI_ANDROID_SDK_LOG = "cache/fimilogger/x8se2022/box/*/*"
_FIMI_IOS_SDK_LOG = "documents/uavx8sdk/flightlog/*/*/*"


def _fimi_protected_signature(kind: str, prefix: bytes) -> bool:
    if kind == "playback":
        return (len(prefix) >= 4 and prefix.startswith(b"\xfd\x00")
                and (length := int.from_bytes(prefix[2:4], "little")) >= 16 and length % 8 == 0)
    if len(prefix) < 3 or not prefix.startswith(b"\xfd"):
        return False
    length = int.from_bytes(prefix[1:3], "little")
    if kind == "setting":
        return length >= 11 and (length - 3) % 8 == 0
    return length in {27, 75, 83, 115}


_FIMI_PROTECTED_SAMPLE_BYTES = 64 * 1024
_FIMI_PROTECTED_SAMPLE_FRAMES = 8
_FIMI_PLAYBACK_MINIMUM_BYTES = {
    b"\x0e\x05": 23,
    b"\x0c\x01": 33,
    b"\x0c\x02": 50,
    b"\x0c\x03": 21,
    b"\x0c\x04": 36,
    b"\x0c\x06": 36,
    b"\x0b\x02": 28,
    b"\x0b\x12": 21,
}
_FIMI_PLAYBACK_FIXED_MESSAGES = frozenset({b"\x0e\x05", b"\x0b\x12"})
_FIMI_PROTECTED_VERSIONS = {"android": "fd-block-v44", "ios": "fd-block-ios-1"}
_FIMI_SETTINGS_KEYS = {
    "android": ("data.gpsTimestamp", "startupTime", "time"),
    "ios": ("gpsTimestamp", "startupTime"),
}


def _fimi_protected_playback_shape(frame: bytes) -> bool:
    message = frame[24:26]
    minimum = _FIMI_PLAYBACK_MINIMUM_BYTES.get(message)
    body_length = len(frame) - 8
    return (minimum is not None and body_length >= minimum
            and (message not in _FIMI_PLAYBACK_FIXED_MESSAGES or body_length == minimum))


class _FimiSampleLimitReached(Exception):
    pass


class _FimiSampleReader:
    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.limited = size > _FIMI_PROTECTED_SAMPLE_BYTES
        self.bytes_read = 0
        self.short_read = False

    def read(self, size: int) -> bytes:
        if self.limited and self.bytes_read + size > _FIMI_PROTECTED_SAMPLE_BYTES:
            raise _FimiSampleLimitReached
        data = self.stream.read(size)
        self.bytes_read += len(data)
        self.short_read = len(data) != size
        return data


# FD constants used only for bounded format checks.
_FIMI_PROBE_RECORDER_KEY = bytes.fromhex("b3a4f6e234212911")
_FIMI_PROBE_LOGGER_KEY = bytes.fromhex("b1a9c63234914957")
_FIMI_PROBE_FC_LENGTHS = {b"\x0a\x30": 77, b"\x0a\x31": 64, b"\x0a\x32": 104}


class _FimiProtectedProbeError(ValueError):
    def __init__(self, index: int, offset: int):
        self.record_index = index
        self.offset = offset
        super().__init__("A sampled FD record failed validation.")


def _fimi_probe_reject_constant(_value):
    raise ValueError("A non-JSON constant was found.")


def _fimi_probe_payload(kind: str, payload: bytes) -> bool:
    if kind == "playback":
        return (len(payload) >= 18 and payload[0] == 0xFE
                and (payload[16:18] != b"\x0e\x05" or len(payload) == 23))
    if kind == "setting":
        try:
            value = json.loads(payload.decode("utf-8-sig"), parse_constant=_fimi_probe_reject_constant)
        except (ValueError, RecursionError):
            return False
        return isinstance(value, dict)
    if kind == "fc":
        return _FIMI_PROBE_FC_LENGTHS.get(payload[:2]) == len(payload)
    if kind == "ar1002":
        return payload[:2] == b"\xff\x5a" and len(payload) == 52
    return payload[:2] == b"\x0e\x05" and len(payload) == 19


def _fimi_protected_records(sample: _FimiSampleReader, kind: str):
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    playback = kind == "playback"
    key = _FIMI_PROBE_RECORDER_KEY if playback else _FIMI_PROBE_LOGGER_KEY
    cipher = Cipher(TripleDES(key * 3), modes.ECB())
    length_start = 2 if playback else 1
    prefix_size = length_start + 2
    header_size = 8 if playback else 3
    offset = 0
    for index in range(_FIMI_PROTECTED_SAMPLE_FRAMES):
        prefix = sample.read(prefix_size)
        if not prefix:
            return
        if len(prefix) != prefix_size:
            raise _FimiProtectedProbeError(index, offset)
        length = int.from_bytes(prefix[length_start:], "little")
        terminal = playback and prefix[:2] == b"\xfd\x01"
        if (prefix[0] != 0xFD or (playback and prefix[:2] not in {b"\xfd\x00", b"\xfd\x01"})
                or (length != 12 if terminal else length < header_size)):
            raise _FimiProtectedProbeError(index, offset)
        tail = sample.read(length - prefix_size)
        if len(tail) != length - prefix_size:
            raise _FimiProtectedProbeError(index, offset)
        if terminal:
            if sample.read(1):
                raise _FimiProtectedProbeError(index, offset)
            return
        original = prefix + tail
        encrypted = original[header_size:]
        try:
            if len(encrypted) < 8 or len(encrypted) % 8:
                raise ValueError("Invalid FD block length.")
            decryptor = cipher.decryptor()
            unpadder = PKCS7(64).unpadder()
            padded = decryptor.update(encrypted) + decryptor.finalize()
            payload = unpadder.update(padded) + unpadder.finalize()
            padder = PKCS7(64).padder()
            padded = padder.update(payload) + padder.finalize()
            encryptor = cipher.encryptor()
            if encryptor.update(padded) + encryptor.finalize() != encrypted:
                raise ValueError("The FD ciphertext round trip differs.")
            if not _fimi_probe_payload(kind, payload):
                raise ValueError("The sampled FD payload has an unsupported shape.")
        except ValueError as error:
            raise _FimiProtectedProbeError(index, offset) from error
        decoded_length = (header_size + len(payload)).to_bytes(2, "little")
        decoded = original[:length_start] + decoded_length + original[prefix_size:header_size] + payload
        yield offset, length, decoded
        offset += length


def _fimi_protected_log_probe(platform: str, kind: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    """Verify the wire format; the catalog checks the acquisition independently."""
    version = _FIMI_PROTECTED_VERSIONS[platform]
    if kind not in {"playback", "relay", "fc", "setting", "ar1002"} or (kind == "ar1002" and platform != "ios"):
        raise ValueError(f"Unsupported protected FIMI log probe: {kind}")
    check_settings = settings_probe(*_FIMI_SETTINGS_KEYS[platform]) if kind == "setting" else None

    def probe(stream: BinaryIO, path: Path) -> FormatProbe:
        size = stream.seek(0, 2)
        stream.seek(0)
        if stream.read(1) != b"\xfd":
            basis = "The mobile log is empty." if not size else "No outer FD record was found."
            return FormatProbe(None, None, "unknown", basis, details={"condition_structure_match": False})
        stream.seek(0)
        sample = _FimiSampleReader(stream, size)
        verified = []
        stop = None
        failure = None
        try:
            for offset, length, decoded in _fimi_protected_records(sample, kind):
                if kind == "playback" and not _fimi_protected_playback_shape(decoded):
                    continue
                if check_settings is not None:
                    settings = check_settings(BytesIO(decoded), path)
                    if settings.status != "identified":
                        continue
                verified.append({"offset": offset, "length": length})
        except _FimiSampleLimitReached:
            stop = "byte_limit"
        except _FimiProtectedProbeError as error:
            stop = "truncated_record" if sample.short_read else "record_not_verified"
            failure = {"record_index": error.record_index, "offset": error.offset}
        except ImportError:
            return FormatProbe("binary", None, "pending", "The protected mobile log decoder is unavailable.",
                               details={"hold_kind": "protected_decoder_unavailable",
                                        "condition_structure_match": False})

        details = {
            "condition_structure_match": bool(verified),
            "checked_until": sample.bytes_read,
            "sample_limited": stop == "byte_limit" or (stop is None and sample.bytes_read < size),
            "verified_record_ranges": verified,
        }
        if failure is not None:
            details["unverified_record"] = {**failure, "reason": stop}
            if stop == "truncated_record":
                return FormatProbe("binary", None, "invalid", "An outer FD record is truncated.", details=details)
            return FormatProbe(None, None, "unknown", "A sampled FD record failed protected validation.",
                               details=details)
        if verified:
            details.update(native_log_kind=kind, protection_state="confirmed")
            return FormatProbe("binary", version, "identified",
                               "Sampled protected records decode to a supported message layout.", details=details)
        return FormatProbe(None, None, "unknown", "No supported protected message was verified.", details=details)

    return probe


def _fimi_protected_additional_probe(platform: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    kinds = ("fc", "relay", "ar1002") if platform == "ios" else ("fc", "relay")
    probes = {f".{kind}": _fimi_protected_log_probe(platform, kind) for kind in kinds}

    def probe(stream: BinaryIO, path: Path) -> FormatProbe:
        check = probes.get(path.suffix.casefold())
        if check is None:
            return FormatProbe(None, None, "unknown", "No supported additional log type was specified.",
                               details={"condition_structure_match": False})
        return check(stream, path)

    return probe


def _fimi_protected_scope(platform: str, paths: tuple[str, ...]):
    app_scope = _app_scope(platform, *paths, structure_requires_package=True)

    def check(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        original = (context.input_source_metadata.get("input_role") == platform
                    and not context.inventory.processing.get("external_processing")
                    and context.file_id not in context.inventory.original_links)
        original_kind = PurePosixPath(context.original_path.replace("\\", "/")).suffix.casefold()
        if not original or original_kind != "." + probe.details["native_log_kind"]:
            return replace(probe, status="pending",
                           basis="The registered file and acquisition do not establish an original FIMI log of this type.",
                           details={**probe.details, "hold_kind": "missing_acquisition_context",
                                    "condition_structure_match": False})
        return app_scope(context, probe)

    return check


def _fimi_profile(name: str, format_version: str | None = None) -> CatalogProfile:
    return CatalogProfile(
        f"fimi.x8_se_2022_v2.{name}", "1", format_version, aircraft_model="X8 SE 2022 V2", manufacturer="FIMI",
        content_copy_safe=name.split('.')[-1] in {
            'playback', 'playback_encrypted', 'additional_log', 'additional_log_encrypted',
            'setting', 'setting_json', 'setting_encrypted',
        },
    )


_FIMI_BOX_INTEGRITY_FORMAT = FormatRule(
    "aa-sum16-frames", 0, b"\xaa", search_start_bytes=16384,
    frames=FrameLayout(
        VersionField(1, 2, "little"), 13,
        markers=(BytePattern(0, b"\xaa"), BytePattern(4, b"\x02\x00\x00")),
        checksum=(2, "little"),
    ),
)
_FIMI_PLAYBACK_INTEGRITY_FORMAT = FormatRule(
    "fd-terminated-envelope", 0, b"\xfd\x00",
    frames=FrameLayout(
        VersionField(2, 2, "little"), 16,
        markers=(BytePattern(0, b"\xfd\x00"),), size_divisor=8,
        terminal=FrameTerminal(BytePattern(0, b"\xfd\x01"), 12),
    ),
)
_FIMI_SDK_INTEGRITY_FORMAT = FormatRule(
    "fd-compact-envelope", 0, b"\xfd\x03", signature_mask=b"\xff\x07",
    frames=FrameLayout(
        VersionField(1, 2, "little"), 11,
        markers=(BytePattern(0, b"\xfd\x03", b"\xff\x07"),), size_divisor=8, size_remainder=3,
    ),
)


def _fimi_protected_artifacts() -> tuple[Artifact, ...]:
    profile_names = {
        "playback": "playback_encrypted",
        "setting": "setting_encrypted",
        "additional": "additional_log_encrypted",
    }
    rules = (
        ("FIM13", "android", "playback", (_ANDROID_PLAYBACK,), ("*.playback",)),
        ("FIM14", "android", "setting", (_ANDROID_SETTINGS,), ("*.setting",)),
        ("FIM15", "android", "additional", (_FIMI_ANDROID_SDK_LOG + ".relay", _FIMI_ANDROID_SDK_LOG + ".fc"), ("*.relay", "*.fc")),
        ("FIM16", "ios", "playback", (_IOS_PLAYBACK,), ("*.playback",)),
        ("FIM17", "ios", "setting", (_IOS_SETTINGS,), ("*.setting",)),
        ("FIM18", "ios", "additional", tuple(_FIMI_IOS_SDK_LOG + suffix for suffix in (".relay", ".fc", ".ar1002")), ("*.relay", "*.fc", "*.ar1002")),
    )
    return tuple(
        Artifact(
            artifact, paths=paths, names=names, kind="binary", formats=(),
            version="2" if artifact == "FIM18" else "1",
            redetect_versions=("1",) if artifact == "FIM18" else (),
            check=_fimi_protected_additional_probe(platform) if kind == "additional" else _fimi_protected_log_probe(platform, kind),
            signature=partial(_fimi_protected_signature, kind),
            context_check=_fimi_protected_scope(platform, paths), platform_hints=(platform,),
            profiles=(_fimi_profile(f"{platform}.{profile_names[kind]}", _FIMI_PROTECTED_VERSIONS[platform]),),
            integrity_formats=(_FIMI_PLAYBACK_INTEGRITY_FORMAT if kind == "playback" else _FIMI_SDK_INTEGRITY_FORMAT,),
        )
        for artifact, platform, kind, paths, names in rules
    )


_FIMI_ARTIFACTS = (
    Artifact(
        "FIM01", paths=("blackbox/*.box",), names=("*.box",), kind="binary",
        check=probe_box, signature=has_box_signature, extended_signature=True, version="3",
        integrity_formats=(_FIMI_BOX_INTEGRITY_FORMAT,),
        profiles=(_fimi_profile("aircraft.blackbox"),),
    ),
    Artifact(
        "FIM02", paths=(_ANDROID_PLAYBACK,), names=("*.playback",), kind="binary", check=probe_playback,
        signature=lambda prefix: prefix.startswith((b"\xfd\x00", b"\xfd\x01")),
        requirements=_PROCESSING, context_check=_app_scope("android", _ANDROID_PLAYBACK),
        note="The sampled FE layout does not establish full FIMILink CRC validation.",
        profiles=(
            _fimi_profile("android.playback"),
            _fimi_profile("android.playback_mapped", "inner-message"),
            _fimi_profile("android.playback_mapped", "retained-header"),
        ),
    ),
    Artifact(
        "FIM03", paths=(_IOS_PLAYBACK,), names=("*.playback",), kind="binary", check=probe_playback,
        signature=lambda prefix: prefix.startswith((b"\xfd\x00", b"\xfd\x01")),
        requirements=_PROCESSING, context_check=_app_scope("ios", _IOS_PLAYBACK),
        note="The iOS elapsed time is signed. Full FIMILink CRC validation is unspecified.",
        profiles=(
            _fimi_profile("ios.playback"),
            _fimi_profile("ios.playback_mapped", "inner-message"),
            _fimi_profile("ios.playback_mapped", "retained-header"),
        ),
    ),
    Artifact(
        "FIM04", paths=(_ANDROID_SETTINGS,), names=("*.setting",), kind="json",
        evidence={"key_groups": [["data.gpsTimestamp", "startupTime", "time"]]},
        check=settings_probe("data.gpsTimestamp", "startupTime", "time"), signature=json_signature,
        requirements=_PROCESSING, context_check=_app_scope("android", _ANDROID_SETTINGS),
        note="The key paths are specified. Their value types need separate confirmation.",
        profiles=(
            _fimi_profile("android.setting", "fd-json"),
            _fimi_profile("android.setting_json", "plain-json"),
        ),
    ),
    Artifact(
        "FIM05", paths=(_IOS_SETTINGS,), names=("*.setting",), kind="json",
        evidence={"key_groups": [["gpsTimestamp", "startupTime"]]},
        check=settings_probe("gpsTimestamp", "startupTime"), signature=json_signature,
        requirements=_PROCESSING, context_check=_app_scope("ios", _IOS_SETTINGS),
        profiles=(
            _fimi_profile("ios.setting", "fd-json"),
            _fimi_profile("ios.setting_json", "plain-json"),
        ),
    ),
    Artifact(
        "FIM06",
        paths=("shared_prefs/spstoremanager.xml", f"{_ANDROID_PACKAGE}/shared_prefs/*.xml",
               f"*_{_ANDROID_PACKAGE}/shared_prefs/*.xml"),
        names=("spstoremanager.xml",), kind="xml",
        check=probe_account,
        signature=has_account_signature,
        note="External entries need original links; native SecurePreferences require verified HMACs and known logical-key hashes.",
        version="3", redetect_versions=("1", "2"), context_check=_fimi_account_context,
        profiles=(_fimi_profile("android.account"),
                  _fimi_profile("android.account_secure", "secure-preferences-aes128-hmac256-v1")),
    ),
    Artifact(
        "FIM07", paths=_IOS_PREFERENCES, names=("setting.plist", "userinfo.plist"), kind="plist",
        evidence={"key_groups": [["set-device-sn"], ["lastEmail"]]},
        check=probe_account_plist, context_check=_app_scope("ios", *_IOS_PREFERENCES),
        profiles=(_fimi_profile("ios.preferences"),),
    ),
    Artifact(
        "FIM08", paths=(_AIRCRAFT_MEDIA,), names=("*.mp4", "*.jpg", "*.lrv", "*.thm"), kind="media",
        evidence={"formats": ["jpeg", "mp4"]}, check=probe_image_or_video, context_check=_aircraft_media,
        note="Media format and acquisition role do not identify the device model.",
        profiles=(_fimi_profile("aircraft.sd_media"),),
    ),
    Artifact(
        "FIM09", paths=(_ANDROID_THUMBNAILS,), names=("*.jpg",), kind="media", evidence={"formats": ["jpeg"]},
        check=probe_jpeg, context_check=_app_scope("android", _ANDROID_THUMBNAILS),
        profiles=(_fimi_profile("android.thumbnail"),),
    ),
    Artifact(
        "FIM10", paths=(_IOS_MEDIA,), names=("media-v1.0.0-db.realm",), kind="realm",
        check=probe_realm, signature=has_realm_signature,
        context_check=_app_scope("ios", _IOS_MEDIA, structure_requires_package=True),
        note="Preserve the Realm file reference and format evidence. The specification selects no object fields.",
        version="2",
    ),
    Artifact(
        "FIM11", paths=_ADDITIONAL_PATHS, names=("*.fc", "*.relay", "*.ar1002"), kind="binary",
        check=probe_additional_log, signature=lambda prefix: prefix.startswith(b"\xfd"),
        requirements=_PROCESSING, context_check=_app_scope("ios", *_ADDITIONAL_PATHS),
        note="Relay and AR1002 have known body lengths. FC length, full FIMILink CRC and relay's final field are unspecified.",
        profiles=(_fimi_profile("ios.additional_log"),),
    ),
    *_fimi_protected_artifacts(),
    Artifact(
        "FIM19", paths=(f"{_ANDROID_PACKAGE}/{_FIMI_INSTALL_CACHE}",), names=("dso_deps",), kind="binary",
        signature=_fimi_cache_signature, check=_fimi_cache_probe, context_check=_fimi_cache_context,
        extended_signature=True, profiles=(_fimi_profile("android.installation_cache", "parcel-v2"),),
    ),
    Artifact(
        "FIM20", names=("info.plist",), kind="plist", check=probe_fimi_backup_info,
        context_check=_fimi_backup_context,
        profiles=(_fimi_profile('ios.backup_info', 'itunes-fimi-backup-info-v1'),),
    ),
)


_USER_STRUCTURE_FIELDS = {
    "json": ("keys", "key_groups"),
    "xml": ("keys", "key_groups"),
    "plist": ("keys", "key_groups"),
    "csv": ("columns", "column_groups"),
    "sqlite": ("tables", "tables"),
    "text": ("markers", "marker_groups"),
    "binary": ("frames", "frames"),
}


_USER_COMMON_FORMATS = frozenset({"json", "xml", "plist", "csv", "sqlite", "zip", "gzip", "tar", "img", "xz"})
_USER_DELAYABLE_SIGNATURES = frozenset({"json", "xml", "plist", "csv"})


def _strings(values: str | Sequence[str], field_name: str) -> tuple[str, ...]:
    if isinstance(values, str):
        values = (values,)
    if not isinstance(values, Sequence) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"{field_name!r} must be a string or a list of nonempty strings.")
    return tuple(values)


def _user_artifact(
    id: str, *, format: str, profile: str | None = None,
    paths: str | Sequence[str] = (), names: str | Sequence[str] = (),
    keys: str | Sequence[str] | None = None, columns: str | Sequence[str] | None = None,
    tables: Mapping[str, str | Sequence[str]] | None = None, markers: str | Sequence[str] | None = None,
    frames: Sequence[dict] | None = None, version_key: str | None = None, format_version: str | None = None,
    profile_version: str = "1", rule_version: str = "1", redetect_versions: Sequence[str] = (),
    aircraft_model: str | None = None, manufacturer: str | None = None,
    companions: Sequence[dict] = (),
    signature: bytes | Callable[[bytes], bool] | None = None,
    formats: str | Sequence[str] = (), signature_may_occur_later: bool = False,
    check: Callable[[BinaryIO, Path], FormatProbe] | None = None,
    context_check: Callable[[DetectionContext, FormatProbe], FormatProbe] | None = None,
    context_check_on_unknown: bool = False,
) -> Artifact:
    """Translate a rule dictionary into the same definition used by built-in rules."""
    for field_name, value in (("id", id), ("format", format), ("rule_version", rule_version),
                              ("profile_version", profile_version), ("profile", profile),
                              ("format_version", format_version), ("version_key", version_key)):
        if value is None and field_name in {"profile", "format_version", "version_key"}:
            continue
        if not isinstance(value, str) or not value or value.strip() != value:
            raise ValueError(f"{field_name!r} must be a nonempty string without surrounding spaces.")

    for field_name, callback in (("check", check), ("context_check", context_check)):
        if callback is not None and not callable(callback):
            raise ValueError(f"{field_name!r} must be a function.")

    for field_name, value in (("context_check_on_unknown", context_check_on_unknown),
                              ("signature_may_occur_later", signature_may_occur_later)):
        if type(value) is not bool:
            raise ValueError(f"{field_name!r} must be a boolean.")
    if context_check_on_unknown and context_check is None:
        raise ValueError("'context_check_on_unknown' requires a 'context_check'.")

    kind = format.casefold()
    if version_key is not None and (
        kind not in {"json", "plist"} or check is not None or format_version is None
        or any(not part.strip() for part in version_key.split("."))
    ):
        raise ValueError("'version_key' must be a nonempty dotted key with 'format_version' for declarative JSON/plist.")
    if format_version is not None and version_key is None and check is None:
        raise ValueError("Use 'version_key' or a custom 'check' to verify 'format_version'.")
    field_name, evidence_key = _USER_STRUCTURE_FIELDS.get(kind, (None, None))
    fields = {"keys": keys, "columns": columns, "tables": tables, "markers": markers, "frames": frames}
    unexpected = [name for name, value in fields.items() if value is not None and name != field_name]
    if unexpected:
        raise ValueError(f"Format {format!r} does not use {unexpected[0]!r}.")
    criteria = fields.get(field_name)
    if criteria is not None and check is not None:
        raise ValueError(f"Use {field_name!r} or a custom 'check' for structure, without combining them.")
    if not criteria and check is None:
        required = f"a nonempty {field_name!r} field or a custom 'check'" if field_name else "a custom 'check'"
        raise ValueError(f"Format {format!r} requires {required} to verify file content.")

    evidence = {}
    if criteria and field_name == "tables":
        if not isinstance(criteria, Mapping):
            raise ValueError("'tables' must map table names to required columns.")
        evidence[evidence_key] = {table: _strings(names, "table columns") for table, names in criteria.items()}
        if any(not isinstance(table, str) or not table.strip() or not names
               for table, names in evidence[evidence_key].items()):
            raise ValueError("Each table must have a name and at least one required column.")
    elif criteria and field_name == "frames":
        evidence[evidence_key] = tuple(criteria)
        for frame in evidence[evidence_key]:
            if not isinstance(frame, Mapping):
                raise ValueError("Each frame must be a dictionary.")
            magic = bytes.fromhex(frame["magic_hex"])
            header, offset, size = (frame[name] for name in ("header_size", "length_offset", "length_size"))
            if (not magic or any(type(value) is not int for value in (header, offset, size))
                    or not (len(magic) <= header and offset >= 0 and 0 < size <= header - offset)):
                raise ValueError("Each frame needs a signature and a length field within its header.")
    elif criteria:
        evidence[evidence_key] = (_strings(criteria, field_name),)
        if kind in {"json", "plist"}:
            evidence["key_scope"] = "root"

    if version_key is not None:
        evidence.update(version_key=version_key, version=format_version)
    if signature_may_occur_later or (criteria and kind in _USER_DELAYABLE_SIGNATURES and signature is None):
        evidence["signature_may_occur_later"] = True
    if isinstance(signature, bytes) and signature:
        signature_prefix = signature

        def match_signature(prefix: bytes) -> bool:
            return prefix.startswith(signature_prefix)

        signature = match_signature
    elif signature is not None and not callable(signature):
        raise ValueError("'signature' must be nonempty bytes or a function.")
    path_patterns, name_patterns = _strings(paths, "paths"), _strings(names, "names")
    registered_formats = _strings(formats, "formats")
    if check is not None:
        if not registered_formats and kind in _USER_COMMON_FORMATS:
            registered_formats = (kind,)
        if not any((signature, path_patterns, name_patterns, registered_formats)):
            raise ValueError("Set 'paths', 'names', 'signature', or 'formats' to find candidates for your custom check.")
        check = partial(_check_user_format, check, kind, format_version)
    if context_check is not None:
        context_check = partial(_check_user_format, context_check, kind, format_version)

    file_rules = tuple(CompanionRule(**({"required": True, "relation_type": "HAS_COMPANION"} | item))
                       for item in companions)
    for item in file_rules:
        if not isinstance(item.suffix, str) or not item.suffix.strip() or any(char in item.suffix for char in "/\\:"):
            raise ValueError("Each companion needs a suffix matching a file in the same directory.")
        if not isinstance(item.role, str) or not item.role.strip() or type(item.required) is not bool:
            raise ValueError("Each companion needs a role and a boolean 'required' value.")
    stale_versions = _strings(redetect_versions, "redetect_versions")
    if rule_version in stale_versions:
        raise ValueError("'redetect_versions' must not include the current 'rule_version'.")
    profiles = () if profile is None else (
        CatalogProfile(profile, profile_version, format_version, aircraft_model, manufacturer, data_format=kind),
    )
    return Artifact(
        id, paths=path_patterns, names=name_patterns, kind=kind, evidence=evidence,
        check=check, signature=signature, formats=registered_formats or None, context_check=context_check,
        context_check_on_unknown=context_check_on_unknown, companions=file_rules,
        profiles=profiles, version=rule_version, redetect_versions=stale_versions,
    )


def _check_user_format(
    check: Callable[..., FormatProbe], kind: str, expected: str | None, *args,
) -> FormatProbe:
    probe = check(*args)
    if probe.format != kind:
        return probe
    if probe.status == "unsupported":
        return replace(probe, details={"condition_structure_match": True, **probe.details})
    if probe.status != "identified" or expected is None or probe.version == expected:
        return probe
    details = {"condition_structure_match": True, **probe.details, "expected_format_version": expected}
    if probe.version is None:
        return replace(probe, status="unknown", basis="The required format version could not be confirmed.", details=details)
    return replace(probe, status="unsupported", basis="The observed file format version is unsupported.", details=details)


@lru_cache(maxsize=1)
def catalog_rules() -> tuple[DetectionRule, ...]:
    """Return all artifact detection rules in their catalog order."""
    artifacts = (*_MOBILE_ARTIFACTS, *_FLIGHT_ARTIFACTS, *_FIMI_ARTIFACTS, *_ATOM2_ARTIFACTS)
    rules = [*(_compile(artifact) for artifact in artifacts), _UBX_NAV_PVT_RULE]
    ids = {rule.key for rule in rules}
    for entry in USER_RULES:
        if not isinstance(entry, dict):
            raise ValueError("Each entry in USER_RULES must be a dictionary.")
        try:
            artifact = _user_artifact(**entry)
            if artifact.id in ids:
                raise ValueError("This rule id is already in use.")
            rule = _compile(artifact)
            rules.append(replace(
                rule, redetect_on_version_change=True,
                signature_may_occur_later=(
                    rule.signature_may_occur_later or artifact.evidence.get("signature_may_occur_later", False)
                ),
            ))
            ids.add(artifact.id)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"USER_RULES entry {entry.get('id', '<missing id>')!r}: {error}") from error
    return tuple(rules)
