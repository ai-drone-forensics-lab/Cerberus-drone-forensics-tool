"""Streaming FIMI X8 SE 2022 V2 aircraft black-box records."""

from dataclasses import dataclass
from struct import Struct

from cerberus_engine.parsing.models import ParsedField, ReadRecord


_HEADER = Struct("<BHB3sI")
_MARKER = b"\xaa"
_FIXED_HEADER = b"\x02\x00\x00"
_CHUNK = 64 * 1024
_PAYLOAD_OFFSET = 11
_MIN_FRAME = _PAYLOAD_OFFSET + 2

_TYPE = {
    "b": "int8", "B": "uint8", "h": "int16 LE", "H": "uint16 LE", "I": "uint32 LE",
    "f": "float32 LE", "d": "float64 LE",
}
_SCALARS = {code: Struct("<" + code) for code in _TYPE}
_STATUS = (
    ("ctrl_type", 28, "B", None),
    ("ctrl_type_cand", 29, "B", None),
    ("ctrl_type_c", 30, "B", None),
    ("motor_on", 32, "B", None),
    ("nav_flags", 34, "B", None),
    ("nav_level", 36, "B", None),
    ("takeoff_cap", 39, "b", None),
    ("auto_takeoff_cap", 40, "b", {"aliases": ["latched_code"]}),
    ("FCS-A", 43, "I", None),
    ("FCS-B", 47, "I", None),
    ("FCS-C", 51, "I", None),
    ("FCS-D", 55, "I", None),
    ("in_air", 59, "B", {"codes": {"0": "on_ground", "1": "airborne"}}),
    ("flight_phase", 60, "B", None),
    ("task_mode", 61, "B", None),
    ("emerg_land_flag", 63, "B", None),
    ("landing_type", 64, "B", None),
    ("rth_flag", 65, "B", None),
    ("link_lost", 66, "B", None),
    ("navi_state", 68, "B", None),
    ("vision_mode", 69, "B", None),
    ("ctrl_src", 70, "B", None),
    ("auto_task", 71, "B", None),
    ("task_step", 73, "B", None),
    ("vision_func", 74, "B", None),
    ("ai_vision_on", 124, "B", {"aliases": ["vision_on"]}),
    ("vision_status", 127, "B", None),
    ("trk_status", 128, "B", None),
    ("tgt_x", 135, "f", None),
    ("tgt_y", 139, "f", None),
    ("tick50", 149, "I", {"unit": "tick"}),
    ("home_lat", 153, "d", {"unit": "deg", "coordinate_role": "home_point"}),
    ("home_lon", 161, "d", {"unit": "deg", "coordinate_role": "home_point"}),
    ("home_dist", 169, "f", {"unit": "m"}),
    ("batt_v", 205, "f", {"unit": "V"}),
    ("batt_warn", 210, "B", None),
    ("batt_mv", 213, "h", {"unit": "mV"}),
    ("batt_ma", 215, "h", {"unit": "mA"}),
    ("batt_pct", 219, "B", {"unit": "%"}),
    ("cell1_mv", 221, "h", {"unit": "mV"}),
    ("cell2_mv", 223, "h", {"unit": "mV"}),
    ("cell3_mv", 225, "h", {"unit": "mV"}),
    ("batt_temp_x10", 235, "H", {"unit": "0.1°C"}),
    ("numsv", 241, "B", None),
    ("lon", 243, "d", {"unit": "deg"}),
    ("lat", 251, "d", {"unit": "deg"}),
    ("vel_n", 263, "f", {"unit": "m/s", "axis": "north"}),
    ("vel_e", 267, "f", {"unit": "m/s", "axis": "east"}),
    ("vel_d", 271, "f", {"unit": "m/s", "axis": "down"}),
    ("gps_hacc", 275, "f", {"unit": "m"}),
    ("gps_vacc", 279, "f", {"unit": "m"}),
    ("gps_sacc", 283, "f", {"unit": "m/s"}),
    ("takeoff_phase_bits", 322, "B", {"bit_field": True, "interpretation_status": "unconfirmed"}),
    ("link_ok", 324, "B", None),
    ("link_q", 325, "B", None),
    ("power_con_rate", 328, "B", None),
    ("motor1_rpm", 353, "H", {"unit": "rpm"}),
    ("motor2_rpm", 355, "H", {"unit": "rpm"}),
    ("motor3_rpm", 357, "H", {"unit": "rpm"}),
    ("motor4_rpm", 359, "H", {"unit": "rpm"}),
)
_ATTITUDE = (
    ("baro_alt", 0, "f", {"unit": "m", "reference": "barometric"}),
    ("baro_pa", 4, "f", {"unit": "Pa"}),
    ("stick_roll", 8, "f", None),
    ("stick_pitch", 12, "f", None),
    ("stick_throttle", 16, "f", None),
    ("stick_yaw", 20, "f", None),
    ("rc_signal", 32, "B", {"scale": "0..100"}),
    ("climb_rate", 53, "f", {"unit": "m/s", "axis": "up"}),
    ("vel_body_x", 61, "f", {"unit": "m/s", "axis": "body_forward"}),
    ("vel_body_y", 65, "f", {"unit": "m/s", "axis": "body_lateral"}),
    ("heading_mag", 78, "f", {"unit": "deg", "reference": "magnetic_north"}),
    ("roll", 164, "f", {"unit": "deg"}),
    ("pitch", 168, "f", {"unit": "deg"}),
    ("roll_rate", 192, "f", {"unit": "deg/s", "axis": "body_x"}),
    ("pitch_rate", 216, "f", {"unit": "deg/s", "axis": "body_y"}),
    ("yaw_true", 228, "f", {"unit": "deg", "reference": "true_north"}),
    ("yaw_rate", 240, "f", {"unit": "deg/s", "axis": "body_z"}),
    ("lat", 266, "d", {"unit": "deg", "coordinate_role": "control_frame_position"}),
    ("lat_alt", 274, "d", {"unit": "deg", "coordinate_role": "secondary_control_frame_position"}),
    ("lon", 282, "d", {"unit": "deg", "coordinate_role": "control_frame_position"}),
    ("lon_alt", 290, "d", {"unit": "deg", "coordinate_role": "secondary_control_frame_position"}),
    ("vel_n", 314, "f", {"unit": "m/s", "axis": "north"}),
    ("vel_e", 318, "f", {"unit": "m/s", "axis": "east"}),
    ("baro_alt_b", 327, "f", {"unit": "m", "reference": "barometric"}),
    ("rel_alt", 331, "f", {"unit": "m", "height_ref": "relative", "reference": "takeoff"}),
)
_IMU = (
    ("acc1_x", 5, "f", {"unit": "g", "sensor": "imu1", "axis": "x"}),
    ("acc1_y", 9, "f", {"unit": "g", "sensor": "imu1", "axis": "y"}),
    ("acc1_z", 13, "f", {"unit": "g", "sensor": "imu1", "axis": "z"}),
    ("gyr1_x", 17, "f", {"unit": "rad/s", "sensor": "imu1", "axis": "x"}),
    ("gyr1_y", 21, "f", {"unit": "rad/s", "sensor": "imu1", "axis": "y"}),
    ("gyr1_z", 25, "f", {"unit": "rad/s", "sensor": "imu1", "axis": "z"}),
    ("acc2_x", 29, "f", {"unit": "g", "sensor": "imu2", "axis": "x"}),
    ("acc2_y", 33, "f", {"unit": "g", "sensor": "imu2", "axis": "y"}),
    ("acc2_z", 37, "f", {"unit": "g", "sensor": "imu2", "axis": "z"}),
    ("gyr2_x", 41, "f", {"unit": "rad/s", "sensor": "imu2", "axis": "x"}),
    ("gyr2_y", 45, "f", {"unit": "rad/s", "sensor": "imu2", "axis": "y"}),
    ("gyr2_z", 49, "f", {"unit": "rad/s", "sensor": "imu2", "axis": "z"}),
)
_LAYOUTS = {(0x0A, 431): _STATUS, (0x32, 519): _ATTITUDE, (0x64, 66): _IMU}
_HEADER_ONLY = (0x0A, 533)
_NAV_STANDARD = (0x0A, 431)
_HEADER_FIELDS = (
    ("시작 바이트", 0, "B", None), ("전체 길이 N", 1, "H", None),
    ("종류", 3, "B", None), ("ts", 7, "I", {"unit": "ms", "clock": "fc_boot"}),
)
_LAYOUT_NAMES = {
    (kind, size): f"BOX / 0x{kind:02X} / {size}B"
    for kind, size in (*_LAYOUTS, _HEADER_ONLY)
}
for (_, frame_size), field_specs in _LAYOUTS.items():
    for field_name, field_offset, code, _ in field_specs:
        if _PAYLOAD_OFFSET + field_offset + _SCALARS[code].size > frame_size - 2:
            raise ValueError(f"Field {field_name} exceeds its declared BOX layout")


@dataclass(frozen=True, slots=True)
class Frame:
    offset: int
    kind: int
    raw: bytes

    @property
    def end(self):
        return self.offset + len(self.raw)


def _read_at(cursor, offset, length):
    cursor.seek(offset)
    return cursor.read(length)


def _check_frame(cursor, offset):
    header = _read_at(cursor, offset, _HEADER.size)
    if not header.startswith(_MARKER):
        return None, None
    if len(header) < _HEADER.size:
        if header[4:] == _FIXED_HEADER[:max(0, len(header) - 4)]:
            return None, "box_truncated_header"
        return None, "box_invalid_header"
    _, length, kind, fixed, _ = _HEADER.unpack(header)
    if fixed != _FIXED_HEADER or length < _MIN_FRAME:
        return None, "box_invalid_header"
    if length > cursor.size - offset:
        return None, "box_truncated_frame"
    raw = header + cursor.read_exact(length - _HEADER.size)
    if sum(raw[:-2]) & 0xFFFF != _SCALARS["H"].unpack_from(raw, length - 2)[0]:
        return None, "box_checksum_mismatch"
    return Frame(offset, kind, raw), None


def _candidates(cursor, start):
    while start < cursor.size:
        block = _read_at(cursor, start, _CHUNK)
        offset = block.find(_MARKER)
        while offset >= 0:
            yield start + offset
            offset = block.find(_MARKER, offset + 1)
        start += len(block)


def _loc(offset, length, **context):
    return {"kind": "binary", "byte_offset": offset, "byte_length": length, **context}


def _numeric(buffer, start, name, relative, code, semantics=None, *, payload=False):
    layout = _SCALARS[code]
    raw = buffer[relative:relative + layout.size]
    location = _loc(start + relative, layout.size)
    if payload:
        location["payload_relative_offset"] = relative - _PAYLOAD_OFFSET
    return ParsedField(
        name, layout.unpack(raw)[0], data_type=_TYPE[code], locator=location,
        context={"raw_bytes": raw, "byte_order": "little", "source_semantics": semantics or {}},
    )


def _raw_field(name, raw, offset, *, auxiliary=False):
    return ParsedField(name, raw, data_type="bytes", value_encoding="base64",
                       locator=_loc(offset, len(raw)),
                       context={"snapshot_section": "auxiliary"} if auxiliary else {})


def _issue(code, locator, message, severity="error"):
    return {"code": code, "locator": locator, "message": message, "severity": severity}


def _frame_record(frame, sequence):
    start, raw = frame.offset, frame.raw
    length = len(raw)
    frame_shape = frame.kind, length
    layout = _LAYOUTS.get(frame_shape)
    nav_mismatch = (frame_shape == _NAV_STANDARD
                    and (raw[_PAYLOAD_OFFSET + 7], raw[_PAYLOAD_OFFSET + 147]) != (0x43, 0xF0))
    if nav_mismatch:
        layout = None
    header_only = frame_shape == _HEADER_ONLY
    row = _LAYOUT_NAMES.get(frame_shape)
    if row is None:
        row = f"BOX / 0x{frame.kind:02X} / {length}B"
    location = _loc(start, length, payload_offset=start + _PAYLOAD_OFFSET)
    fields = [_numeric(raw, start, *spec) for spec in _HEADER_FIELDS]
    fields.extend((
        _raw_field("헤더 고정값", raw[4:7], start + 4),
        _numeric(raw, start, "체크섬 저장값", length - 2, "H"),
    ))
    status = "ok"
    issues = ()
    if layout is None:
        fields.append(_raw_field("raw_payload", raw[_PAYLOAD_OFFSET:-2], start + _PAYLOAD_OFFSET, auxiliary=True))
        if not header_only:
            status = "unsupported"
            code = "box_navigation_signature_mismatch" if nav_mismatch else "box_unsupported_layout"
            issues = (_issue(code, location, "BOX payload layout is not decoded.", "warning"),)
    else:
        if layout is _IMU:
            fields.append(_raw_field("imu_uninterpreted_prefix", raw[_PAYLOAD_OFFSET:_PAYLOAD_OFFSET + 5],
                                     start + _PAYLOAD_OFFSET, auxiliary=True))
        fields.extend(_numeric(raw, start, name, _PAYLOAD_OFFSET + relative, code, semantics, payload=True)
                      for name, relative, code, semantics in layout)
    return ReadRecord(
        tuple(fields), location, sequence,
        record_kind="state_sample" if layout is not None or header_only else "box_frame",
        context={"structure": {"record_structure": row, "frame_type": frame.kind, "frame_length": length,
                               "checksum_status": "verified",
                               **({"payload_layout": "header_only"} if header_only else {})},
                 "parse_status": status, "parse_errors": issues},
    )


def _gap_records(cursor, start, end, sequence, reason, candidate=None):
    leading = reason == "box_leading_bytes"
    messages = {
        "box_leading_bytes": "Bytes before the first validated BOX frame.",
        "box_unverified_bytes": "Bytes outside verified BOX frame boundaries.",
        "box_invalid_header": "A BOX candidate header is invalid.",
        "box_truncated_header": "A BOX candidate header is incomplete.",
        "box_truncated_frame": "A BOX candidate extends beyond the file.",
        "box_checksum_mismatch": "A BOX candidate failed checksum validation.",
        "box_unconfirmed_boundary": "A checksummed BOX candidate lacks a consistent adjacent boundary.",
    }
    while start < end:
        raw = _read_at(cursor, start, min(_CHUNK, end - start))
        location = _loc(start, len(raw))
        structure = {"record_structure": "BOX / 원시 구간", "boundary_status": reason}
        if candidate is not None:
            structure["candidate_offset"] = candidate
        issues = () if leading else (_issue(reason, location, messages[reason]),)
        yield ReadRecord(
            (_raw_field("raw_segment", raw, start, auxiliary=True),), location, sequence,
            record_kind="box_raw_segment",
            context={"structure": structure, "parse_status": "ok" if leading else "error",
                     "parse_errors": issues},
        )
        start += len(raw)
        sequence += 1


def _unresolved_records(cursor, start, end, sequence, reason, candidate):
    """Separate failure types at a failed frame's declared next boundary."""
    while start < end:
        span_end = end
        following_error = None
        if reason == "box_checksum_mismatch" and candidate == start:
            _, length, *_ = _HEADER.unpack(_read_at(cursor, start, _HEADER.size))
            next_offset = start + length
            if next_offset < end:
                _, rejected = _check_frame(cursor, next_offset)
                if rejected in {"box_truncated_header", "box_truncated_frame", "box_checksum_mismatch"}:
                    span_end, following_error = next_offset, rejected
        for item in _gap_records(cursor, start, span_end, sequence, reason, candidate):
            yield item
            sequence += 1
        start = candidate = span_end
        reason = following_error


def decode_blackbox(input):
    """Keep undecoded spans as their own records and resume only at supported boundaries."""
    with input.open() as cursor:
        position = sequence = 0
        seen_frame = False
        while position < cursor.size:
            frame, error = _check_frame(cursor, position)
            if frame is None:
                if not seen_frame and error == "box_invalid_header":
                    error = None
                reason = error or ("box_unverified_bytes" if seen_frame else "box_leading_bytes")
                error_offset = position if error else None
                for candidate in _candidates(cursor, position + 1):
                    frame, rejected = _check_frame(cursor, candidate)
                    if frame is None:
                        if rejected and (error_offset is None or reason == "box_invalid_header"):
                            # An incidental AA in the preamble does not establish a frame.
                            if seen_frame or rejected != "box_invalid_header":
                                reason, error_offset = rejected, candidate
                        continue
                    if seen_frame or error_offset is not None:
                        adjacent, _ = _check_frame(cursor, frame.end) if frame.end < cursor.size else (None, None)
                        if frame.end != cursor.size and adjacent is None:
                            if error_offset is None:
                                reason, error_offset = "box_unconfirmed_boundary", candidate
                            frame = None
                            continue
                    break
                end = cursor.size if frame is None else frame.offset
                if error_offset is not None and error_offset > position:
                    prefix_reason = "box_unverified_bytes" if seen_frame else "box_leading_bytes"
                    for item in _gap_records(cursor, position, error_offset, sequence, prefix_reason):
                        yield item
                        sequence += 1
                    position = error_offset
                if frame is None and reason == "box_leading_bytes":
                    reason = "box_unverified_bytes"
                for item in _unresolved_records(cursor, position, end, sequence, reason, error_offset):
                    yield item
                    sequence += 1
            if frame is None:
                return
            yield _frame_record(frame, sequence)
            seen_frame = True
            sequence += 1
            position = frame.end
