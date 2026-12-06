import io
import lzma
import struct
import unittest
import zipfile
import zlib

from cerberus_engine.evidence.archive_recovery import decompress_xz, recover_zip_members


class ArchiveRecoveryTests(unittest.TestCase):
    def test_recovers_complete_members_before_truncated_payload(self):
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', compression=method) as archive:
                archive.writestr('first.txt', b'verified')
                archive.writestr('second.txt', bytes(range(256)) * 4)
            data = stream.getvalue()
            offset = data.index(b'PK\x03\x04', 4)
            recovered, boundary = recover_zip_members(data[:offset + 50])
            self.assertEqual([m.payload for m in recovered], [b'verified'])
            self.assertEqual(boundary['offset'], offset)

    def test_rejects_crc_corruption(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('name', b'payload')
        data = bytearray(stream.getvalue())
        data[34] ^= 1
        recovered, boundary = recover_zip_members(bytes(data))
        self.assertEqual(recovered, [])
        self.assertEqual(boundary['reason'], 'crc_or_size_mismatch')

    def test_stored_descriptor_requires_verified_crc(self):
        payload = b'PK\x07\x08 fake descriptor inside data'
        header = struct.pack('<4s5H3I2H', b'PK\x03\x04', 20, 8, 0, 0, 0, 0, 0, 0, 1, 0) + b'x'
        descriptor = b'PK\x07\x08' + struct.pack('<3I', zlib.crc32(payload), len(payload), len(payload))
        recovered, _ = recover_zip_members(header + payload + descriptor)
        self.assertEqual(recovered[0].payload, payload)
        recovered, _ = recover_zip_members(header + payload + descriptor[:-1])
        self.assertEqual(recovered, [])

    def test_output_limit_and_names_are_not_executed(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('../unsafe', b'x' * 10000)
        with self.assertRaises(ValueError):
            recover_zip_members(stream.getvalue(), limit=1000)
        members, _ = recover_zip_members(stream.getvalue())
        self.assertEqual(members[0].name, '../unsafe')

    def test_xz_integrity_truncation_and_limits(self):
        data = lzma.compress(b'payload' * 100)
        self.assertEqual(decompress_xz(data), b'payload' * 100)
        for invalid in (data[:-5], data + b'extra', lzma.compress(b'x', check=lzma.CHECK_NONE)):
            with self.assertRaises((ValueError, lzma.LZMAError)):
                decompress_xz(invalid)
        with self.assertRaises(ValueError):
            decompress_xz(data, limit=200)
