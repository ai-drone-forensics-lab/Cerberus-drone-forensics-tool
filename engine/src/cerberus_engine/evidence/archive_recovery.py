"""Verify standalone XZ streams and complete members of interrupted ZIP writes."""

import io
import lzma
import os
import struct
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from .limits import MAX_ARCHIVE_METADATA_BYTES, ResourceLimitError, check_entry_limit


_CHUNK_SIZE = 64 * 1024
_MAX_COMPRESSED_BYTES = 1 << 30
_MAX_EXPANDED_BYTES = 1 << 30
_XZ_MEMORY_LIMIT = 128 << 20
_LOCAL_SIGNATURE = b"PK\x03\x04"
_DESCRIPTOR_SIGNATURE = b"PK\x07\x08"
_DIRECTORY_SIGNATURES = {b"PK\x01\x02", b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07"}
_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
_DESCRIPTOR = struct.Struct("<3I")
_ZIP64_DESCRIPTOR = struct.Struct("<IQQ")
_EXTRA_HEADER = struct.Struct("<HH")
_ZIP64_SIZE = 0xFFFFFFFF
_STREAM_DESCRIPTOR = 0x0008
_UTF8_NAME = 0x0800
_SUPPORTED_FLAGS = 0x0006 | _STREAM_DESCRIPTOR | _UTF8_NAME
_STORED = 0
_DEFLATE = 8


@dataclass(frozen=True, slots=True)
class RecoveredZipMember:
    name: str
    header_offset: int
    data_offset: int
    compressed_size: int
    size: int
    crc32: int
    compression_method: int
    flags: int
    end_offset: int

    @property
    def is_directory(self) -> bool:
        return self.name.endswith(("/", "\\"))


@dataclass(frozen=True, slots=True)
class ZipRecovery:
    members: tuple[RecoveredZipMember, ...]
    boundary_offset: int
    boundary_reason: str


class _ZipBoundary(ValueError):
    """The next local record cannot be verified."""


class _ChunkReader(io.RawIOBase):
    def __init__(self, chunks: Iterator[bytes]):
        super().__init__()
        self.chunks = chunks
        self.pending = memoryview(b"")

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int:
        if not self.pending:
            self.pending = memoryview(next(self.chunks, b""))
        size = min(len(self.pending), len(buffer))
        buffer[:size] = self.pending[:size]
        self.pending = self.pending[size:]
        return size


def _container_size(source: BinaryIO) -> int:
    size = os.fstat(source.fileno()).st_size
    if size > _MAX_COMPRESSED_BYTES:
        raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "Archive exceeds the compressed recovery size limit.")
    return size


def _check_expanded_size(size: int, maximum: int) -> None:
    if size > maximum:
        raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "Archive exceeds the expanded recovery size limit.")


def _read_chunk(source: BinaryIO, end: int, maximum: int = _CHUNK_SIZE) -> bytes:
    return source.read(max(0, min(maximum, end - source.tell())))


def _xz_chunks(source: BinaryIO, container_end: int) -> Iterator[bytes]:
    pending = _read_chunk(source, container_end)
    if not pending:
        raise EOFError("XZ input has no stream.")
    expanded_size = 0
    stream_count = 0
    while pending:
        stream_count += 1
        check_entry_limit(stream_count)
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=_XZ_MEMORY_LIMIT)
        while not decoder.eof:
            if decoder.needs_input and not pending:
                pending = _read_chunk(source, container_end)
                if not pending:
                    raise EOFError("XZ stream ended before its integrity check and footer.")
            try:
                chunk = decoder.decompress(pending, max_length=_CHUNK_SIZE)
            except lzma.LZMAError as error:
                if str(error) == "Memory usage limit exceeded":
                    raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "XZ decoder exceeds the memory limit.") from error
                raise
            pending = b""
            expanded_size += len(chunk)
            _check_expanded_size(expanded_size, _MAX_EXPANDED_BYTES)
            if chunk:
                yield chunk
        if decoder.check == lzma.CHECK_NONE or not lzma.is_check_supported(decoder.check):
            raise lzma.LZMAError("XZ stream has no supported integrity check.")

        pending = decoder.unused_data
        padding = 0
        while True:
            if not pending:
                pending = _read_chunk(source, container_end)
                if not pending:
                    break
            data = pending.lstrip(b"\0")
            padding += len(pending) - len(data)
            pending = data
            if pending:
                break
        if padding % 4:
            raise lzma.LZMAError("XZ stream padding must be a multiple of four bytes.")


@contextmanager
def open_xz(path: Path) -> Iterator[BinaryIO]:
    """Stream XZ output and reject missing checks, invalid footers, and trailing data."""
    with path.open("rb") as source:
        container_end = _container_size(source)
        with io.BufferedReader(_ChunkReader(_xz_chunks(source, container_end))) as stream:
            yield stream


def _zip_chunks(
    source: BinaryIO, method: int, compressed_size: int | None, *, container_end: int | None = None,
) -> Iterator[bytes]:
    data_end = source.tell() + compressed_size if compressed_size is not None else None
    read_end = data_end if data_end is not None else container_end
    assert read_end is not None
    if method == _STORED:
        assert data_end is not None
        while source.tell() < data_end:
            chunk = _read_chunk(source, data_end)
            if not chunk:
                raise _ZipBoundary("truncated_payload")
            yield chunk
        return

    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    pending = b""
    while not decoder.eof:
        if not pending:
            pending = _read_chunk(source, read_end)
        try:
            chunk = decoder.decompress(pending, _CHUNK_SIZE)
        except zlib.error as error:
            raise _ZipBoundary("invalid_deflate_payload") from error
        if not pending and not chunk and not decoder.eof:
            raise _ZipBoundary("truncated_payload")
        pending = decoder.unconsumed_tail
        if chunk:
            yield chunk
    source.seek(-len(decoder.unused_data), io.SEEK_CUR)
    if data_end is not None and source.tell() != data_end:
        raise _ZipBoundary("compressed_size_mismatch")


def _zip_size_and_crc(
    chunks: Iterator[bytes], maximum: int, expected_size: int | None,
) -> tuple[int, int]:
    size = crc = 0
    for chunk in chunks:
        size += len(chunk)
        _check_expanded_size(size, maximum)
        if expected_size is not None and size > expected_size:
            raise _ZipBoundary("uncompressed_size_mismatch")
        crc = zlib.crc32(chunk, crc)
    if expected_size is not None and size != expected_size:
        raise _ZipBoundary("uncompressed_size_mismatch")
    return size, crc


def _zip64_sizes(extra: bytes, size: int, compressed_size: int) -> tuple[int, int, bool]:
    if _ZIP64_SIZE not in (size, compressed_size):
        return size, compressed_size, False
    offset = 0
    while offset + _EXTRA_HEADER.size <= len(extra):
        field_type, field_length = _EXTRA_HEADER.unpack_from(extra, offset)
        offset += _EXTRA_HEADER.size
        field_end = offset + field_length
        if field_end > len(extra):
            break
        if field_type == 1:
            field_offset = offset
            sizes = []
            for declared_size in (size, compressed_size):
                if declared_size == _ZIP64_SIZE:
                    if field_offset + 8 > field_end:
                        raise _ZipBoundary("truncated_zip64_sizes")
                    declared_size = struct.unpack_from("<Q", extra, field_offset)[0]
                    field_offset += 8
                sizes.append(declared_size)
            return sizes[0], sizes[1], True
        offset = field_end
    raise _ZipBoundary("missing_zip64_sizes")


def _read_descriptor(
    source: BinaryIO, descriptor: struct.Struct, values: tuple[int, int, int], container_end: int,
) -> None:
    start = source.tell()
    data = _read_chunk(source, container_end, len(_DESCRIPTOR_SIGNATURE) + descriptor.size)
    offsets = [0]
    if data.startswith(_DESCRIPTOR_SIGNATURE):
        offsets.append(len(_DESCRIPTOR_SIGNATURE))
    matches = [offset for offset in offsets if len(data) >= offset + descriptor.size
               and descriptor.unpack_from(data, offset) == values]
    if not matches:
        reason = "truncated_data_descriptor" if len(data) < descriptor.size else "data_descriptor_mismatch"
        raise _ZipBoundary(reason)
    if len(matches) != 1:
        raise _ZipBoundary("ambiguous_data_descriptor")
    source.seek(start + matches[0] + descriptor.size)


def _scan_stored_descriptor(
    source: BinaryIO, descriptor: struct.Struct, maximum: int, container_end: int,
) -> tuple[int, int]:
    # Stored data has no codec end marker. A signed descriptor supplies a
    # boundary only when its two sizes and CRC match the entire skipped prefix.
    start = source.tell()
    descriptor_size = len(_DESCRIPTOR_SIGNATURE) + descriptor.size
    buffered = b""
    size = crc = 0
    while chunk := _read_chunk(source, container_end):
        window = buffered + chunk
        scan_end = max(0, len(window) - descriptor_size + 1)
        cursor = 0
        while (position := window.find(_DESCRIPTOR_SIGNATURE, cursor)) != -1 and position < scan_end:
            size += position - cursor
            _check_expanded_size(size, maximum)
            crc = zlib.crc32(window[cursor:position], crc)
            if descriptor.unpack_from(window, position + len(_DESCRIPTOR_SIGNATURE)) == (crc, size, size):
                source.seek(start + size + descriptor_size)
                return size, crc
            crc = zlib.crc32(window[position:position + 1], crc)
            size += 1
            cursor = position + 1
        crc = zlib.crc32(window[cursor:scan_end], crc)
        size += scan_end - cursor
        _check_expanded_size(size, maximum)
        buffered = window[scan_end:]
    raise _ZipBoundary("unverified_stored_descriptor")


def _zip_member_name(data: bytes, flags: int) -> str:
    try:
        name = data.decode("utf-8" if flags & _UTF8_NAME else "cp437")
    except UnicodeDecodeError as error:
        raise _ZipBoundary("invalid_member_name") from error
    parts = name.replace("\\", "/").split("/")
    if (not name or "\0" in name or name.startswith(("/", "\\")) or PureWindowsPath(name).drive
            or ".." in parts or not any(part not in {"", "."} for part in parts)):
        raise _ZipBoundary("unsafe_member_path")
    return name


def _read_zip_member(
    source: BinaryIO, header_offset: int, container_size: int, expanded_limit: int, metadata_limit: int,
) -> RecoveredZipMember:
    header = _read_chunk(source, container_size, _LOCAL_HEADER.size)
    if not header:
        raise _ZipBoundary("missing_zip_end_record")
    if header[:4] in _DIRECTORY_SIGNATURES:
        raise _ZipBoundary("unverified_central_directory")
    if len(header) != _LOCAL_HEADER.size:
        raise _ZipBoundary("truncated_local_header")
    signature, _, flags, method, _, _, header_crc, compressed_size, size, name_length, extra_length = (
        _LOCAL_HEADER.unpack(header)
    )
    if signature != _LOCAL_SIGNATURE:
        raise _ZipBoundary("invalid_local_header")
    if flags & ~_SUPPORTED_FLAGS:
        raise _ZipBoundary("unsupported_zip_flags")
    if method not in {_STORED, _DEFLATE}:
        raise _ZipBoundary("unsupported_compression_method")
    if len(header) + name_length + extra_length > metadata_limit:
        raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "ZIP recovery metadata exceeds the read limit.")
    raw_name = _read_chunk(source, container_size, name_length)
    extra = _read_chunk(source, container_size, extra_length)
    if len(raw_name) != name_length or len(extra) != extra_length:
        raise _ZipBoundary("truncated_local_header")
    name = _zip_member_name(raw_name, flags)
    size, compressed_size, zip64 = _zip64_sizes(extra, size, compressed_size)
    data_offset = source.tell()

    has_descriptor = bool(flags & _STREAM_DESCRIPTOR)
    descriptor = _ZIP64_DESCRIPTOR if zip64 else _DESCRIPTOR
    if has_descriptor and method == _STORED and compressed_size == 0:
        observed_size, crc = _scan_stored_descriptor(source, descriptor, expanded_limit, container_size)
        observed_compressed_size = observed_size
    else:
        if compressed_size > container_size - data_offset:
            raise _ZipBoundary("truncated_payload")
        compressed_length = compressed_size if not has_descriptor or compressed_size else None
        expected_size = size if not has_descriptor or size else None
        chunks = _zip_chunks(source, method, compressed_length, container_end=container_size)
        observed_size, crc = _zip_size_and_crc(chunks, expanded_limit, expected_size)
        observed_compressed_size = source.tell() - data_offset
        if has_descriptor:
            _read_descriptor(source, descriptor, (crc, observed_compressed_size, observed_size), container_size)
    if (header_crc or not has_descriptor) and header_crc != crc:
        raise _ZipBoundary("crc_mismatch")
    if size and size != observed_size:
        raise _ZipBoundary("uncompressed_size_mismatch")
    if name.endswith(("/", "\\")) and observed_size:
        raise _ZipBoundary("nonempty_directory_record")
    return RecoveredZipMember(
        name, header_offset, data_offset, observed_compressed_size, observed_size, crc, method, flags, source.tell(),
    )


def scan_zip_recovery(path: Path) -> ZipRecovery:
    """Verify consecutive local records and stop at the first unknown boundary."""
    members = []
    expanded_size = metadata_size = 0
    with path.open("rb") as source:
        file_size = _container_size(source)
        while True:
            offset = source.tell()
            try:
                member = _read_zip_member(
                    source, offset, file_size, _MAX_EXPANDED_BYTES - expanded_size,
                    MAX_ARCHIVE_METADATA_BYTES - metadata_size,
                )
            except _ZipBoundary as boundary:
                return ZipRecovery(tuple(members), offset, str(boundary))
            check_entry_limit(len(members) + 1)
            members.append(member)
            expanded_size += member.size
            metadata_size += member.end_offset - offset - member.compressed_size
            if metadata_size > MAX_ARCHIVE_METADATA_BYTES:
                raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "ZIP recovery metadata exceeds the read limit.")


def _verified_member_chunks(source: BinaryIO, member: RecoveredZipMember) -> Iterator[bytes]:
    source.seek(member.data_offset)
    size = crc = 0
    for chunk in _zip_chunks(source, member.compression_method, member.compressed_size):
        size += len(chunk)
        if size > member.size:
            raise _ZipBoundary("uncompressed_size_mismatch")
        crc = zlib.crc32(chunk, crc)
        yield chunk
    if size != member.size:
        raise _ZipBoundary("uncompressed_size_mismatch")
    if crc != member.crc32:
        raise _ZipBoundary("crc_mismatch")


@contextmanager
def open_recovered_zip_member(path: Path, member: RecoveredZipMember) -> Iterator[BinaryIO]:
    """Stream and revalidate a member already identified by the local scan."""
    with path.open("rb") as source:
        with io.BufferedReader(_ChunkReader(_verified_member_chunks(source, member))) as stream:
            yield stream
