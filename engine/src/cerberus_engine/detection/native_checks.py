"""Check Native logs, MMKV records, and text wire frames."""

import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import reduce
from operator import xor
from pathlib import Path
from typing import BinaryIO

from .models import FormatProbe


_LIMIT = 1024 * 1024
_UTF8_BOM = b"\xef\xbb\xbf"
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


def wire_log_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_LIMIT + 1)
    sample_limited = len(sample) > _LIMIT
    sample = sample[:_LIMIT]
    lines = sample.splitlines()
    if sample_limited and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    counts = {"valid": 0, "masked": 0, "length_errors": 0, "checksum_errors": 0, "bounds_errors": 0}
    first_problem_lines: dict[str, int] = {}
    for line_number, raw in enumerate(lines, start=1):
        if len(raw) > 65536:
            continue
        raw = raw.removeprefix(_UTF8_BOM)
        if raw[_WIRE_TIMESTAMP_LENGTH:_WIRE_TIMESTAMP_LENGTH + 1] != b":":
            continue
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        tagged = _TAGGED_WIRE_LINE.fullmatch(line)
        if tagged:
            direction, channel, value = (part.casefold() for part in tagged.groups())
        else:
            plain = _WIRE_LINE.fullmatch(line)
            if not plain:
                continue
            direction, value = (part.casefold() for part in plain.groups())
            channel = ""
        try:
            datetime.fromisoformat(line[:_WIRE_TIMESTAMP_LENGTH])
        except ValueError:
            continue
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
    return FormatProbe(None, None, "unknown", "No complete, valid timestamped wire record was observed.", details=details)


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
                decoded = line.removeprefix(_UTF8_BOM).decode("utf-8")
            except UnicodeError:
                continue
            if pattern.search(decoded):
                return FormatProbe(
                    "text", None, "identified", "A documented log header or wrapper was found.",
                    details={"matched_structure": evidence_name, "sample_limited": len(sample) > _LIMIT},
                )
        return FormatProbe(None, None, "unknown", "No documented log header or wrapper was observed.")

    return check
