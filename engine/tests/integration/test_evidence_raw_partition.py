import hashlib
import io
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.evidence import image_reader
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs, restore_input


class RawPartitionRestoreTest(unittest.TestCase):
    partition_path = "volume-0002/Partition.raw"
    partition_bytes = b"allocated partition bytes"

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.case_dir = root / "case"
        self.source = root / "aircraft.img"
        self.source.write_bytes(b"image fixture")

    def image_entries(self, _source, *, preserve_unreadable_partitions=False):
        listing_complete = False

        def open_partition():
            self.assertTrue(listing_complete, "Image metadata must be listed before data is copied")
            return io.BytesIO(self.partition_bytes)

        yield image_reader.ImageEntry("volume-0001", "directory", None, {"volume_number": 1})
        volume_locator = {"volume_number": 2}
        yield image_reader.ImageEntry(
            "volume-0002", "directory", None, volume_locator,
            error="No supported filesystem was detected in this volume.",
        )
        if preserve_unreadable_partitions:
            yield image_reader.ImageEntry(
                self.partition_path, "file", len(self.partition_bytes),
                {**volume_locator, "raw_partition": True},
                open_binary=open_partition, parent_logical_path="volume-0002",
            )
        listing_complete = True

    def register_image(self, case):
        (result,) = open_inputs(case, aircraft=EvidenceInput(self.source, input_format="img")).evidence
        return result

    def assert_partition_copy(self, result):
        with closing(sqlite3.connect(result.database_path)) as db:
            file_id, digest, locator, volume_path, volume_status = db.execute(
                """SELECT raw.file_entry_id, raw.sha256, raw.vfs_path_spec,
                          volume.logical_path, volume.access_state
                   FROM file_entry AS raw JOIN file_entry AS volume
                   ON raw.parent_file_id = volume.file_entry_id
                   WHERE raw.logical_path = ?""",
                (self.partition_path,),
            ).fetchone()
        self.assertEqual((volume_path, volume_status), ("volume-0002", "FAILED"))
        self.assertEqual(digest, hashlib.sha256(self.partition_bytes).hexdigest())
        detail = json.loads(locator)
        self.assertIs(detail["metadata"]["raw_partition"], True)
        work_file = result.workspace_path / detail["work_relative_path"]
        self.assertEqual(work_file.read_bytes(), self.partition_bytes)
        return file_id

    def test_restore_recreates_registered_raw_partition_with_same_identity(self):
        with patch.object(image_reader, "iter_image_entries", side_effect=self.image_entries) as scan:
            with CaseSession(self.case_dir, aircraft_model="Hover X1 Pro") as case:
                registered = self.register_image(case)
                self.assertEqual(registered.status, "PARTIAL")
                file_id = self.assert_partition_copy(registered)
                with closing(sqlite3.connect(registered.database_path)) as db:
                    (metadata,) = db.execute("SELECT source_metadata FROM input_source").fetchone()
                self.assertIs(json.loads(metadata)["preserve_unreadable_partitions"], True)

            self.assertFalse(registered.workspace_path.exists())
            with CaseSession(self.case_dir) as case:
                restored = restore_input(case, registered.input_source_id)
                self.assertEqual(restored.status, "PARTIAL")
                self.assertEqual(self.assert_partition_copy(restored), file_id)

        self.assertEqual(scan.call_args_list, [call(self.source, preserve_unreadable_partitions=True)] * 2)

    def test_restore_keeps_legacy_image_inventory_without_adding_raw_partition(self):
        with patch.object(image_reader, "iter_image_entries", return_value=self.image_entries(self.source)):
            with CaseSession(self.case_dir, aircraft_model="Hover X1 Pro") as case:
                registered = self.register_image(case)

        with closing(sqlite3.connect(registered.database_path)) as db, db:
            db.execute("""UPDATE input_source SET source_metadata =
                          json_remove(source_metadata, '$.preserve_unreadable_partitions')""")

        with patch.object(image_reader, "iter_image_entries", side_effect=self.image_entries) as scan:
            with CaseSession(self.case_dir) as case:
                restored = restore_input(case, registered.input_source_id)
                self.assertEqual(restored.status, "PARTIAL")
                self.assertEqual(restored.entry_count, registered.entry_count)
                self.assertEqual(list(restored.workspace_path.rglob("Partition.raw")), [])
                with closing(sqlite3.connect(restored.database_path)) as db:
                    self.assertIsNone(db.execute(
                        "SELECT 1 FROM file_entry WHERE logical_path = ?", (self.partition_path,),
                    ).fetchone())

        scan.assert_called_once_with(self.source, preserve_unreadable_partitions=False)


if __name__ == "__main__":
    unittest.main()
