"""Read only the package identity from Android installation metadata."""

import lzma
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from .models import FormatProbe


_LIMIT = 1024 * 1024
_BINARY_XML = b"\x03\x00\x08\x00"
_NO_INDEX = 0xffffffff
_MAX_DIRECTORY = 4 * _LIMIT


def _chunk(data: bytes, offset: int, limit: int) -> tuple[int, int, int]:
    if offset + 8 > limit:
        raise ValueError("Incomplete Android resource chunk.")
    kind, header, size = struct.unpack_from("<HHI", data, offset)
    if not 8 <= header <= size <= limit - offset:
        raise ValueError("Invalid Android resource chunk length.")
    return kind, header, offset + size


def _encoded_length(data: bytes, offset: int, width: int) -> tuple[int, int]:
    mark = 1 << (width * 8 - 1)
    value = int.from_bytes(data[offset:offset + width], "little")
    offset += width
    if value & mark:
        value = ((value ^ mark) << (width * 8)) + int.from_bytes(data[offset:offset + width], "little")
        offset += width
    return value, offset


def _string_pool(data: bytes, chunk: int, header: int, end: int) -> Callable[[int], str]:
    if header < 28:
        raise ValueError("Incomplete Android string-pool header.")
    count, styles, flags, strings, styles_start = struct.unpack_from("<IIIII", data, chunk + 8)
    start = chunk + strings
    stop = chunk + styles_start if styles else end
    if not chunk + header + (count + styles) * 4 <= start <= stop <= end:
        raise ValueError("Android string-pool offsets exceed the chunk.")
    utf8 = bool(flags & 0x100)
    width = 1 if utf8 else 2

    def lookup(index: int) -> str:
        if index >= count:
            raise ValueError("Android string reference is out of range.")
        offset = start + struct.unpack_from("<I", data, chunk + header + index * 4)[0]
        if offset >= stop:
            raise ValueError("Android string offset is out of range.")
        length, offset = _encoded_length(data, offset, width)
        if utf8:
            length, offset = _encoded_length(data, offset, width)
        string_end = offset + length * width
        if string_end + width > stop or data[string_end:string_end + width] != b"\0" * width:
            raise ValueError("Android string exceeds its pool.")
        return data[offset:string_end].decode("utf-8" if utf8 else "utf-16-le")

    return lookup


def _start_tag_package(data: bytes, offset: int, end: int, text: Callable[[int], str]) -> str | None:
    if offset + 20 > end:
        return None
    namespace, name, start, stride, count = struct.unpack_from("<IIHHH", data, offset)
    if namespace != _NO_INDEX or text(name) != "manifest" or start < 20 or stride < 20:
        return None
    first = offset + start
    if first + stride * count > end:
        return None
    values = []
    for attribute in range(first, first + stride * count, stride):
        namespace, name, raw, value_size, reserved, value_type, value = struct.unpack_from("<IIIHBBI", data, attribute)
        if namespace == _NO_INDEX and text(name) == "package" and value_size == 8 and reserved == 0:
            if raw == _NO_INDEX and value_type != 3:
                return None
            values.append(text(value if raw == _NO_INDEX else raw))
    return values[0] if len(values) == 1 else None


def _manifest_package(data: bytes) -> str | None:
    try:
        _, offset, limit = _chunk(data, 0, len(data))
        if limit != len(data):
            return None
        text = None
        while offset < limit:
            kind, header, end = _chunk(data, offset, limit)
            if kind == 1 and text is None:
                text = _string_pool(data, offset, header, end)
            elif kind == 0x102:
                if text is None or header < 16:
                    return None
                return _start_tag_package(data, offset + header, end, text)
            offset = end
    except (ValueError, UnicodeError, struct.error):
        return None
    return None


def _apk_manifest(stream: BinaryIO) -> bytes | None:
    end = stream.seek(0, 2)
    start = max(0, end - 65557)
    stream.seek(start)
    tail = stream.read(end - start)
    offset = tail.rfind(b"PK\x05\x06")
    if not 0 <= offset <= len(tail) - 22:
        return None
    if tail[max(0, offset - 20):offset].startswith(b"PK\x06\x07"):
        return None
    disk, directory_disk, disk_count, count, size, directory, comment = struct.unpack_from("<HHHHIIH", tail, offset + 4)
    if (disk or directory_disk or disk_count != count or count >= 65535 or size > _MAX_DIRECTORY
            or offset + 22 + comment != len(tail) or directory + size > start + offset):
        return None
    try:
        with zipfile.ZipFile(stream) as archive:
            items = [item for item in archive.infolist() if item.filename == "AndroidManifest.xml"]
            if len(items) != 1 or not 0 < items[0].file_size <= _LIMIT:
                return None
            with archive.open(items[0]) as content:
                return content.read(_LIMIT + 1)
    except (zipfile.BadZipFile, NotImplementedError, OSError, RuntimeError, lzma.LZMAError, zlib.error):
        return None


def android_package_check(package: str, *, include_manifest: bool = True) -> Callable[[BinaryIO, Path], FormatProbe]:
    header = re.compile(rf"^(?P<indent>[ \t]*)Package \[{re.escape(package)}\](?: \([0-9a-fA-F]+\))?:[ \t]*$")
    property_line = re.compile(r"^[ \t]+[A-Za-z][\w.]*[ \t]*=")

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        prefix = stream.read(4)
        if not include_manifest and (prefix.startswith(b"PK") or prefix == _BINARY_XML):
            return FormatProbe(None, None, "unknown", "No supported dumpsys Package block matched the package.")
        if prefix == b"PK\x03\x04":
            manifest = _apk_manifest(stream)
            if manifest is not None and manifest.startswith(_BINARY_XML) and _manifest_package(manifest) == package:
                return FormatProbe(
                    "apk", None, "identified", "The APK's compiled manifest names the package.",
                    details={"manifest_member": "AndroidManifest.xml"},
                )
            return FormatProbe(None, None, "unknown", "No bounded APK manifest matched the package.")
        data = prefix + stream.read(_LIMIT + 1 - len(prefix))
        if prefix == _BINARY_XML:
            if len(data) <= _LIMIT and _manifest_package(data) == package:
                return FormatProbe("android-binary-xml", None, "identified", "The compiled manifest root names the package.")
        elif (len(data) <= _LIMIT or not include_manifest) and data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
            if include_manifest and b"<!DOCTYPE" not in data.upper():
                try:
                    root = ET.fromstring(data)
                except ET.ParseError:
                    root = None
                if root is not None and root.tag == "manifest" and root.get("package") == package:
                    return FormatProbe("xml", None, "identified", "The manifest root names the package.")
        else:
            sample = data[:_LIMIT]
            if len(data) > _LIMIT:
                sample = sample[:sample.rfind(b"\n") + 1]
            try:
                lines = sample.decode("utf-8-sig").splitlines()
            except UnicodeDecodeError:
                lines = []
            indentation = None
            for line in lines:
                if not line.strip():
                    continue
                if match := header.fullmatch(line):
                    indentation = len(match["indent"].expandtabs())
                    continue
                if indentation is not None:
                    expanded = line.expandtabs()
                    if len(expanded) - len(expanded.lstrip()) <= indentation:
                        indentation = None
                    elif property_line.match(line):
                        return FormatProbe(
                            "text", None, "identified", "An exact dumpsys Package block names the package.",
                        )
        basis = ("No supported manifest or dumpsys block matched the package." if include_manifest
                 else "No supported dumpsys Package block matched the package.")
        return FormatProbe(None, None, "unknown", basis)

    return check
