import sqlite3
import unittest
from pathlib import Path
from uuid import uuid4


MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "database/evidence/migrations/0001_init.sql"
)
NOW = "2026-11-23T00:00:00Z"
DIGEST = "ab" * 32


class EvidenceSchemaTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(MIGRATION.read_text(encoding="utf-8"))
        self.case = self.insert(
            "investigation_case", "case_id", case_name="Flight", case_number="C-01",
            case_status="OPEN", workspace_uri="file:///case", opened_at=NOW,
        )

    def insert(self, table, primary_key, **fields):
        key = uuid4().bytes
        fields = {primary_key: key, **fields}
        columns = ", ".join(fields)
        parameters = ", ".join("?" for _ in fields)
        self.db.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({parameters})", tuple(fields.values())
        )
        return key

    def source(self, kind, digest=None):
        return self.insert(
            "input_source", "input_source_id", case_id=self.case, source_kind=kind,
            original_uri="file:///fixture", source_sha256=digest, source_platform="android",
        )

    def file(self, source, path, parent=None, **fields):
        return self.insert(
            "file_entry", "file_entry_id", input_source_id=source, parent_file_id=parent,
            logical_path=path, hash_status="pending", access_state="readable",
            discovered_at=NOW, **fields,
        )

    def test_inventory_and_source_hashes(self):
        folder = self.source("FS_FOLDER")
        archive = self.source("archive", DIGEST)
        with self.assertRaises(sqlite3.IntegrityError):
            self.source("FS_FOLDER", DIGEST)
        with self.assertRaises(sqlite3.IntegrityError):
            self.source("archive", "z" * 64)

        root = self.file(folder, "logs", entry_type="directory")
        self.file(folder, "logs/one", root, entry_type="file", sha256=DIGEST)
        self.file(folder, "logs/two", root, entry_type="file", sha256=DIGEST)
        with self.assertRaises(sqlite3.IntegrityError):
            self.file(archive, "wrong-parent", root, entry_type="file")
        self.db.execute("UPDATE investigation_case SET inventory_manifest_hash = ?", (DIGEST,))
        self.file(archive, "log/three", entry_type="archive_member")
        self.assertEqual(
            self.db.execute("SELECT evidence_revision, inventory_manifest_hash FROM investigation_case").fetchone(),
            (4, None),
        )

    def test_target_files_runs_and_audit(self):
        source = self.source("FS_FOLDER")
        primary = self.file(source, "app.db", entry_type="file", sha256=DIGEST)
        wal = self.file(source, "app.db-wal", entry_type="file", sha256=DIGEST)
        self.insert("file_relation", "file_relation_id", from_file_id=primary, to_file_id=wal,
                    relation_type="sidecar")
        target = self.insert("parsing_target", "target_id", case_id=self.case, target_fingerprint="v1",
                             target_status="READY", created_at=NOW)
        for entry, role in ((primary, "primary"), (wal, "WAL")):
            self.insert("target_file", "target_file_id", target_id=target, file_entry_id=entry,
                        file_role=role, is_required=int(role == "primary"), content_hash_snapshot=DIGEST)
        run_fields = dict(target_id=target, plugin_id="example", plugin_version="1", started_at=NOW)
        run = self.insert("parse_run", "parse_run_id", attempt_number=1, parse_status="RUNNING", **run_fields)
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert("parse_run", "parse_run_id", attempt_number=1, parse_status="RUNNING", **run_fields)
        self.db.execute("UPDATE parse_run SET parse_status='INTERRUPTED', finished_at=? WHERE parse_run_id=?",
                        (NOW, run))
        self.insert("parse_run", "parse_run_id", attempt_number=2, parse_status="SUCCEEDED",
                    parsed_record_count=0, finished_at=NOW, **run_fields)
        event = self.insert("audit_event", "audit_event_id", case_id=self.case, file_entry_id=wal,
                            target_id=target, parse_run_id=run, event_type="parse_interrupted", occurred_at=NOW)
        self.assertEqual(self.db.execute("SELECT parse_run_id FROM audit_event WHERE audit_event_id=?",
                                         (event,)).fetchone(), (run,))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_audit_is_append_only(self):
        event = self.insert("audit_event", "audit_event_id", case_id=self.case,
                            event_type="opened", occurred_at=NOW)
        for statement in (
            "UPDATE audit_event SET event_type='closed' WHERE audit_event_id=?",
            "DELETE FROM audit_event WHERE audit_event_id=?",
            """INSERT OR REPLACE INTO audit_event(audit_event_id, case_id, event_type, occurred_at)
               SELECT audit_event_id, case_id, 'closed', occurred_at FROM audit_event WHERE audit_event_id=?""",
        ):
            with self.subTest(statement=statement), self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                self.db.execute(statement, (event,))
        self.assertEqual(self.db.execute("SELECT event_type FROM audit_event").fetchall(), [("opened",)])


if __name__ == "__main__":
    unittest.main()
