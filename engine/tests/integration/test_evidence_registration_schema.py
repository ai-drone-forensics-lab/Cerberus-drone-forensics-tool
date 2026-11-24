import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs, restore_input


class EvidenceRegistrationSchemaTest(unittest.TestCase):
    def test_restores_existing_v2_database_without_downgrade(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        case_dir = root / "case"
        source = root / "flight.dat"
        payload = b"registered evidence"
        source.write_bytes(payload)

        with CaseSession(case_dir, aircraft_model="Hover X1 Pro") as case:
            (registered,) = open_inputs(case, aircraft=EvidenceInput(source)).evidence

        legacy_digest = hashlib.md5(payload, usedforsecurity=False).hexdigest()
        with closing(sqlite3.connect(registered.database_path)) as db, db:
            db.execute("ALTER TABLE input_source ADD COLUMN source_md5 TEXT")
            db.execute("UPDATE input_source SET source_md5 = ?", (legacy_digest,))
            db.execute("PRAGMA user_version = 2")
            original_file = db.execute("SELECT file_entry_id, sha256 FROM file_entry").fetchone()

        self.assertFalse(registered.workspace_path.exists())
        with CaseSession(case_dir) as case:
            restored = restore_input(case, registered.input_source_id)
            self.assertEqual(restored.status, "SUCCEEDED")
            self.assertEqual(restored.inventory_manifest_hash, registered.inventory_manifest_hash)
            self.assertEqual(restored.database_path, registered.database_path)
            with closing(sqlite3.connect(restored.database_path)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT source_md5 FROM input_source").fetchone()[0], legacy_digest)
                file_id, digest, locator = db.execute(
                    "SELECT file_entry_id, sha256, vfs_path_spec FROM file_entry"
                ).fetchone()
            self.assertEqual((file_id, digest), original_file)
            work_file = restored.workspace_path / json.loads(locator)["work_relative_path"]
            self.assertEqual(work_file.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
