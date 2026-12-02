"""Streaming DJI Log v3 frame reader and NEO2 DAT source-field parser."""

from __future__ import annotations

import math
import binascii
import hashlib
import json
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
_DECLARATION = re.compile(r"^Op\.(\w+)\t([A-Za-z_][A-Za-z_0-9]*) 0$")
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
    13: ("osd_home_data", 102, (
        ("longtitude", "double", 0), ("latitude", "double", 8),
    )),
    20559: ("tz_dronectrl_info_record_data", 100, (
        ("on_ground", "uint8_t", 28),
    )),
    20560: ("tz_fs_input_record_data", 40, (
        ("drone_on_ground", "uint8_t", 29),
    )),

    12: ("osd_general_data", 85, (
        ("longtitude", "double", 0), ("latitude", "double", 8),
        ("relative_height", "int16_t", 16),
        ("vgx", "int16_t", 18), ("vgy", "int16_t", 20),
        ("vgz", "int16_t", 22),
        ("pitch", "int16_t", 24), ("roll", "int16_t", 26),
        ("yaw", "int16_t", 28), ("mode1", "uint8_t", 30),
        ("gps_nums", "uint8_t", 36),
    )),
    2104: ("gnss_general_data_0", 76, (
        ("utc_date_0", "uint32_t", 0), ("utc_time_0", "uint32_t", 4),
        ("longitude_0", "int32_t", 8), ("latitude_0", "int32_t", 12),
        ("height_0", "int32_t", 16), ("total_svs_num_0", "uint16_t", 56),
        ("timestamp_0", "uint32_t", 72),
    )),
    1000: ("mr_controller", 68, (
        ("ctrl_mode", "uint8_t", 20), ("motor_state", "uint8_t", 22),
        ("cur_mis_type", "uint8_t", 36),
    )),
    1125: ("fmu_fly_core", 128, (
        ("motor_state", "uint8_t", 22), ("flight_state", "uint8_t", 23),
        ("rc_input_roll", "float", 24), ("rc_input_pitch", "float", 28),
        ("rc_input_thr", "float", 32), ("rc_input_yaw", "float", 36),
    )),
    49000: ("fmu_fly_extend", 412, (("in_air_time", "float", 338),)),
}
_API_COMMAND = re.compile(rb"\[L-API\]get basic_cmd:cmd ([0-9]+) index ([0-9]+)\b")
_IMPACT = re.compile(
    rb"\[L-FDI\]\[CTRL\]: fault on\s*,\s*impact_in_air"
    rb"|\[L-FMU/MOTOR\]impact level [1-9][0-9]*", re.I)


def _crc_table() -> tuple[int, ...]:
    result = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ (0x8408 if value & 1 else 0)
        result.append(value)
    return tuple(result)


_CRC_TABLE = _crc_table()
_REVERSE8 = bytes(int(f"{value:08b}"[::-1], 2) for value in range(256))
_REVERSE16 = tuple((_REVERSE8[value & 255] << 8) | _REVERSE8[value >> 8]
                   for value in range(65536))


def crc16(data: bytes) -> int:
    # crc_hqx uses the non-reflected 0x1021 polynomial. Reversing bits
    # preserves DJI's reflected 0x8408 CRC and the original 0x3692 seed.
    return _REVERSE16[binascii.crc_hqx(data.translate(_REVERSE8), _REVERSE16[0x3692])]


@dataclass(slots=True)
class _Schema:
    name: str
    record_type: int
    leaves: dict[str, tuple[str, int]] = field(default_factory=dict)
    size: int = 0
    valid: bool = True
    _fingerprint: str | None = None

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

    def fingerprint(self) -> str:
        if self._fingerprint is not None:
            return self._fingerprint
        definition = (self.name, self.record_type, self.size,
                      tuple((name, primitive, offset)
                            for name, (primitive, offset) in self.leaves.items()))
        self._fingerprint = hashlib.sha256(
            json.dumps(definition, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return self._fingerprint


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
        return spec if self.selected_schema(record_type, payload_size) is not None else None

    def selected_schema(self, record_type: int, payload_size: int) -> _Schema | None:
        spec = _SELECTED.get(record_type)
        if spec is None:
            return None
        matches = [schema for schema in self.schemas.get(record_type, ())
                   if schema.matches(spec, payload_size)]
        return matches[0] if len({item.fingerprint() for item in matches}) == 1 else None

    def ready(self) -> bool:
        return all(self.selected(record_type, spec[1]) is not None
                   for record_type, spec in _SELECTED.items())


def _next_sync(stream: BinaryIO, start: int, end: int) -> int | None:
    """Find the next possible frame without loading the DAT into memory."""

    stream.seek(start)
    if start < end and stream.read(1) == b"\x55":
        return start
    while stream.tell() < end:
        offset = stream.tell()
        chunk = stream.read(min(64 * 1024, end - offset))
        found = chunk.find(b"\x55")
        if found >= 0:
            return offset + found
    return None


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
    prepass stops once all NEO2 layouts are proven, and can continue into the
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
            while position < end:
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
                    if description.ready():
                        break
                position = candidate + length
        if description.ready():
            break
    return description


def iter_dat_records(ref: EvidenceFileRef, session_id: str,
                     *, schemas: _SelfDescription | None = None,
                     verified_hash: str | None = None) -> Iterator[AircraftRecord]:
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
    description = schemas if schemas is not None else learn_session_schemas((ref,))
    inline_description = _SelfDescription()
    sequence = 0
    with path.open("rb") as stream:
        header = stream.read(HEADER_SIZE)
        if b"DJI_LOG_V3" not in header or b"BUILD " not in header:
            raise ParseError("DAT_INVALID_HEADER", "DJI Log v3 marker or build is absent", path=path)
        position = HEADER_SIZE
        while position < end:
            candidate = _next_sync(stream, position, end)
            if candidate is None:
                if position < end:
                    yield _error_record(ref, session_id, source_hash, member, position, end - position, sequence,
                                        "DAT_RESYNC_GAP", "bytes after the final valid frame")
                break
            if candidate > position:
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
                sequence += 1
                continue
            frame = prefix + stream.read(length - 10)
            stored_crc = int.from_bytes(frame[-2:], "little")
            if crc16(frame[:-2]) != stored_crc:
                yield _error_record(ref, session_id, source_hash, member, candidate, 1, sequence,
                                    "DAT_CRC_MISMATCH", f"CRC mismatch at frame candidate of {length} bytes")
                position = candidate + 1
                sequence += 1
                continue
            record_type = int.from_bytes(frame[4:6], "little")
            ticket = int.from_bytes(frame[6:10], "little")
            payload = (bytes(byte ^ (ticket & 0xFF) for byte in frame[10:-2])
                       if record_type in _SELECTED or record_type in {65533, 32768} else b"")
            fields: tuple[AircraftField, ...] = ()
            captures: tuple[AircraftField, ...] = ()
            issues: tuple[AircraftIssue, ...] = ()
            schema_hash: str | None = None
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
                    selected_schema = description.selected_schema(record_type, len(payload))
                    schema_hash = selected_schema.fingerprint() if selected_schema else None
                    fields, issues = _field_values(payload, spec)
                    status = "partial" if issues else "ok"
            elif record_type == 32768:
                command = _API_COMMAND.search(payload)
                impact = _IMPACT.search(payload)
                if command:
                    kind, status = "dat.l_api_command", "ok"
                    fields = (
                        AircraftField("l_api.cmd", "uint32_t", int(command.group(1)),
                                      command.start(1), len(command.group(1))),
                        AircraftField("l_api.index", "uint32_t", int(command.group(2)),
                                      command.start(2), len(command.group(2))),
                    )
                elif impact:
                    kind, status = "dat.impact_warning", "ok"
                    fields = (AircraftField(
                        "dat.impact_warning", "string",
                        impact.group().decode("utf-8", errors="replace"),
                        impact.start(), len(impact.group())),)
            yield AircraftRecord(
                record_id=record_id(source_hash, member, candidate),
                record_kind=kind, session_id=session_id,
                evidence_id=ref.evidence_id, source_file_id=ref.file_id,
                source_sha256=source_hash, member_path=member,
                byte_offset=candidate, byte_length=length,
                source_sequence=sequence, parse_status=status,
                fields=fields, captures=captures, issues=issues,
                record_type=record_type, raw_header=frame[3], ticket=ticket,
                schema_hash=schema_hash,
                raw_text=(payload.decode("utf-8", errors="replace")
                          if record_type == 32768 and status == "ok" else None),
            )
            position = candidate + length
            sequence += 1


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
