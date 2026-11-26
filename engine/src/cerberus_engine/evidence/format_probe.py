"""Identify common file formats from a limited byte sample."""

import codecs
import csv
import io
import json
import re
import tarfile
import zlib
from itertools import islice
from pathlib import Path

from ..workspaces.workspace import local_path
from .cpio_reader import cpio_identification


SIGNATURE_READ_BYTES = 8192
ARTIFACT_PREFIX_BYTES = 4096
EXTENDED_ARTIFACT_PREFIX_BYTES = 16 * 1024
ZIP_END_SIGNATURE = b"PK\x05\x06"
ZIP_RECORD_SIGNATURES = (b"PK\x03\x04", ZIP_END_SIGNATURE, b"PK\x07\x08")
XZ_MAGIC = b"\xfd7zXZ\x00"
_PROBE_BYTES = 65536
_PROBE_VERSION = "cerberus.file-format.v3"
_XML_VERSION = re.compile(r"""<\?xml\s+version\s*=\s*['"](1\.[01])['"]""")
_TAG_NAME = re.compile(r"<([A-Za-z_][\w.:\-]*)(?:\s|/?>)")
_JSON_START = re.compile(r'\{\s*(?:["}]|\Z)|\[\s*(?:[\[{"\]0-9\-tfn]|\Z)')


def plausible_zip_header(prefix: bytes) -> bool:
    """Recognize a ZIP record beyond its four-byte signature."""
    local, end, spanning = ZIP_RECORD_SIGNATURES
    if prefix.startswith(spanning):
        prefix = prefix[len(spanning):]
    if prefix.startswith(local):
        if len(prefix) < 10 or not 10 <= prefix[4] <= 99 or prefix[5] != 0:
            return False
        return len(prefix) < 30 or int.from_bytes(prefix[26:28], "little") > 0
    if prefix.startswith(end) and len(prefix) >= 22:
        return prefix[4:8] == bytes(4) and prefix[8:12] == bytes(4)
    return False


def secondary_archive_header(prefix: bytes) -> str | None:
    """Match an XZ, Bzip2, 7-Zip, or RAR header."""
    if prefix.startswith(XZ_MAGIC):
        return "xz"
    if prefix.startswith(b"BZh") and len(prefix) >= 4 and prefix[3] in b"123456789":
        return "bz2"
    if prefix.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if prefix.startswith((b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")):
        return "rar"
    return None


def detect_image(prefix: bytes, *, total_size: int | None = None) -> str | None:
    """Recognize disk image and filesystem signatures."""
    if prefix.startswith(b"EVF\x09\x0d\x0a\xff\x00"):
        return "EWF"
    if prefix.startswith(b"EVF2\x0d\x0a\x81\x00"):
        return "EWF2"

    for sector_size in (512, 4096):
        header = prefix[sector_size : sector_size * 2]
        if len(header) < 92 or header[:8] != b"EFI PART":
            continue
        header_size = int.from_bytes(header[12:16], "little")
        stored_crc = int.from_bytes(header[16:20], "little")
        if (
            92 <= header_size <= len(header)
            and header[10:12] == b"\x01\x00"
            and int.from_bytes(header[24:32], "little") == 1
            and zlib.crc32(header[:16] + bytes(4) + header[20:header_size]) == stored_crc
        ):
            return "GPT"

    superblock = prefix[1024:2048]
    if len(superblock) >= 80 and superblock[56:58] == b"\x53\xef":
        block_size_power = int.from_bytes(superblock[24:28], "little")
        data_start = int.from_bytes(superblock[20:24], "little")
        if (
            block_size_power <= 6
            and data_start == (1 if block_size_power == 0 else 0)
            and int.from_bytes(superblock[:4], "little") > 0
            and int.from_bytes(superblock[4:8], "little") > data_start
        ):
            return "EXT"

    if prefix[510:512] == b"\x55\xaa" and _mbr_has_partitions(prefix, total_size):
        return "MBR"
    return None


def _mbr_has_partitions(prefix: bytes, total_size: int | None) -> bool:
    found = False
    for offset in range(446, 510, 16):
        part = prefix[offset : offset + 16]
        if not any(part):
            continue
        start_lba = int.from_bytes(part[8:12], "little")
        sectors = int.from_bytes(part[12:16], "little")
        if (
            part[0] not in (0, 0x80)
            or part[4] == 0
            or start_lba == 0
            or sectors == 0
            or (total_size is not None and (start_lba + sectors) * 512 > total_size)
        ):
            return False
        found = True
    return found


def probe_file_format(
    path: Path | None, *, entry_type: str, access_state: str, sha256: str | None,
    sample: tuple[bytes, int] | None = None,
) -> dict:
    """Return an audit record for the file format check."""
    result = {
        "format": None,
        "format_version": None,
        "status": "not_checked",
        "basis": "No approved file path was available for inspection.",
        "scope": {"bytes_read": 0, "byte_limit": _PROBE_BYTES, "complete_file_sample": False},
        "tool": "cerberus.format_probe",
        "tool_version": "1",
        "rule_version": _PROBE_VERSION,
        "target_sha256": sha256,
    }
    if entry_type.casefold() != "file":
        return {**result, "status": "not_applicable", "basis": "The inventory entry is not a regular file."}
    if access_state.casefold() == "failed":
        return {**result, "status": "failed", "basis": "The inventory entry could not be prepared."}
    if path is None or access_state.casefold() != "ready":
        return result

    if sample is None:
        from .readers import _local_kind, _open_local

        try:
            path = local_path(path, must_exist=True)
            st = path.lstat()
            if _local_kind(st) != "file":
                raise OSError("The prepared path is not a regular file.")
            with _open_local(path, st) as source:
                prefix = source.read(_PROBE_BYTES)
            total_size = st.st_size
        except (OSError, ValueError) as error:
            return {**result, "status": "failed", "basis": "Unable to read the file header.", "error": str(error)}
    else:
        prefix, total_size = sample
        prefix = prefix[:_PROBE_BYTES]

    complete = len(prefix) == total_size
    format_name, version, basis = _classify(prefix, path.suffix.casefold(), total_size)
    result.update(format=format_name, format_version=version, basis=basis)
    result["status"] = "identified" if format_name is not None else "unknown"
    result["scope"] = {
        "bytes_read": len(prefix),
        "byte_limit": _PROBE_BYTES,
        "complete_file_sample": complete,
        "validation": "generic recognition only",
    }
    if path.suffix:
        result["extension_hint"] = path.suffix.casefold()
    return result


def _classify(prefix: bytes, extension: str, total_size: int) -> tuple[str | None, str | None, str]:
    if prefix.startswith(b"SQLite format 3\x00"):
        if len(prefix) < 100:
            return "sqlite", "3", "SQLite signature; full 100-byte header is unavailable."
        page_size = int.from_bytes(prefix[16:18], "big")
        if not (page_size == 1 or 512 <= page_size <= 32768 and page_size & (page_size - 1) == 0):
            return "sqlite", "3", "SQLite signature; the header page size is invalid."
        return "sqlite", "3", "SQLite signature and a plausible header page size."
    if prefix.startswith(b"bplist") and prefix[6:8].isdigit():
        return "plist", prefix[6:8].decode("ascii"), "Binary property-list signature and header version."
    if plausible_zip_header(prefix):
        return "zip", None, "Plausible ZIP record header."
    if prefix.startswith(b"\x1f\x8b\x08") and len(prefix) >= 10 and not prefix[3] & 0xE0:
        return "gzip", None, "GZIP magic, deflate method and reserved flag bits."
    if prefix.startswith(XZ_MAGIC) and len(prefix) >= 12:
        flags = prefix[6:8]
        if flags[0] == 0 and not flags[1] & 0xF0 and zlib.crc32(flags) == int.from_bytes(prefix[8:12], "little"):
            return "xz", None, "XZ stream signature, flags and header checksum."
    if cpio_variant := cpio_identification(prefix):
        return "cpio", cpio_variant, "CPIO archive header signature."

    if len(prefix) >= tarfile.BLOCKSIZE:
        header = prefix[:tarfile.BLOCKSIZE]
        try:
            tarfile.TarInfo.frombuf(header, "utf-8", "surrogateescape")
        except tarfile.EOFHeaderError:
            if extension == ".tar" and prefix[:1024] == bytes(1024):
                return "tar", None, "TAR extension and two empty end-of-archive blocks."
        except tarfile.HeaderError:
            pass
        else:
            version = "ustar" if header[257:263] == b"ustar\x00" else None
            return "tar", version, "TAR member header and checksum."

    image = detect_image(prefix, total_size=total_size)
    if image is not None:
        return "img", None, f"{image} disk or filesystem header."

    text = _decode_text(prefix, complete=len(prefix) == total_size)
    if text is not None:
        return _classify_text(text, extension, complete=len(prefix) == total_size)
    return None, None, "No supported common header was recognized."


def _decode_text(prefix: bytes, *, complete: bool) -> str | None:
    if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8-sig"
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(prefix, final=complete)
    except UnicodeError:
        return None
    return None if "\x00" in text else text


def _classify_text(
    text: str, extension: str, *, complete: bool
) -> tuple[str | None, str | None, str]:
    stripped = text.lstrip()
    version = _XML_VERSION.match(stripped)
    root = _xml_root(stripped)
    if root == "plist":
        return "plist", None, "XML property-list root element."
    if version or root:
        return "xml", version[1] if version else None, "XML declaration or opening element."
    if _JSON_START.match(stripped):
        return "json", None, "JSON object or array opening syntax."
    if extension == ".json" and complete:
        try:
            json.loads(text)
        except (ValueError, RecursionError):
            pass
        else:
            return "json", None, "JSON extension and a parseable top-level value."
    if _has_delimited_rows(text, complete=complete):
        return "csv", None, "Multiple sample rows with consistent delimiter and field counts."
    return None, None, "No supported common header was recognized."


def _xml_root(text: str) -> str | None:
    # Skip declarations without parsing DTDs or resolving entities.
    for _ in range(32):
        for token, ending in (("<?", "?>"), ("<!--", "-->"), ("<!DOCTYPE", ">")):
            if text.startswith(token):
                end = text.find(ending, len(token))
                if end == -1:
                    return None
                text = text[end + len(ending):].lstrip()
                break
        else:
            match = _TAG_NAME.match(text)
            return match[1] if match else None
    return None


def _has_delimited_rows(text: str, *, complete: bool) -> bool:
    sample = text if complete else text.rpartition("\n")[0]
    for delimiter in (",", ";", "\t"):
        if delimiter not in sample:
            continue
        try:
            rows = csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter, strict=True)
            widths = [len(row) for row in islice((row for row in rows if row), 4)]
        except csv.Error:
            continue
        if len(widths) >= 2 and widths[0] > 1 and len(set(widths)) == 1:
            return True
    return False
