"""Inspect bounded MessagePack samples and JPEG header metadata."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from .models import FormatProbe
from .sqlite_schema import sqlite_schema_rule


_SAMPLE_LIMIT = 256 * 1024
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
                (_SAMPLE_LIMIT,),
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
    sample = stream.read(_SAMPLE_LIMIT)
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
