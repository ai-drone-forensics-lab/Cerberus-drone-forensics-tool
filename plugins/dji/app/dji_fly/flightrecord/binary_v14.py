"""Explicit raw-byte fields for validated DJI Fly v14 record layouts."""

from __future__ import annotations

import math
import struct
from dataclasses import asdict, dataclass
from typing import Any

from .identity import PRODUCT_NAMES
from .prepared_v2 import PreparedFile, PreparedRecord


PARSER_VERSION = "dji_fly.binary_v14.4"
SUPPORTED_OSD_LENGTHS = {67: 70, 158: 85, 182: 84}


@dataclass(frozen=True, slots=True)
class Field:
    path: str
    value: Any
    value_type: str
    payload_offset: int
    byte_length: int
    unit: str | None = None
    presence: str = "present"
    field_status: str = "ok"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ParsedBinaryRecord:
    record: PreparedRecord
    structure: str
    fields: tuple[Field, ...]
    parse_status: str


def _number(data: bytes, name: str, offset: int, fmt: str,
            unit: str | None = None) -> Field:
    value = struct.unpack_from(fmt, data, offset)[0]
    if isinstance(value, float) and not math.isfinite(value):
        return Field(name, None, "number", offset, struct.calcsize(fmt), unit,
                     "present", "invalid")
    return Field(name, value, "number" if isinstance(value, float) else "integer",
                 offset, struct.calcsize(fmt), unit)


def _boolean(data: bytes, name: str, offset: int, mask: int) -> Field:
    return Field(name, bool(data[offset] & mask), "boolean", offset, 1)


def _text(data: bytes, name: str, offset: int, length: int) -> Field:
    value = data[offset:offset + length].split(b"\0", 1)[0].decode("utf-8", "replace")
    return Field(name, value, "string", offset, length)


def _osd(data: bytes) -> tuple[Field, ...]:
    fields = [
        _number(data, "osd.longitude", 0, "<d", "radian"),
        _number(data, "osd.latitude", 8, "<d", "radian"),
        _number(data, "osd.altitude", 16, "<h", "decimeter_takeoff_relative"),
        _number(data, "osd.speed_x", 18, "<h", "decimeter_per_second"),
        _number(data, "osd.speed_y", 20, "<h", "decimeter_per_second"),
        _number(data, "osd.speed_z", 22, "<h", "decimeter_per_second"),
        _number(data, "osd.pitch", 24, "<h", "decidegree"),
        _number(data, "osd.roll", 26, "<h", "decidegree"),
        _number(data, "osd.yaw", 28, "<h", "decidegree"),
        Field("osd.flight_mode", data[30] & 0x7f, "integer", 30, 1),
        _number(data, "osd.app_command", 31, "<B"),
        _boolean(data, "osd.is_motor_up", 32, 0x08),
        Field("osd.voltage_warning", (data[33] & 0x06) >> 1, "integer", 33, 1),
        _boolean(data, "osd.gps_valid", 33, 0x80),
        _boolean(data, "osd.is_compass_error", 34, 0x01),
        Field("osd.gps_level", (data[34] & 0x3c) >> 2, "integer", 34, 1),
        _boolean(data, "osd.is_motor_blocked", 35, 0x08),
        _number(data, "osd.gps_num", 36, "<B"),
        _number(data, "osd.flight_action", 37, "<B"),
        _number(data, "osd.fly_time", 42, "<H", "decisecond"),
    ]
    return tuple(fields)


def _custom(data: bytes) -> tuple[Field, ...]:
    return (_number(data, "custom.update_timestamp", 10, "<q", "unix_millisecond"),)


def _recover(data: bytes) -> tuple[Field, ...]:
    major, minor, patch = data[2:5]
    return (
        _number(data, "recover.product_type", 0, "<B"),
        _number(data, "recover.app_platform", 1, "<B"),
        Field("recover.app_version", f"{major}.{minor}.{patch}", "string", 2, 3),
        _text(data, "recover.aircraft_sn", 5, 16),
        _text(data, "recover.aircraft_name", 21, 32),
    )


def _rc(data: bytes) -> tuple[Field, ...]:
    return tuple(_number(data, f"rc.{name}", offset, "<H")
                 for offset, name in ((0, "aileron"), (2, "elevator"),
                                      (4, "throttle"), (6, "rudder")))


def _rc_display(data: bytes) -> tuple[Field, ...]:
    """Validated NEO/NEO2 v14, 19 bytes: seven-byte prefix then four axes.

    Layout cross-check: olavbolav/dji-flightlog-parser record/rc_display.py.
    1,647 Android/iOS records independently agree with the RC channel range.
    Prefix, dials and buttons remain uninterpreted; their layouts are not
    established by the four stick channels.
    """
    return tuple(_number(data, f'rc.{name}', offset, '<H', 'rc_channel_count')
                 for name,offset in (('aileron',7),('elevator',9),
                                     ('throttle',11),('rudder',13)))


def _component_serial(data: bytes) -> tuple[Field, ...] | None:
    # uint16 component, uint8 byte length including the terminating NUL.
    if len(data) < 4 or data[2] != len(data) - 3:
        return None
    text = data[3:]
    if (text[-1:] != b"\0" or len(text) < 2
            or any(byte < 33 or byte > 126 for byte in text[:-1])):
        return None
    return (_number(data, "component_serial.component_type", 0, "<H"),
            _number(data, "component_serial.serial_length", 2, "<B"),
            _text(data, "component_serial.serial", 3, len(text)))


def parse_record(record: PreparedRecord, *, model: str | None = None) -> ParsedBinaryRecord:
    data = record.payload
    if record.status == 3:
        return ParsedBinaryRecord(record, 'encrypted_missing_key', (), 'missing_key')
    if record.status == 4:
        return ParsedBinaryRecord(record, 'unsupported_record_type', (), 'unsupported_type')
    if record.status != 1:
        return ParsedBinaryRecord(record, "xor_only", (), "preserved")
    if record.record_type == 1 and len(data) in {70, 84, 85}:
        structure, fields = "osd", _osd(data)
    elif record.record_type == 5 and len(data) == 18:
        structure, fields = "custom", _custom(data)
    elif record.record_type == 13 and len(data) == 110:
        structure, fields = "recover", _recover(data)
    elif record.record_type == 4 and len(data) >= 8:
        structure, fields = "rc", _rc(data)
    elif (record.record_type == 62 and len(data) == 19
          and model in {'DJI NEO','DJI NEO 2'}):
        structure, fields = 'rc_display', _rc_display(data)
        if any(not 364 <= field.value <= 1684 for field in fields):
            return ParsedBinaryRecord(record,structure,fields,'invalid_value')
    elif record.record_type == 40:
        fields = _component_serial(data)
        if fields is None:
            return ParsedBinaryRecord(record, "component_serial", (), "unsupported_layout")
        structure = "component_serial"
    elif record.record_type in {11,29,33,62}:
        return ParsedBinaryRecord(record, 'rc_unvalidated_layout', (), 'unsupported_layout')
    else:
        return ParsedBinaryRecord(record, "opaque", (), "preserved")
    if any(field.field_status != "ok" for field in fields):
        return ParsedBinaryRecord(record, structure, fields, "invalid_value")
    return ParsedBinaryRecord(record, structure, fields, "ok")


def parse_file(prepared: PreparedFile) -> tuple[str, tuple[ParsedBinaryRecord, ...]]:
    model = detect_model(prepared)
    product_type = next(record.payload[0] for record in prepared.records
                        if record.record_type == 13 and record.status == 1
                        and len(record.payload) == 110)
    expected_osd = SUPPORTED_OSD_LENGTHS[product_type]
    if any(record.record_type == 1 and record.status == 1 and len(record.payload) != expected_osd
           for record in prepared.records):
        raise ValueError(f"OSD layout is not validated for {model}")
    records = tuple(parse_record(record,model=model) for record in prepared.records)
    return model, records


def detect_model(prepared: PreparedFile) -> str:
    """Preflight Recover identity without interpreting telemetry fields."""
    product_types = {record.payload[0] for record in prepared.records
                     if record.record_type == 13 and record.status == 1
                     and len(record.payload) == 110}
    if len(product_types) != 1:
        raise ValueError(f"FlightRecord has missing or conflicting product identity: {sorted(product_types)}")
    product_type = next(iter(product_types))
    if product_type not in SUPPORTED_OSD_LENGTHS:
        raise ValueError(f"unvalidated DJI product type for raw v14 profile: {product_type}")
    return PRODUCT_NAMES[product_type]
