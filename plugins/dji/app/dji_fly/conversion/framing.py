"""Strict FlightRecord v14 source framing before any payload transformation."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


MAX_SOURCE_BYTES = 512 * 1024 * 1024
MAX_RECORDS = 1_000_000
TRAILER_BYTES = 4


class FramingError(ValueError):
    """The source cannot be safely segmented as a FlightRecord v14 file."""


@dataclass(frozen=True, slots=True)
class SourceRecord:
    index: int
    offset: int
    record_type: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class FramedFlightRecord:
    path: Path
    data: bytes
    source_sha256: bytes
    version: int
    records_start: int
    trailer: bytes
    records: tuple[SourceRecord, ...]


def _records_start(data: bytes) -> int:
    if len(data) < 104:
        raise FramingError("FlightRecord source is too short")
    if data[10] != 14:
        raise FramingError(f"unsupported FlightRecord version: {data[10]}")
    offset = int.from_bytes(data[:8], "little")
    if offset:
        return offset
    # Some v13+ sources leave the prefix offset zero and put Info/Version
    # auxiliary blocks immediately after the 100-byte prefix.
    cursor = 100
    for expected_magic in (0, 1):
        if cursor + 3 > len(data):
            raise FramingError("truncated auxiliary header")
        magic = data[cursor]
        length = int.from_bytes(data[cursor + 1 : cursor + 3], "little")
        if magic != expected_magic or cursor + 3 + length > len(data):
            raise FramingError("invalid auxiliary block")
        cursor += 3 + length
    return cursor


def read_flightrecord(path: Path) -> FramedFlightRecord:
    path = Path(path)
    if not path.is_file():
        raise FramingError(f"FlightRecord source is missing: {path}")
    size = path.stat().st_size
    if size > MAX_SOURCE_BYTES:
        raise FramingError("FlightRecord source exceeds the size limit")
    data = path.read_bytes()
    start = _records_start(data)
    end = len(data) - TRAILER_BYTES
    if start < 100 or start >= end:
        raise FramingError("invalid record start offset")
    records: list[SourceRecord] = []
    cursor = start
    while cursor < end:
        if cursor + 4 > end:
            raise FramingError(f"truncated record at offset {cursor}")
        length = int.from_bytes(data[cursor + 1 : cursor + 3], "little")
        terminator = cursor + 3 + length
        if terminator >= end or data[terminator] != 0xFF:
            raise FramingError(f"invalid record boundary at offset {cursor}")
        records.append(
            SourceRecord(len(records), cursor, data[cursor], data[cursor + 3 : terminator])
        )
        if len(records) > MAX_RECORDS:
            raise FramingError("record count exceeds the limit")
        cursor = terminator + 1
    if cursor != end or not records:
        raise FramingError("record stream did not end at the trailer")
    return FramedFlightRecord(
        path, data, hashlib.sha256(data).digest(), 14, start, data[end:], tuple(records)
    )
