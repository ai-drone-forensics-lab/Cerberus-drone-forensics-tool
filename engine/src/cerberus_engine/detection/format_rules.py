"""Identify file formats and versions using configured byte signatures."""

from dataclasses import asdict, dataclass
from typing import BinaryIO, Literal


_MAX_FRAME_BYTES = 1024 * 1024
_MAX_START_ATTEMPTS = 4096


@dataclass(frozen=True, slots=True)
class VersionField:
    offset: int
    size: int
    byteorder: Literal["big", "little"]


@dataclass(frozen=True, slots=True)
class BytePattern:
    offset: int
    value: bytes
    mask: bytes | None = None

    @property
    def end(self) -> int:
        return self.offset + len(self.value)

    def matches(self, data: bytes) -> bool:
        observed = data[self.offset:self.end]
        if len(observed) != len(self.value):
            return False
        if self.mask is not None:
            observed = bytes(byte & mask for byte, mask in zip(observed, self.mask, strict=True))
        return observed == self.value


@dataclass(frozen=True, slots=True)
class FrameTerminal:
    marker: BytePattern
    size: int


@dataclass(frozen=True, slots=True)
class FrameLayout:
    length_field: VersionField
    minimum_size: int
    markers: tuple[BytePattern, ...] = ()
    size_divisor: int = 1
    size_remainder: int = 0
    checksum: tuple[int, Literal["big", "little"]] | None = None
    terminal: FrameTerminal | None = None


@dataclass(frozen=True, slots=True)
class FormatRule:
    format: str
    signature_offset: int
    signature: bytes
    minimum_size: int = 0
    version: str | None = None
    version_field: VersionField | None = None
    base_format: str | None = None
    signature_mask: bytes | None = None
    frames: FrameLayout | None = None
    search_start_bytes: int = 0


def _read_at(stream: BinaryIO, offset: int, length: int) -> bytes:
    stream.seek(offset)
    data = stream.read(length)
    if len(data) != length:
        raise OSError("The file size changed during format inspection.")
    return data


def _frame_header_width(layout: FrameLayout) -> int:
    field = layout.length_field
    ends = [field.offset + field.size, *(marker.end for marker in layout.markers)]
    if layout.terminal is not None:
        ends.append(layout.terminal.marker.end)
    return max(ends)


def _frame_size(header: bytes, layout: FrameLayout) -> int | None:
    field = layout.length_field
    value = header[field.offset:field.offset + field.size]
    return int.from_bytes(value, field.byteorder) if len(value) == field.size else None


def _inspect_frame(
    stream: BinaryIO, header: bytes, offset: int, remaining: int, layout: FrameLayout,
) -> tuple[int, str, str]:
    if not all(marker.matches(header) for marker in layout.markers):
        return 0, "UNVERIFIED", f"Bytes at offset {offset} do not match the configured frame markers."
    extent = _frame_size(header, layout)
    if extent is None:
        return 0, "INVALID", f"The frame header at offset {offset} ends inside its length field."
    if extent < layout.minimum_size or extent % layout.size_divisor != layout.size_remainder:
        return 0, "INVALID", f"The frame at offset {offset} has an invalid declared length of {extent} bytes."
    if extent > remaining:
        return 0, "INVALID", f"The frame at offset {offset} declares {extent} bytes with only {remaining} remaining."
    if extent > _MAX_FRAME_BYTES:
        return 0, "UNVERIFIED", f"The frame at offset {offset} exceeds the structural check limit."
    if layout.checksum is not None:
        width, byteorder = layout.checksum
        record = _read_at(stream, offset, extent)
        expected = int.from_bytes(record[-width:], byteorder)
        if sum(memoryview(record)[:-width]) % (1 << (8 * width)) != expected:
            return 0, "INVALID", f"The checksum of the frame at offset {offset} does not match."
    return extent, "VALID", ""


def _find_frame_start(stream: BinaryIO, rule: FormatRule, size: int, layout: FrameLayout) -> int | None:
    width = _frame_header_width(layout)
    prefix = _read_at(stream, 0, min(size, rule.search_start_bytes + rule.signature_offset + len(rule.signature)))
    position = rule.signature_offset + 1
    for _ in range(_MAX_START_ATTEMPTS):
        index = prefix.find(rule.signature, position)
        if index < 0:
            return None
        position = index + 1
        offset = index - rule.signature_offset
        header = _read_at(stream, offset, min(width, size - offset))
        extent, _, _ = _inspect_frame(stream, header, offset, size - offset, layout)
        next_offset = offset + extent
        if not extent or next_offset >= size:
            continue
        header = _read_at(stream, next_offset, min(width, size - next_offset))
        if _inspect_frame(stream, header, next_offset, size - next_offset, layout)[0]:
            return offset
    return None


def _inspect_frames(stream: BinaryIO, start: int, size: int, layout: FrameLayout) -> tuple[str, str]:
    offset = start
    count = 0
    width = _frame_header_width(layout)
    terminal = layout.terminal
    ended = False
    while offset < size:
        remaining = size - offset
        header = _read_at(stream, offset, min(width, remaining))
        if terminal is not None and terminal.marker.matches(header):
            if not count or _frame_size(header, layout) != terminal.size or remaining != terminal.size:
                return "INVALID", f"The terminal record at offset {offset} has an invalid length or is followed by data."
            ended = True
            break
        extent, status, reason = _inspect_frame(stream, header, offset, remaining, layout)
        if not extent:
            if start == 0 and not all(marker.matches(header) for marker in layout.markers):
                return "INVALID", reason
            return status, reason
        count += 1
        offset += extent
    if terminal is not None and not ended:
        return "INVALID", "The configured terminal record is missing."
    if start:
        return "UNVERIFIED", f"{count} frames reached EOF. The first {start} bytes have no verified structure."
    if not count:
        return "UNVERIFIED", "No complete data frame was found."
    scope = "and their checksums" if layout.checksum is not None else "in the outer envelope"
    return "VALID", f"Validated {count} complete frame boundaries {scope} through EOF."


def _assess_matching_rule(stream: BinaryIO, rule: FormatRule, start: int, size: int) -> tuple[str | None, str, str]:
    matched = f"Matched the configured signature at byte offset {start + rule.signature_offset}."
    if size - start < rule.minimum_size:
        return None, "INVALID", f"{matched} File size is below the configured minimum of {rule.minimum_size} bytes."
    field = rule.version_field
    version = rule.version
    if field is not None:
        if start + field.offset + field.size > size:
            return None, "INVALID", f"{matched} The configured version field extends past the end of the file."
        version = str(int.from_bytes(_read_at(stream, start + field.offset, field.size), field.byteorder))
    if rule.frames is None:
        return version, "UNVERIFIED", matched
    status, reason = _inspect_frames(stream, start, size, rule.frames)
    return version, status, reason


def format_rules_audit(rules: tuple[FormatRule, ...]) -> list[dict]:
    return [asdict(rule, dict_factory=lambda fields: {
        name: item.hex() if isinstance(item, bytes) else item for name, item in fields
    }) for rule in rules]


def _matches_file_start(stream: BinaryIO, rule: FormatRule, size: int) -> bool:
    if rule.frames is not None:
        if not rule.frames.markers:
            return False
        end = max(marker.end for marker in rule.frames.markers)
        if end > size:
            return False
        header = _read_at(stream, 0, end)
        return all(marker.matches(header) for marker in rule.frames.markers)
    width = len(rule.signature)
    return rule.signature_offset + width <= size and BytePattern(0, rule.signature, rule.signature_mask).matches(
        _read_at(stream, rule.signature_offset, width),
    )


def match_format_rules(
    stream: BinaryIO, rules: tuple[FormatRule, ...], size: int, *, search_frames: bool = True,
) -> tuple[str | None, str | None, str, str, str | None] | None:
    """Report the format, version, structure status, reason and agreed base format."""
    if not rules:
        return None
    position = stream.tell()
    matches = []
    try:
        for rule in rules:
            start = None
            if _matches_file_start(stream, rule, size):
                start = 0
            elif search_frames and rule.search_start_bytes and rule.frames is not None:
                start = _find_frame_start(stream, rule, size, rule.frames)
            if start is not None:
                version, structure, reason = _assess_matching_rule(stream, rule, start, size)
                matches.append((rule.format, version, structure, reason, rule.base_format or rule.format))
    finally:
        stream.seek(position)
    if not matches:
        return None
    validated = [match for match in matches if match[2] == "VALID"] or matches
    bases = {match[4] for match in validated}
    base_format = next(iter(bases)) if len(bases) == 1 else None
    if len({match[:2] for match in validated}) != 1:
        return None, None, "UNVERIFIED", "Multiple configured formats or versions match the file signature.", base_format
    match = next((match for match in validated if match[2] != "INVALID"), validated[0])
    return *match[:4], base_format
