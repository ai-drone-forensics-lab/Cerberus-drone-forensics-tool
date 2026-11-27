import json
import sqlite3
import struct
import unittest
from contextlib import closing
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.evidence import image_reader
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs, restore_input


_SECTOR = 512
_SLOT = 32
_DATE = ((2026 - 1980) << 9) | (10 << 5) | 13
_TIME = (14 << 11) | (53 << 5) | 15
_MODIFIED = "2026-10-13T14:53:30"
_MP4 = struct.pack(">I4s4sI4s", 20, b"ftyp", b"isom", 0, b"isom")
_DIRECTORY = "/ATOM_001/DCIM"
_PARTITION_SECTOR = 2048
_UNDATED = "UNDATED.TXT"


def _fat_entry(table, cluster, next_cluster, *, fat32):
    if fat32:
        struct.pack_into("<I", table, cluster * 4, next_cluster)
        return
    offset = cluster * 3 // 2
    previous, = struct.unpack_from("<H", table, offset)
    value = ((previous & 0x000F) | (next_cluster << 4) if cluster & 1
             else (previous & 0xF000) | next_cluster)
    struct.pack_into("<H", table, offset, value)


def _cluster_offset(cluster, data_sector=33):
    return (data_sector + cluster - 2) * _SECTOR


def _short_entry(name, attributes, cluster, size, modified=(_TIME, _DATE)):
    entry = bytearray(_SLOT)
    entry[:11] = name
    entry[11] = attributes
    struct.pack_into("<HHHI", entry, 22, *modified, cluster, size)
    return bytes(entry)


def _long_entries(name, alias, *, stale=False):
    checksum = 0
    for byte in alias:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 0xFF
    encoded = name.encode("utf-16-le")
    chunks = [encoded[index:index + 26] for index in range(0, len(encoded), 26)]
    entries = []
    for sequence, chunk in reversed(tuple(enumerate(chunks, start=1))):
        if len(chunk) < 26:
            chunk += b"\0\0"
            chunk += b"\xff" * (26 - len(chunk))
        entry = bytearray(_SLOT)
        entry[0] = sequence | (0x40 if sequence == len(chunks) else 0)
        entry[1:11], entry[14:26], entry[28:32] = chunk[:10], chunk[10:22], chunk[22:]
        entry[11] = 0x0F
        entry[13] = checksum ^ int(stale)
        entries.append(bytes(entry))
    return entries


def _fat_image(*, fat32=False) -> tuple[bytes, dict[str, dict]]:
    reserved, table_sectors, root_entries, sectors = (32, 550, 0, 70000) if fat32 else (1, 9, 224, 2880)
    media = 0xF8 if fat32 else 0xF0
    root_sector = reserved + 2 * table_sectors
    data_sector = root_sector + (root_entries * _SLOT + _SECTOR - 1) // _SECTOR
    image = bytearray(sectors * _SECTOR)
    image[:11] = (b"\xeb\x58\x90" if fat32 else b"\xeb\x3c\x90") + b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", image, 11, _SECTOR, 1, reserved, 2, root_entries,
                     0 if fat32 else sectors, media, 0 if fat32 else table_sectors, 18, 2, 0,
                     sectors if fat32 else 0)
    image[510:512] = b"\x55\xaa"
    if fat32:
        struct.pack_into("<IHHIHH", image, 36, table_sectors, 0, 0, 2, 1, 6)
        image[64:90] = b"\x80\x00\x29\x01\x00\x00\x00VOLUME     FAT32   "
        struct.pack_into("<I", image, _SECTOR, 0x41615252)
        struct.pack_into("<IIII", image, _SECTOR + 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF, 0)
        struct.pack_into("<I", image, _SECTOR + 508, 0xAA550000)
        image[6 * _SECTOR:8 * _SECTOR] = image[:2 * _SECTOR]
    else:
        image[36:62] = b"\x00\x00\x29\x01\x00\x00\x00VOLUME     FAT12   "

    root = root_sector * _SECTOR
    parent_cluster = 3 if fat32 else 2
    directory_chain = (4, 10, 6) if fat32 else (3, 9, 5)
    image[root:root + _SLOT] = _short_entry(b"ATOM_001   ", 0x10, parent_cluster, 0)
    parent = _cluster_offset(parent_cluster, data_sector)
    image[parent:parent + 3 * _SLOT] = b"".join((
        _short_entry(b".          ", 0x10, parent_cluster, 0),
        _short_entry(b"..         ", 0x10, 0 if not fat32 else 2, 0),
        _short_entry(b"DCIM       ", 0x10, directory_chain[0], 0),
    ))

    table = bytearray(table_sectors * _SECTOR)
    end = 0x0FFFFFFF if fat32 else 0xFFF
    expected = {}
    if fat32:
        struct.pack_into("<II", table, 0, 0x0FFFFFF8, end)
        _fat_entry(table, 2, 12, fat32=True)
        _fat_entry(table, 12, end, fat32=True)
        _fat_entry(table, 50, end, fat32=True)
        root_name, alias = "root note.txt", b"ROOTNO~1TXT"
        lfn, = _long_entries(root_name, alias)
        short_entry = _short_entry(alias, 0x20, 50, 4)
        lfn_offset = root + _SECTOR - _SLOT
        for deleted in range(root + _SLOT, lfn_offset, _SLOT):
            image[deleted] = 0xE5
        image[lfn_offset:lfn_offset + _SLOT] = lfn
        short_offset = _cluster_offset(12, data_sector)
        image[short_offset:short_offset + _SLOT] = short_entry
        payload_offset = _cluster_offset(50, data_sector)
        image[payload_offset:payload_offset + 4] = b"note"
        expected[root_name] = {
            "directory": "/", "partition_byte_offset": short_offset, "entry_hex": short_entry.hex(),
            "lfn_entries": [{"partition_byte_offset": lfn_offset, "entry_hex": lfn.hex()}],
        }
    else:
        table[:3] = b"\xf0\xff\xff"
    for cluster, next_cluster in ((parent_cluster, end), *zip(directory_chain, (*directory_chain[1:], end), strict=True)):
        _fat_entry(table, cluster, next_cluster, fat32=fat32)
    directory = [
        _short_entry(b".          ", 0x10, directory_chain[0], 0),
        _short_entry(b"..         ", 0x10, parent_cluster, 0),
    ]

    def slot_offset(index):
        cluster_index, slot = divmod(index, _SECTOR // _SLOT)
        return _cluster_offset(directory_chain[cluster_index], data_sector) + slot * _SLOT

    files = [
        ("CONTROL.TXT", b"CONTROL TXT", b"control", False, False),
        *((f"PTSC_{i:04d}.MP4", f"PTSC{i:04d}MP4".encode("ascii"), _MP4, True, False) for i in range(1, 16)),
        ("STALE.TXT", b"STALE   TXT", b"stale", True, True),
        ("two slot long name.txt", b"TWOSLO~1TXT", b"long", True, False),
        (_UNDATED, b"UNDATED TXT", b"undated", False, False),
    ]
    for cluster, (name, alias, data, long_name, stale) in enumerate(files, start=20):
        _fat_entry(table, cluster, end, fat32=fat32)
        start = _cluster_offset(cluster, data_sector)
        image[start:start + len(data)] = data
        long_entries = _long_entries("Unowned name.txt" if stale else name, alias, stale=stale) if long_name else []
        lfn = [
            {"partition_byte_offset": slot_offset(len(directory) + i), "entry_hex": entry.hex()}
            for i, entry in enumerate(long_entries)
        ]
        directory.extend(long_entries)
        modified = (0, 0) if name == _UNDATED else (_TIME, _DATE)
        short_entry = _short_entry(alias, 0x20, cluster, len(data), modified)
        expected[name] = {
            "directory": _DIRECTORY,
            "partition_byte_offset": slot_offset(len(directory)),
            "entry_hex": short_entry.hex(),
            "lfn_entries": [] if stale else lfn,
        }
        directory.append(short_entry)
    for index, entry in enumerate(directory):
        offset = slot_offset(index)
        image[offset:offset + _SLOT] = entry
    for fat_start in (reserved * _SECTOR, (reserved + table_sectors) * _SECTOR):
        image[fat_start:fat_start + len(table)] = table
    return bytes(image), expected


def _partitioned_image(volume):
    header = bytearray(_PARTITION_SECTOR * _SECTOR)
    struct.pack_into("<B3sB3sII", header, 446, 0, b"\x00\x02\x00", 1, b"\xfe\xff\xff",
                     _PARTITION_SECTOR, len(volume) // _SECTOR)
    header[510:512] = b"\x55\xaa"
    partition = bytearray(volume)
    struct.pack_into("<I", partition, 28, _PARTITION_SECTOR)
    return header + partition


@unittest.skipUnless(find_spec("dfvfs") and find_spec("pysmraw"), "Requires the optional dfVFS image backend")
class FatDirectoryProvenanceTest(unittest.TestCase):
    def test_registration_and_restore_keep_verified_directory_slots(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        volume, expected = _fat_image()
        image = _partitioned_image(volume)
        first = root / "fixture.dd.001"
        second = root / "fixture.dd.002"
        split = _PARTITION_SECTOR * _SECTOR + _cluster_offset(5)
        first.write_bytes(image[:split])
        second.write_bytes(image[split:])
        case_dir = root / "case"
        with CaseSession(case_dir, aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(first)).evidence
            self.assertEqual((evidence.status, evidence.input_format), ("SUCCEEDED", "img"))
            before = self._file_locators(evidence.database_path)
            expected_slots = {entry["partition_byte_offset"]: entry for entry in expected.values()}
            self.assertEqual(
                {name for name in before if name.startswith("PTSC_")},
                {name for name in expected if name.startswith("PTSC_")},
            )
            actual_slots = {}
            for name, locator in before.items():
                provenance = locator["parser_context"]["provenance"]["fat_directory_entry"]
                metadata = locator["metadata"]
                offset = provenance["partition_byte_offset"]
                actual_slots[offset] = provenance
                (partition_start,) = [
                    layer["start_offset_bytes"] for layer in metadata["volume_chain"]
                    if "start_offset_bytes" in layer
                ]
                self.assertEqual(partition_start, _PARTITION_SECTOR * _SECTOR)
                if name == _UNDATED:
                    self.assertNotIn("fat_directory_entry_offset", metadata)
                    self.assertNotIn("fat_modified_at", metadata)
                else:
                    self.assertEqual(metadata["fat_directory_entry_offset"], offset)
                    self.assertEqual(metadata["fat_modified_at"], _MODIFIED)
                if name.startswith("PTSC_"):
                    self.assertEqual(provenance, expected[name])
                    self.assertEqual((evidence.workspace_path / locator["work_relative_path"]).read_bytes(), _MP4)
            self.assertEqual(actual_slots, expected_slots)

        with CaseSession(case_dir, aircraft_model="Potensic Atom2") as case:
            restored = restore_input(case, evidence.input_source_id)
            self.assertEqual(restored.status, "SUCCEEDED")
            self.assertEqual(self._file_locators(restored.database_path), before)

    def test_restore_keeps_legacy_locator_and_inventory_manifest(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        source = root / "fixture.img"
        source.write_bytes(_fat_image()[0])
        case_dir = root / "case"
        read_entries = image_reader.iter_image_entries

        def read_legacy_entries(*args, **kwargs):
            for entry in read_entries(*args, **kwargs):
                locator = entry.locator.copy()
                locator.pop("fat_directory_entry", None)
                yield replace(entry, locator=locator)

        with CaseSession(case_dir, aircraft_model="Potensic Atom2") as case:
            with patch.object(image_reader, "iter_image_entries", side_effect=read_legacy_entries):
                evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            self.assertEqual(evidence.status, "SUCCEEDED")
            before = self._file_locators(evidence.database_path)
            self.assertNotIn("parser_context", before["PTSC_0001.MP4"])
            with closing(sqlite3.connect(evidence.database_path)) as db:
                digest, = db.execute("SELECT inventory_manifest_hash FROM investigation_case").fetchone()
            self.assertIsNotNone(digest)

        with CaseSession(case_dir, aircraft_model="Potensic Atom2") as case:
            restored = restore_input(case, evidence.input_source_id)
            self.assertEqual(restored.status, "SUCCEEDED")
            self.assertEqual(self._file_locators(restored.database_path), before)
            with closing(sqlite3.connect(restored.database_path)) as db:
                restored_digest, = db.execute("SELECT inventory_manifest_hash FROM investigation_case").fetchone()
            self.assertEqual(restored_digest, digest)

    def test_fat32_root_follows_fragmented_fat_chain(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        source = root / "fixture.img"
        image, expected = _fat_image(fat32=True)
        source.write_bytes(image)
        with closing(image_reader.iter_image_entries(source)) as entries:
            file = next(item for item in entries if item.logical_path.endswith("/root note.txt"))
        self.assertEqual(file.locator["file_system_type"], "fat32")
        self.assertEqual(file.locator["fat_directory_entry"], expected["root note.txt"])

    @staticmethod
    def _file_locators(database_path):
        with closing(sqlite3.connect(database_path)) as db:
            rows = db.execute(
                "SELECT logical_path, vfs_path_spec FROM file_entry WHERE entry_type = 'file' AND logical_path LIKE '%/DCIM/%'"
            ).fetchall()
        return {name.rsplit("/", 1)[-1]: json.loads(locator) for name, locator in rows}
