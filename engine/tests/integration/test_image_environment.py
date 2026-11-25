"""Register a generated FAT image using the installed image backend."""

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs


class ImageEnvironmentTests(unittest.TestCase):
    def test_fat_image_registration_preserves_file_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "sample.img"
            disk = bytearray(1474560)
            disk[:3] = b"\xeb\x3c\x90"
            disk[3:11] = b"MSDOS5.0"
            struct.pack_into("<HBHBHHBHHHII", disk, 11,
                             512, 1, 1, 2, 224, 2880, 0xf0, 9, 18, 2, 0, 0)
            disk[38] = 0x29
            disk[43:54] = b"CERBERUS   "
            disk[54:62] = b"FAT12   "
            disk[510:512] = b"\x55\xaa"
            for start in (512, 5120):
                disk[start:start + 5] = b"\xf0\xff\xff\xff\x0f"
            entry = 19 * 512
            disk[entry:entry + 11] = b"SAMPLE  TXT"
            disk[entry + 11] = 0x20
            struct.pack_into("<H", disk, entry + 26, 2)
            struct.pack_into("<I", disk, entry + 28, 5)
            disk[33 * 512:33 * 512 + 5] = b"hello"
            image.write_bytes(disk)
            with CaseSession(root / "case", aircraft_model="Synthetic") as case:
                result, = open_inputs(case, aircraft=EvidenceInput(image, "img")).evidence
                self.assertEqual(result.status, "SUCCEEDED")
                self.assertEqual(result.issue_count, 0)
                with closing(sqlite3.connect(result.database_path)) as db:
                    row = db.execute(
                        "SELECT sha256 FROM file_entry WHERE logical_path LIKE '%SAMPLE.TXT'"
                    ).fetchone()
                    self.assertEqual(row, (hashlib.sha256(b"hello").hexdigest(),))
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
