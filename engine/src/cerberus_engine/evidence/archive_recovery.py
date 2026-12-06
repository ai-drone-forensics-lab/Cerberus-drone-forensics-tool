"""Explicit, bounded recovery of verified members from incomplete ZIP files."""
from dataclasses import dataclass
import struct
import zlib
import lzma


def decompress_xz(data: bytes, *, limit: int = 64 * 1024 * 1024) -> bytes:
    """Decode one complete, checksummed XZ stream within fixed limits."""
    if len(data) > limit:
        raise ValueError('XZ input exceeds recovery limit')
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 * 1024 * 1024)
    payload = decoder.decompress(data, max_length=limit + 1)
    if len(payload) > limit:
        raise ValueError('XZ output exceeds recovery limit')
    if not decoder.eof or decoder.unused_data:
        raise ValueError('XZ stream is incomplete or has trailing data')
    if decoder.check not in (lzma.CHECK_CRC32, lzma.CHECK_CRC64, lzma.CHECK_SHA256):
        raise ValueError('XZ stream has no supported integrity check')
    return payload


@dataclass(frozen=True)
class RecoveredMember:
    name: str
    offset: int
    end_offset: int
    crc32: int
    payload: bytes


def recover_zip_members(data: bytes, *, limit: int = 64 * 1024 * 1024):
    """Return CRC-verified local members and the first unresolved boundary.

    This does not reconstruct missing bytes or certify the entire archive.
    Member names are metadata and must never be used as output paths directly.
    """
    if len(data) > limit:
        raise ValueError('ZIP input exceeds recovery limit')
    members, offset, total = [], 0, 0
    while offset < len(data):
        start = offset
        if data[offset:offset + 4] in (b'PK\x01\x02', b'PK\x05\x06'):
            return members, {'offset': offset, 'reason': 'central_directory_not_certified'}
        if len(data) - offset < 30 or data[offset:offset + 4] != b'PK\x03\x04':
            return members, {'offset': offset, 'reason': 'missing_or_truncated_local_header'}
        _, version, flags, method, _, _, crc, compressed, size, names, extra = struct.unpack_from('<4s5H3I2H', data, offset)
        offset += 30
        if flags & 1 or method not in (0, 8) or compressed == 0xffffffff or size == 0xffffffff:
            return members, {'offset': start, 'reason': 'unsupported_encryption_method_or_zip64'}
        if offset + names + extra > len(data):
            return members, {'offset': start, 'reason': 'truncated_name_or_extra'}
        try:
            name = data[offset:offset + names].decode('utf-8' if flags & 0x800 else 'cp437')
        except UnicodeError:
            return members, {'offset': start, 'reason': 'invalid_member_name'}
        offset += names + extra
        available = limit - total
        try:
            if method == 8:
                stream = zlib.decompressobj(-15)
                region = data[offset:] if flags & 8 else data[offset:offset + compressed]
                payload = stream.decompress(region, available + 1)
                if len(payload) > available:
                    raise ValueError('ZIP output exceeds recovery limit')
                if not stream.eof:
                    return members, {'offset': start, 'name': name, 'reason': 'truncated_deflate_payload'}
                consumed = len(region) - len(stream.unused_data)
                if not flags & 8 and consumed != compressed:
                    return members, {'offset': start, 'name': name, 'reason': 'compressed_size_mismatch'}
            elif flags & 8:
                # Stored streams have no end marker; accept only a verified descriptor.
                end = offset
                while True:
                    end = data.find(b'PK\x07\x08', end)
                    if end < 0 or end + 16 > len(data):
                        return members, {'offset': start, 'name': name, 'reason': 'stored_descriptor_missing_or_truncated'}
                    dc, dz, ds = struct.unpack_from('<3I', data, end + 4)
                    if dz == ds == end - offset and zlib.crc32(data[offset:end]) == dc:
                        break
                    end += 1
                consumed = end - offset
                if consumed > available:
                    raise ValueError('ZIP output exceeds recovery limit')
                payload = data[offset:end]
            else:
                consumed = compressed
                if compressed > available:
                    raise ValueError('ZIP output exceeds recovery limit')
                if offset + compressed > len(data):
                    return members, {'offset': start, 'name': name, 'reason': 'truncated_stored_payload'}
                payload = data[offset:offset + compressed]
            offset += consumed
            if flags & 8:
                if data[offset:offset + 4] == b'PK\x07\x08':
                    offset += 4
                if offset + 12 > len(data):
                    return members, {'offset': start, 'name': name, 'reason': 'truncated_descriptor'}
                crc, compressed, size = struct.unpack_from('<3I', data, offset)
                offset += 12
            if len(payload) != size or consumed != compressed or zlib.crc32(payload) != crc:
                return members, {'offset': start, 'name': name, 'reason': 'crc_or_size_mismatch'}
        except zlib.error:
            return members, {'offset': start, 'name': name, 'reason': 'invalid_deflate_payload'}
        if not name.endswith('/'):
            members.append(RecoveredMember(name, start, offset, crc, payload))
            total += len(payload)
        if len(members) > 10000:
            raise ValueError('ZIP member count exceeds recovery limit')
    return members, {'offset': offset, 'reason': 'archive_end_record_missing'}
