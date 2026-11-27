"""Check media and database boundaries without opening their payloads."""

import os
from pathlib import Path
from typing import BinaryIO

from .models import FormatProbe


_JPEG_FRAME_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
_REALM_FOOTER_COOKIE = 0x3034125237E526C8  # Realm Core's StreamingFooter cookie.
_MP4_BRANDS = frozenset({b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"hvc1"})
_IMAGE_BRANDS = frozenset({b"avif", b"avis", b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"mif2", b"msf1", b"miaf"})
_MP4_BRAND_BYTES_LIMIT = 4096


def probe_jpeg(stream: BinaryIO, _path: Path) -> FormatProbe:
    if stream.read(2) != b"\xff\xd8":
        return FormatProbe(None, None, "unknown", "No JPEG start marker was found.")
    size = stream.seek(0, os.SEEK_END)
    stream.seek(2)
    frame, exif = False, False
    checked = 2
    for _ in range(256):
        offset = stream.tell()
        prefix = stream.read(2)
        if len(prefix) != 2 or prefix[0] != 0xFF:
            break
        marker = prefix[1]
        if marker == 0xFF:
            stream.seek(-1, os.SEEK_CUR)
            continue
        length = stream.read(2)
        if len(length) != 2 or marker in {0, 0xD8, 0xD9}:
            break
        segment_size = int.from_bytes(length, "big")
        end = stream.tell() - 2 + segment_size
        if segment_size < 2 or end > size:
            break
        checked = end
        if marker in _JPEG_FRAME_MARKERS:
            fields = stream.read(min(6, segment_size - 2))
            if (len(fields) != 6 or not fields[0] or not int.from_bytes(fields[3:5], "big")
                    or not fields[5] or segment_size != 8 + 3 * fields[5]):
                break
            frame = True
        elif marker == 0xE1:
            exif |= segment_size >= 8 and stream.read(6) == b"Exif\x00\x00"
        elif marker == 0xDA:
            count = stream.read(1) if segment_size > 2 else b""
            if frame and count and count[0] and segment_size == 6 + 2 * count[0] and end < size:
                return FormatProbe("jpeg", None, "identified", "JPEG frame and scan header boundaries fit.", details={
                    "header_end": end, "scan_header_offset": offset, "exif_signature": exif,
                })
            break
        stream.seek(end)
    return FormatProbe("jpeg", None, "unknown", "JPEG frame and scan headers could not be confirmed.", details={
        "checked_until": checked,
    })


def probe_iso_media(stream: BinaryIO, _path: Path, *, mp4_only: bool = False) -> FormatProbe:
    size = stream.seek(0, os.SEEK_END)
    offset = 0
    for _ in range(16):
        stream.seek(offset)
        header = stream.read(8)
        if len(header) < 8:
            break
        box_size = int.from_bytes(header[:4], "big")
        box_type = header[4:8]
        header_size = 8
        if box_size == 1:
            large_size = stream.read(8)
            if len(large_size) < 8:
                break
            box_size = int.from_bytes(large_size, "big")
            header_size = 16
        elif box_size == 0:
            box_size = size - offset
        if box_size < header_size or offset + box_size > size:
            if box_type == b"ftyp":
                return FormatProbe("mp4", None, "invalid", "The ISO BMFF file type box exceeds file bounds.")
            break
        if box_type == b"ftyp":
            payload_size = box_size - header_size
            if payload_size < 8 or payload_size % 4:
                return FormatProbe("mp4", None, "invalid", "The ISO BMFF file type box is malformed.")
            brand = stream.read(4)
            if not all(0x20 <= byte <= 0x7E for byte in brand) or not brand.strip():
                return FormatProbe("mp4", None, "invalid", "The ISO BMFF major brand is malformed.")
            details = {"brand": brand.decode("ascii"), "box_offset": offset, "box_length": box_size}
            if mp4_only:
                if payload_size > _MP4_BRAND_BYTES_LIMIT:
                    return FormatProbe("iso_bmff", None, "unsupported", "The file type box exceeds the MP4 brand inspection limit.",
                                       details=details)
                stream.seek(4, os.SEEK_CUR)
                compatible = stream.read(payload_size - 8)
                compatible_brands = [compatible[index:index + 4] for index in range(0, len(compatible), 4)]
                details["compatible_brands"] = [item.decode("ascii", errors="replace") for item in compatible_brands]
                if brand not in _MP4_BRANDS or not _IMAGE_BRANDS.isdisjoint(compatible_brands):
                    return FormatProbe("iso_bmff", None, "unsupported", "The file type brands do not identify supported MP4 video.",
                                       details=details)
            return FormatProbe("mp4", None, "identified", "The ISO BMFF file type box fits within the file.", details=details)
        if box_type not in {b"free", b"skip", b"wide"}:
            break
        offset += box_size
    return FormatProbe(None, None, "unknown", "No bounded ISO BMFF file type box was found.")


def probe_image_or_video(stream: BinaryIO, path: Path) -> FormatProbe:
    is_jpeg = stream.read(2) == b"\xff\xd8"
    stream.seek(0)
    return probe_jpeg(stream, path) if is_jpeg else probe_iso_media(stream, path)


def has_realm_signature(prefix: bytes) -> bool:
    return prefix[16:20] == b"T-DB"


def probe_realm(stream: BinaryIO, _path: Path) -> FormatProbe:
    header = stream.read(24)
    if not has_realm_signature(header):
        return FormatProbe(None, None, "unknown", "No readable Realm header was found.")
    size = stream.seek(0, os.SEEK_END)
    if len(header) < 24 or size % 8:
        return FormatProbe("realm", None, "invalid", "The Realm header or file alignment is invalid.")
    slot = header[23] & 1
    reference = int.from_bytes(header[slot * 8:slot * 8 + 8], "little")
    streaming = slot == 0 and reference == 0xFFFFFFFFFFFFFFFF
    limit = size
    if streaming:
        limit -= 16
        if limit < 24:
            return FormatProbe("realm", None, "invalid", "The Realm streaming footer is truncated.")
        stream.seek(limit)
        footer = stream.read(16)
        if int.from_bytes(footer[8:], "little") != _REALM_FOOTER_COOKIE:
            return FormatProbe("realm", None, "invalid", "The Realm streaming footer cookie is invalid.")
        reference = int.from_bytes(footer[:8], "little")
    if reference % 8 or reference >= limit or 0 < reference < 24:
        return FormatProbe("realm", None, "invalid", "The selected Realm header reference is out of bounds.")
    return FormatProbe("realm", str(header[20 + slot]), "identified", "The Realm header and selected reference fit.", details={
        "selected_slot": slot, "header_bytes": 24, "streaming_header": streaming,
    })
