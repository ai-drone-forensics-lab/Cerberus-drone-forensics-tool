"""DJI Log v3 frames with Mavic Air 2 field layouts."""

from __future__ import annotations

import math
import re
import struct
from pathlib import Path
from typing import BinaryIO, Iterator

from plugins.dji._shared.errors import ParseError
from plugins.dji.models import EvidenceFileRef

from ..records import field, issue, locator, parsed_record, sha256_file, stable_id
from .clock import TIMED_KINDS, bracket_dat_clocks


HEADER_SIZE = 0x100
_ZERO_FILL_SIZE = 256
_ZERO_RUN = re.compile(rb"\x00{256,}")
_FILE_NUMBER = re.compile(r"FLY(\d+)\.DAT(?:\.\d+)?", re.IGNORECASE)
_PRIMITIVES = {"uint8_t": (1, "B"), "int8_t": (1, "b"),
               "uint16_t": (2, "H"), "int16_t": (2, "h"),
               "uint32_t": (4, "I"), "int32_t": (4, "i"),
               "float": (4, "f"), "double": (8, "d")}
_DECLARATION = re.compile(rb"^Op\.(\w+)\t([A-Za-z_][A-Za-z_0-9]*) 0$")
_SELECTED = {
    13: ("osd_home_data", 76, (
        ("longtitude", "double", 0), ("latitude", "double", 8),
    )),
    20559: ("tz_dronectrl_info_record_data", 94, (
        ("on_ground", "uint8_t", 28),
    )),

    12: ("osd_general_data", 70, (("longtitude", "double", 0),
                                   ("latitude", "double", 8),
                                   ("relative_height", "int16_t", 16),
                                   ("vgx", "int16_t", 18), ("vgy", "int16_t", 20),
                                   ("vgz", "int16_t", 22), ("pitch", "int16_t", 24),
                                   ("roll", "int16_t", 26), ("yaw", "int16_t", 28),
                                   ("gps_nums", "uint8_t", 36))),
    1000: ("mr_controller", 57, (("ctrl_mode", "uint8_t", 20),
                                 ("motor_state", "uint8_t", 22),
                                 ("cur_plan_req", "uint8_t", 34),
                                 ("cur_plan", "uint8_t", 35),
                                 ("cur_mis_type", "uint8_t", 36))),
    1700: ("rc_debug_info", 38, (("A", "int16_t", 12),
                                 ("E", "int16_t", 14), ("T", "int16_t", 16),
                                 ("R", "int16_t", 18))),
    20560: ("tz_fs_input_record_data", 35,
            (("drone_on_ground", "uint8_t", 29),
        ("drone_pos_valid", "uint8_t", 33),)),
}
_GPS = ("gps2096", 72, (("date", "uint32_t", 0), ("time", "uint32_t", 4)))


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


def _next_sync(stream: BinaryIO, start: int, end: int) -> int | None:
    stream.seek(start)
    while stream.tell() < end:
        offset = stream.tell()
        chunk = stream.read(min(65536, end - offset))
        found = chunk.find(b"\x55")
        if found >= 0:
            return offset + found
    return None


def _candidate_crosses_zero_fill(stream: BinaryIO, offset: int,
                                 length: int, end: int) -> bool:
    """Identify an observed 256-byte zero run inside a short frame candidate.

    This is diagnostic only: missing bytes cannot be reconstructed from zeros.
    """
    if length > 255:
        return False
    stream.seek(offset)
    window = stream.read(min(length + _ZERO_FILL_SIZE, end - offset))
    fill = window.find(bytes(_ZERO_FILL_SIZE))
    return 0 < fill < length


def _crc_valid_at(stream: BinaryIO, offset: int, end: int) -> bool:
    if end - offset < 12:
        return False
    stream.seek(offset)
    prefix = stream.read(10)
    length = int.from_bytes(prefix[1:3], "little")
    if length < 12 or offset + length > end:
        return False
    frame = prefix + stream.read(length - 10)
    return crc16(frame[:-2]) == int.from_bytes(frame[-2:], "little")


def _frame_after_marker_sync(stream: BinaryIO, candidate: int, start: int,
                             end: int, marker_tag: int | None) -> int | None:
    """Ignore a sync byte inside the numbered separator's four-byte counter."""
    if marker_tag is None:
        return None
    for counter_offset in range(2, 6):
        marker_start = candidate - counter_offset
        zero_start = marker_start - _ZERO_FILL_SIZE
        if zero_start < start:
            continue
        stream.seek(zero_start)
        block = stream.read(_ZERO_FILL_SIZE + 7)
        if (len(block) != _ZERO_FILL_SIZE + 7
                or block[:_ZERO_FILL_SIZE] != bytes(_ZERO_FILL_SIZE)
                or block[_ZERO_FILL_SIZE:_ZERO_FILL_SIZE + 2]
                != bytes((marker_tag, 0))
                or block[-1] not in {0, 1}):
            continue
        following = marker_start + 7
        if _crc_valid_at(stream, following, end):
            return following
    return None


def _gap_spans(stream: BinaryIO, start: int, candidate: int,
               end: int, *, predecessor: str, seen_valid_frame: bool,
               marker_tag: int | None
               ) -> Iterator[tuple[int, bytes | None, int, str | None]]:
    """Accept an exact zero separator only with verified neighboring structure."""
    if not seen_valid_frame or not _crc_valid_at(stream, candidate, end):
        yield start, None, candidate - start, "DAT_RESYNC_GAP"
        return
    stream.seek(start)
    raw = stream.read(candidate - start)
    cursor = 0
    for match in _ZERO_RUN.finditer(raw):
        if match.end() - match.start() != _ZERO_FILL_SIZE:
            continue
        trailer = raw[match.end():]
        marked = (marker_tag is not None and len(trailer) == 7
                  and trailer[:2] == bytes((marker_tag, 0))
                  and trailer[-1] in {0, 1})
        bare = (not trailer and
                ((predecessor == "valid_frame" and match.start() == 0)
                 or (predecessor == "zero_filled_candidate" and match.start() <= 255)))
        if not marked and not bare:
            continue
        if match.start() > cursor:
            yield start + cursor, None, match.start() - cursor, "DAT_RESYNC_GAP"
        yield (start + match.start(), None, _ZERO_FILL_SIZE + len(trailer),
               "DAT_ZERO_PADDING_WITH_MARKER" if marked else "DAT_ZERO_PADDING")
        cursor = match.end() + len(trailer)
    if cursor < len(raw):
        yield start + cursor, None, len(raw) - cursor, "DAT_RESYNC_GAP"


def _frames(ref: EvidenceFileRef) -> Iterator[tuple[int, bytes | None, int, str | None]]:
    """Yield frame candidates and damaged spans in physical source order."""
    path = Path(ref.path)
    number = _FILE_NUMBER.fullmatch(path.name)
    marker_tag = int(number.group(1)) if number else None
    if marker_tag is not None and marker_tag > 255:
        marker_tag = None
    end = path.stat().st_size
    if end < HEADER_SIZE:
        raise ParseError("DAT_INVALID_HEADER", "Mavic DAT header is truncated", path=path)
    with path.open("rb") as stream:
        header = stream.read(HEADER_SIZE)
        if b"DJI_LOG_V3" not in header or b"BUILD " not in header:
            raise ParseError("DAT_INVALID_HEADER", "Mavic DAT is not DJI Log v3", path=path)
        position = HEADER_SIZE
        predecessor = "start"
        seen_valid_frame = False
        while position < end:
            candidate = _next_sync(stream, position, end)
            if candidate is None:
                yield position, None, end - position, "DAT_RESYNC_GAP"
                break
            if candidate > position:
                if seen_valid_frame:
                    after_marker = _frame_after_marker_sync(
                        stream, candidate, position, end, marker_tag)
                    if after_marker is not None:
                        candidate = after_marker
                yield from _gap_spans(stream, position, candidate, end,
                                      predecessor=predecessor,
                                      seen_valid_frame=seen_valid_frame,
                                      marker_tag=marker_tag)
            if end - candidate < 12:
                yield candidate, None, end - candidate, "DAT_TRUNCATED_FRAME"
                break
            stream.seek(candidate)
            prefix = stream.read(10)
            length = int.from_bytes(prefix[1:3], "little")
            if length < 12 or candidate + length > end:
                yield candidate, None, 1, "DAT_INVALID_LENGTH"
                position = candidate + 1
                predecessor = "damaged"
                continue
            frame = prefix + stream.read(length - 10)
            if crc16(frame[:-2]) != int.from_bytes(frame[-2:], "little"):
                code = ("DAT_ZERO_FILLED_CANDIDATE"
                        if _candidate_crosses_zero_fill(stream, candidate, length, end)
                        else "DAT_CRC_MISMATCH")
                yield candidate, None, 1, code
                position = candidate + 1
                predecessor = ("zero_filled_candidate" if code == "DAT_ZERO_FILLED_CANDIDATE"
                               else "damaged")
                continue
            yield candidate, frame, length, None
            position = candidate + length
            predecessor = "valid_frame"
            seen_valid_frame = True


class _Description:
    def __init__(self) -> None:
        self.active: tuple[str, int] | None = None
        self.layouts: dict[int, list[tuple[str, dict[str, tuple[str, int]], int]]] = {}
        self.leaves: dict[str, tuple[str, int]] = {}
        self.size = 0

    def consume(self, payload: bytes) -> None:
        text = payload.rstrip(b"\x00")
        if text.startswith(b"Op.[config]\n"):
            lines = dict(line.split(b"\t", 1) for line in text.splitlines()[1:]
                         if b"\t" in line)
            name, number = lines.get(b"name"), lines.get(b"type")
            self.active = (name.decode("ascii", "replace"), int(number)) if name and number and number.isdigit() else None
            self.leaves = {}
            self.size = 0
            if self.active:
                self.layouts.setdefault(self.active[1], []).append(
                    (self.active[0], self.leaves, self.size))
            return
        if self.active is None:
            return
        match = _DECLARATION.fullmatch(text)
        if not match:
            return
        primitive = match.group(1).decode("ascii")
        name = match.group(2).decode("ascii")
        if primitive not in _PRIMITIVES or name in self.leaves:
            self.active = None
            return
        self.leaves[name] = (primitive, self.size)
        self.size += _PRIMITIVES[primitive][0]
        self.layouts[self.active[1]][-1] = (self.active[0], self.leaves, self.size)

    def selected(self, record_type: int, payload_length: int):
        expected = _SELECTED.get(record_type)
        if expected is None or expected[1] != payload_length:
            return None
        name, size, fields = expected
        matches = [layout for layout in self.layouts.get(record_type, ())
                   if layout[0] == name and layout[2] == size
                   and all(layout[1].get(leaf) == (primitive, offset)
                           for leaf, primitive, offset in fields)]
        return expected if len(matches) == 1 else None

    def ready(self) -> bool:
        return all(self.selected(number, spec[1]) is not None
                   for number, spec in _SELECTED.items())


def learn_schema(ref: EvidenceFileRef) -> _Description:
    """Use this DAT's own declarations, including declarations after telemetry."""
    result = _Description()
    for _, frame, _, _ in _frames(ref):
        if frame is not None and int.from_bytes(frame[4:6], "little") == 65533:
            key = frame[6]
            result.consume(bytes(value ^ key for value in frame[10:-2]))
            if result.ready():
                break
    return result


def _dat_field(name: str, primitive: str, offset: int, payload: bytes,
               frame_offset: int, record_kind: str) -> dict:
    width, code = _PRIMITIVES[primitive]
    value = struct.unpack_from("<" + code, payload, offset)[0]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"nonfinite {name}")
    semantics = ({"unit": "rad", "coordinate_frame": "WGS84"}
                 if record_kind in {"dat.osd_general_data", "dat.osd_home_data"} and name in {"latitude", "longtitude"}
                 else {})
    return field(f"{record_kind[4:]}.{name}", primitive, value,
                 locator("xor_decoded_payload", offset, width,
                         source_offset=frame_offset + 10 + offset,
                         frame_offset=frame_offset, payload_offset=offset),
                 semantics=semantics)


_TEXT_PATTERNS = (
    ("fsm_current_state", re.compile(rb"\[L-FMU/FSM\]state changed\. cur:\s*([^\x00\r\n]+)")),
    ("api_command_name", re.compile(rb"\[L-API\](basic_cmd_[A-Za-z_0-9]+)")),
    ("motor_stop_reason", re.compile(rb"\[L-FMU/MOTOR\] Stop\. reason:\s*([^\x00\r\n]+)")),
    ("tracking_request", re.compile(rb"\[L-MIS\]\[NAVI MISSION\] req sub_mode: (Tracking (?:on|off))\b")),
    ("basic_command_dispatch", re.compile(rb"(\[L-API\]get_basic_cmd: cmd \d+ index \d+)")),
    ("execution_observation", re.compile(
        rb"(\[L-N_MIS\](?:Init plan |Exit mis |Switch new mis |req abort all for )[^\x00\r\n]+"
        rb"|\[L-TAKEOFF\]enter auto takeoff plan"
        rb"|\[L-FMU/MOTOR\]Start\. reason:[^\x00\r\n]+)")),
    ("sdk_ack_observation", re.compile(rb"(\[L-SDK\]\[USER\]send ack 0x[0-9A-Fa-f]+)")),
    ("sdk_ack_code", re.compile(rb"\[L-SDK\]\[USER\]send ack (0x[0-9A-Fa-f]+)")),
)


def _text_captures(payload: bytes, frame_offset: int) -> tuple[dict, ...]:
    found = []
    for name, expression in _TEXT_PATTERNS:
        match = expression.search(payload)
        if match:
            start, end = match.span(1)
            found.append(field(name, "string", match.group(1).decode("utf-8", "replace").strip(),
                               locator("xor_decoded_payload", start, end - start,
                                       source_offset=frame_offset + 10 + start,
                                       frame_offset=frame_offset, payload_offset=start)))
    if b"[ERROR]" in payload or b"[WARN]" in payload:
        level = "error" if b"[ERROR]" in payload else "warning"
        message = payload.rstrip(b"\x00").decode("utf-8", "replace")
        found.append(field("diagnostic_message", "string", message,
                           locator("xor_decoded_payload", 0, len(payload),
                                   source_offset=frame_offset + 10,
                                   frame_offset=frame_offset, payload_offset=0)))
        found.append(field("diagnostic_level", "string", level,
                           locator("xor_decoded_payload", 0, len(payload),
                                   source_offset=frame_offset + 10,
                                   frame_offset=frame_offset, payload_offset=0)))
    return tuple(found)


def iter_dat_records(ref: EvidenceFileRef, session_id: str,
                     *, verified_hash: str | None = None) -> Iterator:
    yield from bracket_dat_clocks(_iter_dat_records(ref, session_id, verified_hash=verified_hash))


def _iter_dat_records(ref: EvidenceFileRef, session_id: str,
                     *, verified_hash: str | None = None) -> Iterator:
    sha = verified_hash or sha256_file(ref)
    schema = learn_schema(ref)
    clock_origin = previous_clock = None
    clock_segment = 0
    origin_offset = None
    for sequence, (offset, frame, length, error) in enumerate(_frames(ref)):
        if frame is None:
            if error in {"DAT_ZERO_PADDING", "DAT_ZERO_PADDING_WITH_MARKER"}:
                yield parsed_record(ref, sha, session_id, sequence, "dat.padding",
                                    offset, length,
                                    profile="dji.mavic_air2.aircraft.flylog",
                                    structure={"zero_fill_bytes": _ZERO_FILL_SIZE,
                                               "trailer_bytes": length - _ZERO_FILL_SIZE},
                                    status="ok")
                continue
            record = parsed_record(ref, sha, session_id, sequence, "dat.invalid_span",
                                   offset, length, profile="dji.mavic_air2.aircraft.flylog",
                                   status="error")
            problem = issue(record.record_ref["record_id"], error or "DAT_FRAME_ERROR",
                            error or "invalid DAT frame", record.record_ref["locator"])
            record.parsed_snapshot["errors"].append(problem)
            yield record
            continue
        record_type = int.from_bytes(frame[4:6], "little")
        ticket = int.from_bytes(frame[6:10], "little")
        payload = bytes(value ^ (ticket & 0xFF) for value in frame[10:-2])
        spec = (_GPS if record_type == 2096 and len(payload) == 72 else
                schema.selected(record_type, len(payload)))
        kind = f"dat.{spec[0]}" if spec else "dat.frame"
        status = "ok" if spec or record_type in {65533, 32768} else "unsupported"
        if record_type == 65533:
            kind = "dat.self_description"
        elif record_type == 32768:
            kind = "dat.text"
        parsed_fields = []
        problems = []
        if spec:
            for leaf, primitive, leaf_offset in spec[2]:
                try:
                    parsed_fields.append(_dat_field(leaf, primitive, leaf_offset,
                                                    payload, offset, kind))
                except (ValueError, struct.error) as exc:
                    problems.append((f"{spec[0]}.{leaf}", primitive, leaf_offset,
                                     str(exc)))
            if problems:
                status = "partial"
        elif record_type in _SELECTED:
            status = "error"
            problems.append((None, None, 0, "selected DAT payload has no matching in-file schema"))
        captures = _text_captures(payload, offset) if record_type == 32768 else ()
        clock_structure = {}
        if kind in TIMED_KINDS and (kind != 'dat.text' or captures):
            counter = int.from_bytes(frame[7:10], 'little')
            parsed_fields.append(field(
                'dat.header_counter24', 'uint24_t', counter,
                locator('source_file', offset + 7, 3, source_offset=offset + 7)))
        if kind == "dat.osd_general_data":
            counter = int.from_bytes(frame[7:10], "little")
            if clock_origin is None or counter < previous_clock:
                if clock_origin is not None:
                    clock_segment += 1
                clock_origin, origin_offset = counter, offset + 7
            previous_clock = counter
            clock_structure = {"clock_origin_counter": clock_origin,
                               "clock_origin_offset": origin_offset,
                               "clock_segment": clock_segment}
        auxiliary = (
            field("record_ref.ticket", "uint32_t", ticket,
                  locator("source_file", offset + 6, 4, source_offset=offset + 6)),
            field("record_ref.raw_header", "uint8_t", frame[3],
                  locator("source_file", offset + 3, 1, source_offset=offset + 3)),
        )
        record = parsed_record(ref, sha, session_id, sequence, kind, offset, length,
                               profile="dji.mavic_air2.aircraft.flylog",
                               structure={"record_type": record_type,
                                          "payload_length_bytes": len(payload),
                                          **clock_structure},
                               fields=tuple(parsed_fields), captures=captures,
                               auxiliary=auxiliary, status=status)
        for path, primitive, leaf_offset, message in problems:
            location = locator("xor_decoded_payload", leaf_offset,
                               _PRIMITIVES[primitive][0] if primitive else len(payload),
                               source_offset=offset + 10 + leaf_offset,
                               frame_offset=offset, payload_offset=leaf_offset)
            problem = issue(record.record_ref["record_id"],
                            "DAT_FIELD_INVALID" if primitive else "DAT_SCHEMA_UNMATCHED",
                            message, location, field_path=path)
            record.parsed_snapshot["errors"].append(problem)
            if path is not None:
                record.parsed_snapshot["fields"].append(
                    field(path, primitive or "unknown", None, location, status="error",
                          error_refs=(problem["issue_id"],)))
        yield record
