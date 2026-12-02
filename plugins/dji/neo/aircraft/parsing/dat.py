"""Streaming DJI Log v3 frame reader and NEO DAT source-field parser."""

from __future__ import annotations

import math
import hashlib
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator, Sequence

from plugins.dji._shared.errors import ParseError
from plugins.dji.models import EvidenceFileRef

from ..records import AircraftField, AircraftIssue, AircraftRecord, record_id, sha256_file


HEADER_SIZE = 0x100
MIN_FRAME_SIZE = 12
ZERO_PADDING_SIZE = 256
MAX_FRAME_SIZE = 65535
_EDGE_WINDOW_SIZE = MAX_FRAME_SIZE * 2
_SEGMENT_NAME = re.compile(r"^FLY-(\d+)-(\d+)\.DAT$", re.IGNORECASE)
_DECLARATION = re.compile(r"^Op\.(\w+)\t([A-Za-z_][A-Za-z_0-9]*) 0$")
_API_COMMAND = re.compile(rb"\[L-API\]get basic_cmd:cmd ([0-9]+) index ([0-9]+)\b")
_PRIMITIVES = {
    "int8_t": (1, "b"), "uint8_t": (1, "B"),
    "int16_t": (2, "h"), "uint16_t": (2, "H"),
    "int32_t": (4, "i"), "uint32_t": (4, "I"),
    "int64_t": (8, "q"), "uint64_t": (8, "Q"),
    "float": (4, "f"), "double": (8, "d"),
}

# type -> (self-described dataset name, exact payload length, selected leaves)
# Each leaf is (source name, self-described primitive, expected offset).
_SELECTED = {
    1000: ("mr_controller", 64, (
        ("ctrl_tick", "uint32_t", 0), ("ctrl_mode", "uint8_t", 20),
    )),
    13: ("osd_home_data", 96, (
        ("longtitude", "double", 0), ("latitude", "double", 8),
    )),
    20559: ("tz_dronectrl_info_record_data", 99, (
        ("on_ground", "uint8_t", 28),
    )),
    20560: ("tz_fs_input_record_data", 39, (
        ("drone_on_ground", "uint8_t", 29),
    )),

    12: ("osd_general_data", 84, (
        ("longtitude", "double", 0), ("latitude", "double", 8),
        ("relative_height", "int16_t", 16),
        ("vgx", "int16_t", 18), ("vgy", "int16_t", 20),
        ("vgz", "int16_t", 22),
        ("pitch", "int16_t", 24), ("roll", "int16_t", 26),
        ("yaw", "int16_t", 28), ("mode1", "uint8_t", 30),
    )),
    2104: ("gnss_general_data_0", 76, (
        ("utc_date_0", "uint32_t", 0), ("utc_time_0", "uint32_t", 4),
        ("height_0", "int32_t", 16), ("total_svs_num_0", "uint16_t", 56),
        ("timestamp_0", "uint32_t", 72),
    )),
    1125: ("fmu_fly_core", 119, (
        ("motor_state", "uint8_t", 22), ("flight_state", "uint8_t", 23),
        ("rc_input_roll", "float", 24), ("rc_input_pitch", "float", 28),
        ("rc_input_thr", "float", 32), ("rc_input_yaw", "float", 36),
    )),
    49000: ("fmu_fly_extend", 402, (("in_air_time", "float", 338),)),
}


@dataclass(frozen=True, slots=True)
class SegmentFragment:
    offset: int
    length: int
    record_type: int
    frame_length: int
    continuation_key: str


def _crc_table() -> tuple[int, ...]:
    result = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ (0x8408 if value & 1 else 0)
        result.append(value)
    return tuple(result)


_CRC_TABLE = _crc_table()


def crc16(data: bytes) -> int:
    crc = 0x3692
    for byte in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ byte) & 0xFF]
    return crc


def _valid_frame_length(data: bytes, offset: int) -> int | None:
    if offset + MIN_FRAME_SIZE > len(data) or data[offset] != 0x55:
        return None
    length = int.from_bytes(data[offset + 1:offset + 3], "little")
    if not MIN_FRAME_SIZE <= length <= MAX_FRAME_SIZE or offset + length > len(data):
        return None
    frame = data[offset:offset + length]
    return length if crc16(frame[:-2]) == int.from_bytes(frame[-2:], "little") else None


def joined_segment_fragments(left: EvidenceFileRef, right: EvidenceFileRef
                             ) -> tuple[SegmentFragment, SegmentFragment] | None:
    """Identify one unsupported frame split across consecutive DAT files.

    Each source file retains its own fragment record. A selected telemetry or
    schema frame is never silently discarded; it remains an explicit parse
    error until a cross-file decoded-record contract is available.
    """

    left_name = Path(left.logical_name or left.path.name).name
    right_name = Path(right.logical_name or right.path.name).name
    left_match = _SEGMENT_NAME.fullmatch(left_name)
    right_match = _SEGMENT_NAME.fullmatch(right_name)
    if (left_match is None or right_match is None
            or left_match.group(1) != right_match.group(1)
            or int(right_match.group(2)) != int(left_match.group(2)) + 1):
        return None
    left_size = left.path.stat().st_size
    right_size = right.path.stat().st_size
    if left_size <= HEADER_SIZE or right_size <= HEADER_SIZE:
        return None
    left_start = max(HEADER_SIZE, left_size - _EDGE_WINDOW_SIZE)
    with left.path.open("rb") as stream:
        stream.seek(left_start)
        left_edge = stream.read(left_size - left_start)
    last_end = None
    for index in range(len(left_edge) - MIN_FRAME_SIZE, -1, -1):
        if left_edge[index] != 0x55:
            continue
        length = _valid_frame_length(left_edge, index)
        if length is not None:
            last_end = left_start + index + length
            break
    if last_end is None or not 0 < left_size - last_end < MAX_FRAME_SIZE:
        return None
    tail = left_edge[last_end - left_start:]
    if not tail or tail[0] != 0x55:
        return None
    with right.path.open("rb") as stream:
        stream.seek(HEADER_SIZE)
        right_edge = stream.read(min(right_size - HEADER_SIZE, _EDGE_WINDOW_SIZE))
    first_offset = next((index for index in range(len(right_edge) - MIN_FRAME_SIZE + 1)
                         if right_edge[index] == 0x55
                         and _valid_frame_length(right_edge, index) is not None), None)
    if first_offset is None or not 0 < first_offset < MAX_FRAME_SIZE:
        return None
    prefix = right_edge[:first_offset]
    frame = tail + prefix
    if (len(frame) < MIN_FRAME_SIZE or len(frame) > MAX_FRAME_SIZE
            or int.from_bytes(frame[1:3], "little") != len(frame)
            or crc16(frame[:-2]) != int.from_bytes(frame[-2:], "little")):
        return None
    record_type = int.from_bytes(frame[4:6], "little")
    if record_type in _SELECTED or record_type == 65533:
        return None
    label = f"{left.logical_name}|{right.logical_name}".encode("utf-8")
    pair_key = hashlib.sha256(label + frame).hexdigest()
    return (
        SegmentFragment(last_end, len(tail), record_type, len(frame), pair_key),
        SegmentFragment(HEADER_SIZE, len(prefix), record_type, len(frame), pair_key),
    )


@dataclass(slots=True)
class _Schema:
    name: str
    record_type: int
    leaves: dict[str, tuple[str, int]] = field(default_factory=dict)
    size: int = 0
    valid: bool = True

    def add(self, primitive: str, leaf: str) -> None:
        if primitive not in _PRIMITIVES or leaf in self.leaves:
            self.valid = False
            return
        self.leaves[leaf] = (primitive, self.size)
        self.size += _PRIMITIVES[primitive][0]

    def matches(self, spec: tuple, payload_size: int) -> bool:
        name, expected_size, selected = spec
        return (
            self.valid and self.name == name and self.size == expected_size
            and payload_size == expected_size
            and all(self.leaves.get(leaf) == (primitive, offset)
                    for leaf, primitive, offset in selected)
        )


class _SelfDescription:
    def __init__(self) -> None:
        self.active: _Schema | None = None
        self.schemas: dict[int, list[_Schema]] = {}

    def consume(self, payload: bytes) -> tuple[AircraftField, ...]:
        text = payload.rstrip(b"\x00").decode("ascii", errors="replace")
        if text.startswith("Op.[config]\n"):
            details = dict(
                line.split("\t", 1) for line in text.splitlines()[1:]
                if "\t" in line
            )
            name, number = details.get("name"), details.get("type")
            if name and number and number.isdecimal():
                self.active = _Schema(name, int(number))
                self.schemas.setdefault(self.active.record_type, []).append(self.active)
                return (
                    AircraftField("config.name", "string", name, 0, len(payload)),
                    AircraftField("config.type", "uint16_t", int(number), 0, len(payload)),
                )
            self.active = None
        elif self.active is not None:
            match = _DECLARATION.fullmatch(text)
            if match:
                self.active.add(match.group(1), match.group(2))
        return ()

    def selected(self, record_type: int, payload_size: int) -> tuple | None:
        spec = _SELECTED.get(record_type)
        if spec is None:
            return None
        matches = {tuple(schema.leaves.items()) for schema in self.schemas.get(record_type, ())
                   if schema.matches(spec, payload_size)}
        return spec if len(matches) == 1 else None

    def ready(self) -> bool:
        return all(self.selected(record_type, spec[1]) is not None
                   for record_type, spec in _SELECTED.items())


def _next_sync(stream: BinaryIO, start: int, end: int) -> int | None:
    """Find the next possible frame without loading the DAT into memory."""

    stream.seek(start)
    while stream.tell() < end:
        offset = stream.tell()
        chunk = stream.read(min(64 * 1024, end - offset))
        found = chunk.find(b"\x55")
        if found >= 0:
            return offset + found
    return None


def _verified_zero_padding(stream: BinaryIO, start: int, candidate: int,
                           end: int, previous_frame_end: int | None) -> bool:
    """Recognize a zero-filled separator only between two valid DAT frames."""

    if (previous_frame_end != start or candidate - start != ZERO_PADDING_SIZE
            or end - candidate < MIN_FRAME_SIZE):
        return False
    stream.seek(start)
    if stream.read(ZERO_PADDING_SIZE) != bytes(ZERO_PADDING_SIZE):
        return False
    stream.seek(candidate)
    prefix = stream.read(10)
    length = int.from_bytes(prefix[1:3], "little")
    if length < MIN_FRAME_SIZE or candidate + length > end:
        return False
    frame = prefix + stream.read(length - 10)
    return crc16(frame[:-2]) == int.from_bytes(frame[-2:], "little")


def _field_values(payload: bytes, spec: tuple) -> tuple[tuple[AircraftField, ...], tuple[AircraftIssue, ...]]:
    name, _, selected = spec
    values = []
    issues = []
    for leaf, primitive, offset in selected:
        width, code = _PRIMITIVES[primitive]
        value = struct.unpack_from("<" + code, payload, offset)[0]
        if isinstance(value, float) and not math.isfinite(value):
            issues.append(AircraftIssue("NON_FINITE_NUMBER", f"{name}.{leaf} is not finite",
                                        offset, width, f"{name}.{leaf}", primitive))
            continue
        values.append(AircraftField(f"{name}.{leaf}", primitive, value, offset, width))
    return tuple(values), tuple(issues)


def learn_session_schemas(refs: Sequence[EvidenceFileRef]) -> _SelfDescription:
    """Read only self-description frames before interpreting earlier telemetry.

    DJI DAT can contain telemetry before its type-65533 declarations. The
    prepass stops once all NEO layouts are proven, and can continue into the
    next DAT segment of the same flight if necessary.
    """

    description = _SelfDescription()
    for ref in refs:
        path = Path(ref.path)
        end = path.stat().st_size
        if end < HEADER_SIZE:
            continue
        with path.open("rb") as stream:
            header = stream.read(HEADER_SIZE)
            if b"DJI_LOG_V3" not in header or b"BUILD " not in header:
                continue
            position = HEADER_SIZE
            while position < end and not description.ready():
                candidate = _next_sync(stream, position, end)
                if candidate is None or end - candidate < MIN_FRAME_SIZE:
                    break
                stream.seek(candidate)
                prefix = stream.read(10)
                length = int.from_bytes(prefix[1:3], "little")
                if length < MIN_FRAME_SIZE or candidate + length > end:
                    position = candidate + 1
                    continue
                frame = prefix + stream.read(length - 10)
                if crc16(frame[:-2]) != int.from_bytes(frame[-2:], "little"):
                    position = candidate + 1
                    continue
                if int.from_bytes(frame[4:6], "little") == 65533:
                    key = int.from_bytes(frame[6:10], "little") & 0xFF
                    description.consume(bytes(byte ^ key for byte in frame[10:-2]))
                position = candidate + length
        if description.ready():
            break
    return description


def iter_dat_records(ref: EvidenceFileRef, session_id: str,
                     *, schemas: _SelfDescription | None = None,
                     verified_hash: str | None = None,
                     start_fragment: SegmentFragment | None = None,
                     end_fragment: SegmentFragment | None = None) -> Iterator[AircraftRecord]:
    """Yield validated frames and damaged ranges in original file order.

    Selected values are decoded only when an in-file type-65533 declaration
    proves the dataset name, primitive layout, offsets, and payload size.
    """

    source_hash = verified_hash if verified_hash is not None else sha256_file(ref)
    member = ref.logical_name or ref.path.name
    path = Path(ref.path)
    end = path.stat().st_size
    if end < HEADER_SIZE:
        raise ParseError("DAT_INVALID_HEADER", "DJI Log v3 header is truncated", path=path)
    if start_fragment is not None and start_fragment.offset != HEADER_SIZE:
        raise ValueError("a DAT start fragment must follow the file header")
    if end_fragment is not None and end_fragment.offset + end_fragment.length != end:
        raise ValueError("a DAT end fragment must end at the file boundary")
    description = schemas if schemas is not None else learn_session_schemas((ref,))
    inline_description = _SelfDescription()
    sequence = 0
    previous_frame_end: int | None = None
    with path.open("rb") as stream:
        header = stream.read(HEADER_SIZE)
        if b"DJI_LOG_V3" not in header or b"BUILD " not in header:
            raise ParseError("DAT_INVALID_HEADER", "DJI Log v3 marker or build is absent", path=path)
        position = HEADER_SIZE
        if start_fragment is not None:
            yield _segment_fragment_record(ref, session_id, source_hash, member,
                                           start_fragment, sequence)
            position += start_fragment.length
            sequence += 1
        while position < end:
            if end_fragment is not None and position == end_fragment.offset:
                yield _segment_fragment_record(ref, session_id, source_hash, member,
                                               end_fragment, sequence)
                break
            candidate = _next_sync(stream, position, end)
            if candidate is None:
                if position < end:
                    yield _error_record(ref, session_id, source_hash, member, position, end - position, sequence,
                                        "DAT_RESYNC_GAP", "bytes after the final valid frame")
                break
            if candidate > position:
                if _verified_zero_padding(stream, position, candidate, end, previous_frame_end):
                    yield _padding_record(ref, session_id, source_hash, member, position, sequence)
                else:
                    yield _error_record(ref, session_id, source_hash, member, position, candidate - position, sequence,
                                        "DAT_RESYNC_GAP", "bytes skipped before the next sync")
                sequence += 1
            if end - candidate < MIN_FRAME_SIZE:
                yield _error_record(ref, session_id, source_hash, member, candidate, end - candidate, sequence,
                                    "DAT_TRUNCATED_FRAME", "incomplete frame header")
                break
            stream.seek(candidate)
            prefix = stream.read(10)
            length = int.from_bytes(prefix[1:3], "little")
            if length < MIN_FRAME_SIZE or candidate + length > end:
                yield _error_record(ref, session_id, source_hash, member, candidate, 1, sequence,
                                    "DAT_INVALID_LENGTH", f"invalid frame length {length}")
                position = candidate + 1
                previous_frame_end = None
                sequence += 1
                continue
            frame = prefix + stream.read(length - 10)
            stored_crc = int.from_bytes(frame[-2:], "little")
            if crc16(frame[:-2]) != stored_crc:
                yield _error_record(ref, session_id, source_hash, member, candidate, 1, sequence,
                                    "DAT_CRC_MISMATCH", f"CRC mismatch at frame candidate of {length} bytes")
                position = candidate + 1
                previous_frame_end = None
                sequence += 1
                continue
            record_type = int.from_bytes(frame[4:6], "little")
            ticket = int.from_bytes(frame[6:10], "little")
            payload = bytes(byte ^ (ticket & 0xFF) for byte in frame[10:-2])
            fields: tuple[AircraftField, ...] = ()
            captures: tuple[AircraftField, ...] = ()
            issues: tuple[AircraftIssue, ...] = ()
            status = "unsupported"
            kind = "dat.frame"
            if record_type == 65533:
                captures = inline_description.consume(payload)
                kind, status = "dat.self_description", "ok"
            elif record_type in _SELECTED:
                spec = description.selected(record_type, len(payload))
                if spec is None:
                    issues = (AircraftIssue("DAT_SCHEMA_UNMATCHED",
                                             "no unique matching in-file schema for selected dataset", candidate, length),)
                else:
                    kind = f"dat.{spec[0]}"
                    fields, issues = _field_values(payload, spec)
                    status = "partial" if issues else "ok"
            elif record_type == 32768:
                command = _API_COMMAND.search(payload)
                if command:
                    kind, status = "dat.l_api_command", "ok"
                    fields = (
                        AircraftField("l_api.cmd", "uint32_t", int(command.group(1)),
                                      command.start(1), len(command.group(1))),
                        AircraftField("l_api.index", "uint32_t", int(command.group(2)),
                                      command.start(2), len(command.group(2))),
                    )
            yield AircraftRecord(
                record_id=record_id(source_hash, member, candidate),
                record_kind=kind, session_id=session_id,
                evidence_id=ref.evidence_id, source_file_id=ref.file_id,
                source_sha256=source_hash, member_path=member,
                byte_offset=candidate, byte_length=length,
                source_sequence=sequence, parse_status=status,
                fields=fields, captures=captures, issues=issues,
                record_type=record_type, raw_header=frame[3], ticket=ticket,
            )
            position = candidate + length
            previous_frame_end = position
            sequence += 1


def _padding_record(ref: EvidenceFileRef, session_id: str, source_hash: str,
                    member: str, offset: int, sequence: int) -> AircraftRecord:
    return AircraftRecord(
        record_id=record_id(source_hash, member, offset), record_kind="dat.padding",
        session_id=session_id, evidence_id=ref.evidence_id, source_file_id=ref.file_id,
        source_sha256=source_hash, member_path=member,
        byte_offset=offset, byte_length=ZERO_PADDING_SIZE,
        source_sequence=sequence, parse_status="ok",
    )


def _segment_fragment_record(ref: EvidenceFileRef, session_id: str,
                             source_hash: str, member: str,
                             fragment: SegmentFragment, sequence: int) -> AircraftRecord:
    return AircraftRecord(
        record_id=record_id(source_hash, member, fragment.offset),
        record_kind="dat.segment_fragment", session_id=session_id,
        evidence_id=ref.evidence_id, source_file_id=ref.file_id,
        source_sha256=source_hash, member_path=member,
        byte_offset=fragment.offset, byte_length=fragment.length,
        source_sequence=sequence, parse_status="ok",
        record_type=fragment.record_type,
        continuation_key=fragment.continuation_key,
        full_frame_size=fragment.frame_length,
    )


def _error_record(ref: EvidenceFileRef, session_id: str, source_hash: str,
                  member: str, offset: int, length: int, sequence: int,
                  code: str, message: str) -> AircraftRecord:
    return AircraftRecord(
        record_id=record_id(source_hash, member, offset), record_kind="dat.invalid_span",
        session_id=session_id, evidence_id=ref.evidence_id, source_file_id=ref.file_id,
        source_sha256=source_hash, member_path=member,
        byte_offset=offset, byte_length=length, source_sequence=sequence,
        parse_status="error", issues=(AircraftIssue(code, message, offset, length),),
    )
