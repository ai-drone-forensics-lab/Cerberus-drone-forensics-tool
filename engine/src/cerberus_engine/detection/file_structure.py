"""Check complete file structures using format-level rules."""

import base64
import io
import json
import plistlib
import re
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing
from typing import BinaryIO
from xml.parsers import expat

from ..evidence.format_probe import _PROBE_BYTES, _XML_VERSION, _classify, _decode_text
from ..evidence.ileapp_file_seeker import _ArchiveReader
from ..evidence.limits import MAX_ARCHIVE_METADATA_BYTES, ResourceLimitError, check_entry_limit


_DOCUMENT_LIMIT = 8 * 1024 * 1024
_GZIP_LIMIT = 64 * 1024 * 1024
_GZIP_MEMBER_LIMIT = 4096
_ZIP_LIMIT = 256 * 1024 * 1024
_PLIST_OBJECT_LIMIT = 100_000
_PLIST_REFERENCE_LIMIT = 300_000
_CHUNK_BYTES = 64 * 1024
_ULOG_MAGIC = b"ULog\x01\x12\x35"
_ULOG_HEADER_BYTES = 16
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"
_ZIP_END_MAGIC = b"PK\x05\x06"
_ZIP_DESCRIPTOR_MAGIC = b"PK\x07\x08"
_ZIP_END = struct.Struct("<4s4H2IH")
_ZIP_LOCAL = struct.Struct("<4s5H3I2H")
_ZIP_DESCRIPTOR = struct.Struct("<3I")
_ZIP_FLAGS = 0x80E
_PLIST_TRAILER = struct.Struct(">6xBBQQQ")
_PLIST_VALUE_TAGS = frozenset(("array", "dict", "string", "integer", "real", "true", "false", "data", "date"))
_PLIST_XML_START = re.compile(r"(?:<plist(?=[\s/>]|\Z)|<!DOCTYPE\s+plist(?=[\s\[>]|\Z))")


def check_file_structure(stream: BinaryIO, size: int) -> tuple[str | None, str | None, str, str]:
    """Return the format, format version, structural status, and reason."""
    prefix = stream.read(min(size, _PROBE_BYTES))
    if prefix.startswith(_ULOG_MAGIC):
        if len(prefix) < _ULOG_HEADER_BYTES:
            return "ulog", None, "INVALID", "The ULog file header is truncated."
        return "ulog", str(prefix[7]), "UNVERIFIED", "The ULog header is present. Record structure remains unverified."
    if prefix.startswith(b"\x1f\x8b\x08"):
        return "gzip", None, *_check_gzip(stream, prefix, size)
    if prefix.startswith((_ZIP_LOCAL_MAGIC, _ZIP_END_MAGIC)):
        return "zip", None, *_check_zip(stream, size)
    if prefix.startswith(_ZIP_DESCRIPTOR_MAGIC):
        return "zip", None, "UNVERIFIED", "Spanned ZIP archives are outside the structural check scope."
    if prefix.startswith(b"bplist") and len(prefix) < 8:
        return "plist", None, "INVALID", "The binary plist header is truncated."

    format_name, version, _ = _classify(prefix, "", size)
    if format_name == "sqlite":
        return format_name, version, *_check_sqlite(stream, prefix, size)
    sample = None
    if format_name in (None, "xml") or (format_name == "plist" and version is None):
        sample = _decode_text(prefix, complete=len(prefix) == size)
        if sample is not None and _is_xml_plist_header(sample):
            format_name, version = "plist", None
    if format_name not in ("json", "xml", "plist"):
        return format_name, version, "UNVERIFIED", "No full structural check is available for this format."
    if size > _DOCUMENT_LIMIT:
        return format_name, version, "UNVERIFIED", "The document exceeds the 8 MiB structural check limit."
    if format_name == "xml" and version == "1.1":
        return format_name, version, "UNVERIFIED", "The structural XML check supports XML 1.0."
    if format_name == "plist" and version is None:
        declaration = _XML_VERSION.match(sample.lstrip()) if sample is not None else None
        if declaration is not None and declaration[1] == "1.1":
            return format_name, None, "UNVERIFIED", "The structural XML plist check supports XML 1.0."

    document = _read_complete(stream, size)
    if format_name == "json":
        return format_name, version, *_check_json(document)
    if format_name == "plist":
        return format_name, *_check_plist(document, version)
    return format_name, version, *_check_xml(document)


def _read_complete(stream: BinaryIO, size: int) -> bytes:
    stream.seek(0)
    content = stream.read(size + 1)
    if len(content) != size:
        raise OSError("The file size changed during structural inspection.")
    return content


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _check_json(document: bytes) -> tuple[str, str]:
    try:
        json.loads(document, parse_int=str, parse_float=str, parse_constant=_reject_json_constant)
    except RecursionError:
        return "UNVERIFIED", "The JSON nesting exceeds the parser's structural check limit."
    except ValueError:
        return "INVALID", "The file does not contain a complete JSON document."
    return "VALID", "The entire file contains one syntactically valid JSON document."


class _UnsupportedXmlDeclaration(Exception):
    pass


def _reject_xml_doctype(*_args: object) -> None:
    raise _UnsupportedXmlDeclaration


def _check_xml(document: bytes) -> tuple[str, str]:
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = _reject_xml_doctype
    try:
        parser.Parse(document, True)
    except _UnsupportedXmlDeclaration:
        return "UNVERIFIED", "XML document type declarations are outside the structural check scope."
    except (LookupError, ValueError):
        return "UNVERIFIED", "The XML encoding could not be checked by the XML parser."
    except expat.ExpatError:
        return "INVALID", "The file does not contain a complete well-formed XML document."
    return "VALID", "The entire file contains one well-formed XML document."


def _is_xml_plist_header(sample: str) -> bool:
    for _ in range(32):
        sample = sample.lstrip()
        if sample.startswith("<?"):
            start, ending = 2, "?>"
        elif sample.startswith("<!--"):
            start, ending = 4, "-->"
        else:
            return bool(_PLIST_XML_START.match(sample))
        close = sample.find(ending, start)
        if close < 0:
            return False
        sample = sample[close + len(ending):]
    return False


class _PlistDictionary(dict):
    def __setitem__(self, key, value):
        if not isinstance(key, str) or key in self:
            raise ValueError("A property list dictionary has a non-string or duplicate key.")
        super().__setitem__(key, value)


def _check_plist(document: bytes, version: str | None) -> tuple[str | None, str, str]:
    try:
        if version is not None:
            if version != "00":
                return version, "UNVERIFIED", "The binary plist version is outside the structural check scope."
            _check_binary_plist(document)
            fmt = plistlib.FMT_BINARY
        else:
            version, checked = _check_xml_plist(document)
            if not checked:
                return version, "UNVERIFIED", "The XML plist version is outside the structural check scope."
            fmt = plistlib.FMT_XML
        plistlib.loads(document, fmt=fmt, dict_type=_PlistDictionary)
    except (NotImplementedError, ResourceLimitError) as error:
        return version, "UNVERIFIED", str(error)
    except RecursionError:
        return version, "UNVERIFIED", "The nesting exceeds the property list structural check limit."
    except (ValueError, TypeError, LookupError, OverflowError, expat.ExpatError, struct.error):
        return version, "INVALID", "The file does not contain a complete, structurally valid property list."
    return version, "VALID", "The complete property list structure and values passed validation."


def _check_xml_plist(document: bytes) -> tuple[str | None, bool]:
    from defusedxml import ElementTree
    from defusedxml.common import DefusedXmlException

    try:
        events = ElementTree.iterparse(
            io.BytesIO(document), events=("start",), forbid_dtd=False, forbid_entities=True, forbid_external=True,
        )
        for count, _ in enumerate(events, start=1):
            if count > _PLIST_OBJECT_LIMIT:
                raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "The XML plist exceeds the element count limit.")
        root = events.root
    except DefusedXmlException as error:
        raise NotImplementedError("XML plist entity declarations are outside the structural check scope.") from error
    except ElementTree.ParseError as error:
        raise ValueError("The XML plist is malformed.") from error
    version = root.get("version")
    if version not in (None, "1.0"):
        return version, False
    if root.tag != "plist" or len(root) != 1 or root[0].tag not in _PLIST_VALUE_TAGS:
        raise ValueError("An XML plist must contain one root value.")
    if root.attrib.keys() - {"version"}:
        raise ValueError("The XML plist root has unsupported attributes.")
    for element in root.iter():
        if element.tail and element.tail.strip():
            raise ValueError("An XML plist value has trailing text.")
        if element is not root and element.attrib:
            raise ValueError("An XML plist value has attributes.")
        if element.tag in ("plist", "dict", "array", "true", "false") and (element.text or "").strip():
            raise ValueError("An XML plist container or boolean has text content.")
        if element.tag == "dict":
            if len(element) % 2 or any(
                child.tag != "key" if index % 2 == 0 else child.tag not in _PLIST_VALUE_TAGS
                for index, child in enumerate(element)
            ):
                raise ValueError("An XML plist dictionary does not contain key-value pairs.")
        elif element.tag == "array":
            if any(child.tag not in _PLIST_VALUE_TAGS for child in element):
                raise ValueError("An XML plist array contains an invalid value.")
        elif element is not root and len(element):
            raise ValueError("An XML plist scalar contains another element.")
        if element.tag == "data":
            base64.b64decode("".join((element.text or "").split()), validate=True)
    return version, True


def _check_binary_plist(document: bytes) -> None:
    if len(document) < 8 + 1 + _PLIST_TRAILER.size:
        raise ValueError("The binary plist is too short for an object table and trailer.")
    trailer = len(document) - _PLIST_TRAILER.size
    offset_width, ref_width, count, root, table = _PLIST_TRAILER.unpack_from(document, trailer)
    if (not 1 <= offset_width <= 8 or not 1 <= ref_width <= 8 or not 0 <= root < count
            or table < 9 or table + count * offset_width != trailer):
        raise ValueError("The binary plist offset table or trailer is inconsistent.")
    if count > _PLIST_OBJECT_LIMIT:
        raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "The binary plist exceeds the object count limit.")
    offsets = [
        int.from_bytes(document[position:position + offset_width], "big")
        for position in range(table, trailer, offset_width)
    ]
    ordered = sorted((offset, index) for index, offset in enumerate(offsets))
    if ordered[0][0] < 8 or ordered[-1][0] >= table or len(set(offsets)) != count:
        raise ValueError("Binary plist object offsets overlap or are outside the object table.")
    ends = [offset for offset, _ in ordered[1:]] + [table]
    graph = {}
    references = 0
    for (offset, index), end in zip(ordered, ends):
        position, size, ref_count = _binary_plist_body(document, offset, end, ref_width)
        if position + size > end:
            raise ValueError("A binary plist object exceeds its object-table boundary.")
        if ref_count:
            references += ref_count
            if references > _PLIST_REFERENCE_LIMIT:
                raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "The binary plist exceeds the object reference limit.")
            children = tuple(
                int.from_bytes(document[ref:ref + ref_width], "big")
                for ref in range(position, position + size, ref_width)
            )
            if any(child >= count for child in children):
                raise ValueError("A binary plist object refers outside the object table.")
            graph[index] = children
    _check_plist_cycles(graph)


def _binary_plist_body(document: bytes, offset: int, end: int, ref_width: int) -> tuple[int, int, int]:
    token = document[offset]
    high, low = token & 0xF0, token & 0x0F
    position = offset + 1
    if token in (0x00, 0x08, 0x09, 0x0F):
        return position, 0, 0
    if high == 0x10:
        return position, 1 << low, 0
    if token in (0x22, 0x23, 0x33):
        return position, 4 if token == 0x22 else 8, 0
    if high == 0x80:
        return position, low + 1, 0
    if high not in (0x40, 0x50, 0x60, 0xA0, 0xD0):
        raise NotImplementedError("The binary plist contains an unsupported object type.")
    if low == 15:
        if position >= end or document[position] not in (0x10, 0x11, 0x12, 0x13):
            raise ValueError("A binary plist object has an invalid extended length.")
        width = 1 << (document[position] & 0xF)
        position += 1
        if position + width > end:
            raise ValueError("A binary plist object length is truncated.")
        low = int.from_bytes(document[position:position + width], "big")
        position += width
    if high == 0xA0:
        return position, low * ref_width, low
    if high == 0xD0:
        return position, 2 * low * ref_width, 2 * low
    return position, 2 * low if high == 0x60 else low, 0


def _check_plist_cycles(graph: dict[int, tuple[int, ...]]) -> None:
    active = set()
    done = set()
    for root in graph:
        pending = [(root, False)]
        while pending:
            node, leaving = pending.pop()
            if node in done:
                continue
            if leaving:
                active.remove(node)
                done.add(node)
                continue
            if node in active:
                raise ValueError("The binary plist object graph contains a cycle.")
            if node not in graph:
                continue
            active.add(node)
            pending.append((node, True))
            pending.extend((child, False) for child in graph[node])


def _check_sqlite(stream: BinaryIO, prefix: bytes, size: int) -> tuple[str, str]:
    if len(prefix) < 100:
        return "INVALID", "The SQLite database header is truncated."
    page_size = int.from_bytes(prefix[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1):
        return "INVALID", "The SQLite database header declares an invalid page size."
    if size < page_size or size % page_size:
        return "INVALID", "The SQLite database ends inside a page."

    page_count = int.from_bytes(prefix[28:32], "big")
    # The header page count is authoritative only when the change counters agree.
    if page_count and prefix[24:28] == prefix[92:96] and page_count * page_size != size:
        return "INVALID", "The SQLite database size differs from its header page count."
    if 2 in prefix[18:20]:
        return "UNVERIFIED", "This SQLite database uses WAL mode, which requires a separate snapshot check."
    if size > _DOCUMENT_LIMIT:
        return "UNVERIFIED", "The SQLite database exceeds the 8 MiB structural check limit."

    content = _read_complete(stream, size)
    remaining_steps = 1000

    def check_progress() -> int:
        nonlocal remaining_steps
        remaining_steps -= 1
        return int(remaining_steps <= 0)

    try:
        with closing(sqlite3.connect(":memory:")) as db:
            if not hasattr(db, "deserialize"):
                return "UNVERIFIED", "The SQLite runtime cannot check an in-memory snapshot."
            db.deserialize(content)
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(check_progress, 1000)
            result = db.execute("PRAGMA integrity_check(1)").fetchone()
    except sqlite3.Error as error:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_FORMAT):
            return "INVALID", "SQLite reported corruption in the standalone database."
        return "UNVERIFIED", "SQLite could not finish the standalone database integrity check."
    if result != ("ok",):
        return "INVALID", "SQLite reported an integrity error in the standalone database."
    return "VALID", "The standalone database passed SQLite's integrity check."


def _check_gzip(stream: BinaryIO, prefix: bytes, size: int) -> tuple[str, str]:
    if len(prefix) < 10 or prefix[3] & 0xE0:
        return "INVALID", "The GZIP header is truncated or contains invalid flags."
    if size > _GZIP_LIMIT:
        return "UNVERIFIED", "The compressed file exceeds the 64 MiB GZIP structural check limit."
    stream.seek(0)
    expanded = 0
    members = 0
    decoder = zlib.decompressobj(wbits=31)
    pending = stream.read(_CHUNK_BYTES)
    try:
        while pending:
            expanded += len(decoder.decompress(pending, min(_CHUNK_BYTES, _GZIP_LIMIT - expanded + 1)))
            if expanded > _GZIP_LIMIT:
                return "UNVERIFIED", "The expanded data exceeds the 64 MiB GZIP structural check limit."
            if not decoder.eof:
                pending = decoder.unconsumed_tail or stream.read(_CHUNK_BYTES)
                continue

            members += 1
            pending = decoder.unused_data.lstrip(b"\0")
            while not pending and (padding := stream.read(_CHUNK_BYTES)):
                pending = padding.lstrip(b"\0")
            if not pending:
                return "VALID", "Every GZIP member header, payload and trailer passed validation."
            if members == _GZIP_MEMBER_LIMIT:
                return "UNVERIFIED", "The GZIP member count exceeds the structural check limit."
            decoder = zlib.decompressobj(wbits=31)
    except zlib.error:
        return "INVALID", "A GZIP member header, payload or trailer is malformed."
    return "INVALID", "The GZIP stream ends inside a member."


def _zip_end_record(stream: BinaryIO, size: int) -> tuple[int, int, int, int]:
    window = min(size, _ZIP_END.size + 65535)
    stream.seek(size - window)
    tail = stream.read(window)
    end = len(tail)
    while (offset := tail.rfind(_ZIP_END_MAGIC, 0, end)) >= 0:
        end = offset
        if offset + _ZIP_END.size > len(tail):
            continue
        _, disk, directory_disk, disk_members, members, length, origin, comment = _ZIP_END.unpack_from(tail, offset)
        if offset + _ZIP_END.size + comment != len(tail):
            continue
        if _ZIP_END_MAGIC in tail[offset + _ZIP_END.size:]:
            raise NotImplementedError("An embedded end signature in the ZIP comment is outside the structural check scope.")
        if disk or directory_disk or disk_members != members:
            raise NotImplementedError("Spanned ZIP archives are outside the structural check scope.")
        if members == 0xFFFF or length == 0xFFFFFFFF or origin == 0xFFFFFFFF:
            raise NotImplementedError("ZIP64 archives are outside the structural check scope.")
        end_offset = size - window + offset
        if end_offset >= 20:
            stream.seek(end_offset - 20)
            if stream.read(4) == b"PK\x06\x07":
                raise NotImplementedError("ZIP64 archives are outside the structural check scope.")
        return end_offset, length, origin, members
    raise zipfile.BadZipFile("ZIP end record or comment is missing or truncated.")


def _check_zip_directory(stream: BinaryIO, start: int, length: int, members: int) -> None:
    if length > MAX_ARCHIVE_METADATA_BYTES:
        raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "The ZIP central directory exceeds the structural check limit.")
    stream.seek(start)
    cursor = 0
    count = 0
    while cursor < length:
        if length - cursor < 46:
            raise zipfile.BadZipFile("The ZIP central directory ends inside a header.")
        header = stream.read(46)
        if len(header) != 46 or not header.startswith(b"PK\x01\x02"):
            raise zipfile.BadZipFile("A ZIP central directory header is missing or malformed.")
        names, extra, comment = struct.unpack_from("<3H", header, 28)
        attributes = names + extra + comment
        cursor += 46 + attributes
        if cursor > length:
            raise zipfile.BadZipFile("A ZIP central directory record exceeds its declared length.")
        stream.seek(attributes, 1)
        count += 1
        check_entry_limit(count)
    if count != members:
        raise zipfile.BadZipFile("The ZIP central directory member count disagrees with the end record.")


def _check_zip(stream: BinaryIO, size: int) -> tuple[str, str]:
    if size > _ZIP_LIMIT:
        return "UNVERIFIED", "The ZIP file exceeds the 256 MiB structural check limit."
    try:
        end, length, origin, count = _zip_end_record(stream, size)
        start = end - length
        if start < origin:
            raise zipfile.BadZipFile("The ZIP central directory lies outside its declared bounds.")
        _check_zip_directory(stream, start, length, count)
        reader = _ArchiveReader(stream, cumulative=True)
        with zipfile.ZipFile(reader) as archive:
            if archive.start_dir != start or len(archive.filelist) != count:
                raise zipfile.BadZipFile("The ZIP central directory could not be read at its declared location.")
            reader.limit = None
            members = sorted(archive.infolist(), key=lambda member: member.header_offset)
            if sum(member.file_size for member in members) > _ZIP_LIMIT:
                return "UNVERIFIED", "The expanded ZIP data exceeds the 256 MiB structural check limit."
            first = members[0].header_offset if members else start
            unverified = "Bytes precede the first ZIP record and have no verified structure." if first else None
            boundaries = [member.header_offset for member in members[1:]] + [start]
            for member, boundary in zip(members, boundaries):
                reason = _check_zip_member(stream, member, boundary)
                if reason:
                    unverified = reason
    except (NotImplementedError, ResourceLimitError) as error:
        return "UNVERIFIED", str(error)
    except (zipfile.BadZipFile, UnicodeError, zlib.error, struct.error) as error:
        return "INVALID", error.args[0] if isinstance(error, zipfile.BadZipFile) else "A ZIP member could not be decoded."
    if unverified:
        return "UNVERIFIED", unverified
    return "VALID", "The ZIP directory, member boundaries, and payload CRCs passed validation."


def _check_zip_member(stream: BinaryIO, member: zipfile.ZipInfo, boundary: int) -> str | None:
    if member.volume:
        return "A split ZIP member is outside the structural check scope."
    if member.header_offset < 0 or boundary - member.header_offset < _ZIP_LOCAL.size:
        raise zipfile.BadZipFile("ZIP member headers overlap or lie outside the member area.")
    stream.seek(member.header_offset)
    magic, _, flags, method, _, _, crc, compressed, expanded, name_size, extra_size = _ZIP_LOCAL.unpack(
        stream.read(_ZIP_LOCAL.size)
    )
    if magic != _ZIP_LOCAL_MAGIC or (flags, method) != (member.flag_bits, member.compress_type):
        raise zipfile.BadZipFile("A ZIP local header disagrees with the central directory.")
    if stream.tell() + name_size + extra_size + member.compress_size > boundary:
        raise zipfile.BadZipFile("The ZIP member ends outside its data boundary.")
    name = stream.read(name_size).decode("utf-8" if flags & 0x800 else "cp437")
    if name != member.orig_filename:
        raise zipfile.BadZipFile("A ZIP local member name disagrees with the central directory.")
    stream.seek(extra_size, 1)
    data_offset = stream.tell()
    data_end = data_offset + member.compress_size
    if compressed == 0xFFFFFFFF or expanded == 0xFFFFFFFF:
        return "A ZIP64 member is outside the structural check scope."
    if flags & 8:
        stream.seek(data_end)
        descriptor = stream.read(min(boundary - data_end, _ZIP_DESCRIPTOR.size + 4))
        expected = (member.CRC, member.compress_size, member.file_size)
        if any(value not in (0, declared) for value, declared in zip((crc, compressed, expanded), expected)):
            raise zipfile.BadZipFile("A ZIP member's local size or CRC disagrees with the central directory.")
        positions = (4, 0) if descriptor.startswith(_ZIP_DESCRIPTOR_MAGIC) else (0,)
        position = next((position for position in positions
                         if len(descriptor) >= position + _ZIP_DESCRIPTOR.size
                         and _ZIP_DESCRIPTOR.unpack_from(descriptor, position) == expected), None)
        if position is None:
            raise zipfile.BadZipFile("A ZIP member data descriptor is missing or inconsistent.")
        data_end += position + _ZIP_DESCRIPTOR.size
    elif (crc, compressed, expanded) != (member.CRC, member.compress_size, member.file_size):
        raise zipfile.BadZipFile("A ZIP member's local size or CRC disagrees with the central directory.")
    if flags & ~_ZIP_FLAGS or method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return "An encrypted or unsupported ZIP member could not be structurally verified."
    stream.seek(data_offset)
    _check_zip_payload(stream, member)
    if data_end != boundary:
        return "Bytes between ZIP records have no verified structure."
    return None


def _check_zip_payload(stream: BinaryIO, member: zipfile.ZipInfo) -> None:
    decoder = zlib.decompressobj(wbits=-15) if member.compress_type == zipfile.ZIP_DEFLATED else None
    remaining = member.compress_size
    expanded = crc = 0
    while remaining:
        pending = stream.read(min(remaining, _CHUNK_BYTES))
        if not pending:
            raise zipfile.BadZipFile("A ZIP member payload is truncated.")
        remaining -= len(pending)
        while pending:
            if decoder is None:
                data, pending = pending, b""
            else:
                data = decoder.decompress(pending, min(_CHUNK_BYTES, member.file_size - expanded + 1))
                if decoder.eof and (remaining or decoder.unused_data):
                    raise zipfile.BadZipFile("A ZIP member continues past the end of its DEFLATE stream.")
                pending = decoder.unconsumed_tail
            expanded += len(data)
            if expanded > member.file_size:
                raise zipfile.BadZipFile("A ZIP member expands past its declared size.")
            crc = zlib.crc32(data, crc)
    if (decoder is not None and not decoder.eof) or (expanded, crc) != (member.file_size, member.CRC):
        raise zipfile.BadZipFile("A ZIP member is truncated or fails its size or CRC check.")
