"""Check bounded recording frames and settings structures."""

import json
import os
import plistlib
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from itertools import accumulate
from pathlib import Path
from typing import BinaryIO, NamedTuple

from .models import FormatProbe, ProbeStatus


_SAMPLE_BYTES = 256 * 1024
_BOX_LAYOUTS = {(0x0A, 431), (0x0A, 533), (0x32, 519), (0x64, 66)}
_BOX_MAX_FRAME_BYTES = 0xFFFF
_BOX_MAX_SUPPORTED_BYTES = max(length for _, length in _BOX_LAYOUTS)
_ADDITIONAL_LAYOUTS = {(b"\x0e\x05", 19): "relay", (b"\xff\x5a", 52): "ar1002"}
_FC_MESSAGES = {b"\x0a\x30", b"\x0a\x31", b"\x0a\x32"}
_ACCOUNT_KEYS = ("sp_key_user_info_email_or_iphone", "sp_key_user_detail.email")
_MISSING = object()


class _BoxFrame(NamedTuple):
    offset: int
    length: int
    kind: int
    checksum_status: str

    @property
    def supported(self) -> bool:
        return (self.kind, self.length) in _BOX_LAYOUTS


def _box_frames(sample: bytes, search_end: int) -> Iterator[_BoxFrame]:
    offset = sample.find(b"\xaa", 0, search_end)
    byte_sums = None
    while offset >= 0:
        next_offset = offset + 1
        if sample[offset + 4:offset + 7] == b"\x02\x00\x00":
            length = int.from_bytes(sample[offset + 1:offset + 3], "little")
            kind = sample[offset + 3]
            end = offset + length
            if length >= 13 and end <= len(sample):
                stored = int.from_bytes(sample[end - 2:end], "little")
                if length <= _BOX_MAX_SUPPORTED_BYTES:
                    calculated = sum(sample[offset:end - 2])
                else:
                    if byte_sums is None:
                        byte_sums = list(accumulate(sample, initial=0))
                    calculated = byte_sums[end - 2] - byte_sums[offset]
                if calculated & 0xFFFF == stored:
                    yield _BoxFrame(offset, length, kind, "verified")
                    next_offset = end
                elif (kind, length) in _BOX_LAYOUTS:
                    yield _BoxFrame(offset, length, kind, "mismatch")
            elif (kind, length) in _BOX_LAYOUTS:
                yield _BoxFrame(offset, length, kind, "truncated")
        offset = sample.find(b"\xaa", next_offset, search_end)


def has_box_signature(prefix: bytes) -> bool:
    return any(frame.checksum_status == "verified" for frame in _box_frames(prefix, len(prefix)))


def probe_box(stream: BinaryIO, _path: Path) -> FormatProbe:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    sample = stream.read(_SAMPLE_BYTES + _BOX_MAX_FRAME_BYTES)
    search_end = min(size, _SAMPLE_BYTES)
    verified_layouts = {}
    frame_failures = {}
    supported = unknown_layout = failed = None
    for frame in _box_frames(sample, search_end):
        if frame.checksum_status != "verified":
            failures = frame_failures.setdefault(frame.checksum_status, {"count": 0, "first_offset": frame.offset})
            failures["count"] += 1
            failed = failed or frame
            continue
        known_layout = frame.supported
        layout = verified_layouts.setdefault((frame.kind, frame.length), {
            "frame_type": frame.kind, "frame_length": frame.length, "known_layout": known_layout,
            "count": 0, "first_offset": frame.offset,
        })
        layout["count"] += 1
        if known_layout:
            supported = supported or frame
        else:
            unknown_layout = unknown_layout or frame
    details = {
        "search_end": search_end, "sample_limited": search_end < size,
        "verified_layouts": list(verified_layouts.values()), "frame_failures": frame_failures,
    }
    if supported is not None:
        return _box_probe(supported, "identified", "A BOX frame passed the layout and checksum checks.", details)
    if unknown_layout is not None:
        return _box_probe(unknown_layout, "unsupported", "A checksummed frame uses an unsupported BOX layout.", details)
    if failed is not None:
        basis = "A BOX frame is truncated." if failed.checksum_status == "truncated" else "A BOX frame failed its checksum."
        return _box_probe(failed, "invalid", basis, details)
    return FormatProbe(None, None, "unknown", "No supported BOX boundary was found in the inspected range.",
                       details=details)


def _box_probe(frame: _BoxFrame, status: ProbeStatus, basis: str, details: dict) -> FormatProbe:
    return FormatProbe("binary", None, status, basis, details={
        **details, "frame_offset": frame.offset, "frame_length": frame.length, "frame_type": frame.kind,
        "payload_offset": frame.offset + 11, "checksum_offset": frame.offset + frame.length - 2,
        "checksum_status": frame.checksum_status, "condition_structure_match": frame.checksum_status == "verified",
    })


def probe_playback(stream: BinaryIO, _path: Path) -> FormatProbe:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    prefix = stream.read(4)
    if not prefix.startswith((b"\xfd\x00", b"\xfd\x01")):
        return FormatProbe(None, None, "unknown", "No playback envelope was found at the start of the file.")

    offset = 0
    data_frames = inner_frames = 0
    inner_types: set[str] = set()
    terminal = False
    for _ in range(256):
        if offset >= min(size, _SAMPLE_BYTES):
            break
        stream.seek(offset)
        header = stream.read(18)
        marker = header[:2]
        length = int.from_bytes(header[2:4], "little")
        if (len(header) < 4 or marker not in {b"\xfd\x00", b"\xfd\x01"} or offset + length > size
                or (marker == b"\xfd\x00" and length < 8) or (marker == b"\xfd\x01" and length != 12)):
            return FormatProbe("binary", None, "invalid", "A playback envelope is truncated or malformed.", details={
                "frame_offset": offset, "outer_data_frames": data_frames, "condition_structure_match": bool(offset),
            })
        offset += length
        if marker == b"\xfd\x01":
            terminal = True
            break
        data_frames += 1
        if length >= 18 and header[8] == 0xFE:
            inner_frames += 1
            inner_types.add(header[16:18].hex())

    details = {"outer_data_frames": data_frames, "terminal_frame_seen": terminal, "checked_until": offset,
               "sample_limited": offset < size, "inner_frame_candidates": inner_frames,
               "inner_message_types": sorted(inner_types), "inner_crc_status": "unspecified",
               "condition_structure_match": bool(data_frames or terminal)}
    if not inner_frames:
        return FormatProbe("binary", None, "pending", "Playback envelopes fit. The readable FE structure is unconfirmed.",
                           details=details)
    return FormatProbe("binary", None, "identified", "Playback envelopes and sampled FE message boundaries fit.",
                       details=details)


def _at_path(document: object, path: str) -> object:
    for part in path.split("."):
        if not isinstance(document, dict) or part not in document:
            return _MISSING
        document = document[part]
    return document


def json_signature(prefix: bytes) -> bool:
    return prefix.startswith(b"\xfd") or prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{")


def settings_probe(*paths: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    def probe(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_SAMPLE_BYTES + 1)
        wrapped = sample.startswith(b"\xfd")
        details = {"representation": "fd_json" if wrapped else "json", "sampled_bytes": len(sample)}
        if len(sample) > _SAMPLE_BYTES:
            return FormatProbe(None, None, "unknown", "Settings sample exceeds the inspection limit.", details=details)
        if wrapped:
            if len(sample) < 3 or int.from_bytes(sample[1:3], "little") != len(sample):
                return FormatProbe(None, None, "unknown", "The settings envelope length differs from the file size.",
                                   details=details)
            sample = sample[3:]
        try:
            document = json.loads(sample.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            return FormatProbe(None, None, "unknown", "The settings JSON object could not be read.", details=details)
        present = [path for path in paths if _at_path(document, path) is not _MISSING]
        details["matched_keys"] = present
        if len(present) != len(paths):
            return FormatProbe(None, None, "unknown", "The expected settings keys are missing.", details=details)
        return FormatProbe("json", None, "identified", "The expected settings keys and JSON boundary fit.", details=details)

    return probe


def has_account_signature(prefix: bytes) -> bool:
    if not prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
        return False
    return any(f'"{key.split(".", 1)[0]}"'.encode("utf-8") in prefix for key in _ACCOUNT_KEYS)


def probe_account(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_SAMPLE_BYTES + 1)
    if len(sample) > _SAMPLE_BYTES:
        return FormatProbe(None, None, "unknown", "Account sample exceeds the inspection limit.")
    if not sample.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        try:
            document = json.loads(sample.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            return FormatProbe(None, None, "unknown", "No recognized account representation was found.")
        matched = [key for key in _ACCOUNT_KEYS if isinstance(_at_path(document, key), str)]
        if not matched:
            return FormatProbe(None, None, "unknown", "No known account key was found.")
        return FormatProbe("json", None, "pending", "The account key lacks a verified original entry mapping.", details={
            "matched_keys": matched, "representation": "external_json", "condition_structure_match": True,
        })

    # Reject DTD and entity declarations after decoding UTF-8.
    try:
        xml = sample.decode("utf-8-sig")
        if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
            return FormatProbe(None, None, "invalid", "An XML declaration requires external processing review.")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError, ValueError):
        return FormatProbe(None, None, "unknown", "The account preferences XML could not be read.")
    entries = [entry for entry in root if entry.tag == "string" and entry.get("name") and entry.text]
    if root.tag != "map" or not entries:
        return FormatProbe(None, None, "unknown", "No named Android preference strings were found.")
    return FormatProbe("xml", None, "pending", "Named preferences were found. Account entry mapping is unverified.",
                       details={"named_string_entries": len(entries), "representation": "preferences_xml",
                                "condition_structure_match": True})


def probe_account_plist(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_SAMPLE_BYTES + 1)
    if len(sample) > _SAMPLE_BYTES:
        return FormatProbe(None, None, "unknown", "Plist sample exceeds the inspection limit.")
    if not sample.startswith(b"bplist") and (b"<!ENTITY" in sample.upper() or b"\0" in sample[:8]):
        return FormatProbe(None, None, "unknown", "The plist encoding or entity declaration is unsupported.")
    try:
        document = plistlib.loads(sample)
    except (ValueError, plistlib.InvalidFileException, RecursionError, OverflowError):
        return FormatProbe(None, None, "unknown", "The property list could not be read.")
    if not isinstance(document, dict):
        return FormatProbe("plist", None, "unknown", "No property list dictionary was found.")
    outcomes = {"set-device-sn": "missing", "lastEmail": "missing"}
    for key, expected in (("set-device-sn", str), ("lastEmail", bytes)):
        if key not in document:
            continue
        value = document[key]
        outcomes[key] = "wrong_type"
        if isinstance(value, expected):
            outcomes[key] = "matched"
            if isinstance(value, bytes):
                try:
                    value.decode("utf-8")
                except UnicodeDecodeError:
                    outcomes[key] = "invalid_utf8"
    matched = [key for key, outcome in outcomes.items() if outcome == "matched"]
    details = {"matched_keys": matched, "key_outcomes": outcomes}
    if not matched:
        return FormatProbe("plist", None, "unknown", "No expected property list key has a supported type.", details=details)
    return FormatProbe("plist", None, "identified", "An expected property list key and value type match.", details=details)


def probe_additional_log(stream: BinaryIO, _path: Path) -> FormatProbe:
    header = stream.read(5)
    if len(header) != 5 or header[0] != 0xFD:
        return FormatProbe(None, None, "unknown", "No additional log envelope was found.")
    size = stream.seek(0, os.SEEK_END)
    length = int.from_bytes(header[1:3], "little")
    message = header[3:5]
    if not 5 <= length <= size:
        return FormatProbe(None, None, "unknown", "The additional log envelope exceeds the file bounds.")
    details = {"frame_length": length, "body_length": length - 3, "group_message": message.hex(),
               "inner_crc_status": "unspecified", "condition_structure_match": True}
    if message in _FC_MESSAGES:
        return FormatProbe("binary", None, "pending", "An FC message marker matches. Its expected length is unspecified.",
                           details={**details, "layout": "fc", "hold_kind": "condition_unspecified"})
    layout = _ADDITIONAL_LAYOUTS.get((message, length - 3))
    if layout is None:
        return FormatProbe(None, None, "unknown", "No supported additional log layout was found.")
    return FormatProbe("binary", None, "identified", "The known additional log frame boundary fits.",
                       details={**details, "layout": layout})
