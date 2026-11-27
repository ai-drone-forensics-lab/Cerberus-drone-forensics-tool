"""Identify HOVER ULogs from their declared and recorded topic layouts."""

import re
from collections.abc import Callable
from pathlib import Path
from struct import Struct
from typing import BinaryIO

from .models import FormatProbe


_MAGIC = b"ULog\x01\x12\x35"
_HEADER_SIZE = 16
_MESSAGE = Struct("<HB")
_ID = Struct("<H")
_DATA = ord("D")
_MAX_BYTES = 64 * 1024 * 1024
_BLOCK_BYTES = 256 * 1024
_MAX_DEFINITION_BYTES = 1024 * 1024
_SYNC = b"\x2f\x73\x13\x20\x25\x0c\xbb\x12"
_MIN_PAYLOAD = {ord(kind): length for kind, length in (("L", 9), ("C", 11), ("M", 3), ("P", 2), ("Q", 3))}
_NAME = re.compile(rb"[a-zA-Z0-9_/-]+")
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
    if not separator or not _NAME.fullmatch(name) or name in _TYPE_SIZES:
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


def _inspect(stream: BinaryIO, variant: str) -> FormatProbe:
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    header = stream.read(_HEADER_SIZE)
    if len(header) != _HEADER_SIZE or not header.startswith(_MAGIC):
        return FormatProbe(None, None, "unknown", "No complete ULog header was observed.")
    if header[7] != 1:
        return FormatProbe("ulog", None, "unsupported", "The ULog header version is unsupported.")
    if size > _MAX_BYTES:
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
            chunk = stream.read(min(remaining, _BLOCK_BYTES))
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


def hover_ulog_check(variant: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    if variant not in {"ffc", "captain"}:
        raise ValueError("Unsupported HOVER ULog variant.")

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        return _inspect(stream, variant)

    return check
