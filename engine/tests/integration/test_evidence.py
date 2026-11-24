"""Validate Evidence access against the unchanged team migration."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.persistence.evidence import EvidenceStore


MIGRATION = Path(__file__).resolve().parents[3] / "database/evidence/migrations/0001_init.sql"
NOW = "2026-11-23T00:00:00Z"


class EvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "evidence.sqlite"
        self.case_id, self.input_id, self.file_id, self.target_id = (
            uuid4(), uuid4(), uuid4(), uuid4()
        )
        self.source = self.root / "synthetic.info"
        self.source.write_bytes(b"VERSION:synthetic\n")
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with self.connection() as connection:
            connection.executescript(MIGRATION.read_text(encoding="utf-8"))
            connection.execute(
                """INSERT INTO investigation_case
                   (case_id, case_name, case_number, case_status, workspace_uri, opened_at)
                   VALUES (?, 'Synthetic', 'TEST-001', 'OPEN', 'fixture://workspace', ?)""",
                (self.case_id.bytes, NOW),
            )
            connection.execute(
                """INSERT INTO input_source
                   (input_source_id, case_id, source_kind, original_uri, source_platform)
                   VALUES (?, ?, 'FS_FOLDER', 'fixture://synthetic', 'aircraft')""",
                (self.input_id.bytes, self.case_id.bytes),
            )
            connection.execute(
                """INSERT INTO file_entry
                   (file_entry_id, input_source_id, entry_type, logical_path, size_bytes,
                    sha256, hash_status, access_state, discovered_at)
                   VALUES (?, ?, 'FILE', '/synthetic.info', ?, ?, 'VERIFIED', 'READABLE', ?)""",
                (self.file_id.bytes, self.input_id.bytes, self.source.stat().st_size,
                 self.digest, NOW),
            )
            connection.execute(
                """INSERT INTO parsing_target
                   (target_id, case_id, manufacturer, device_model, data_format,
                    profile_key, profile_version, target_fingerprint, target_status, created_at)
                   VALUES (?, ?, 'HOVERAIR', 'X1 Pro', 'key-value',
                           'hover.x1_pro.aircraft.package_info', '1', 'synthetic-001', 'READY', ?)""",
                (self.target_id.bytes, self.case_id.bytes, NOW),
            )
            connection.execute(
                """INSERT INTO target_file
                   (target_file_id, target_id, file_entry_id, file_role, is_required,
                    content_hash_snapshot) VALUES (?, ?, ?, 'package_info', 1, ?)""",
                (uuid4().bytes, self.target_id.bytes, self.file_id.bytes, self.digest),
            )
        self.store = EvidenceStore(self.database)
        self.plugin = SimpleNamespace(
            plugin_id="hover_x1_pro", plugin_version="0.1.0",
            parser_ruleset_version="hover-package-draft-v1",
            output_contract_version="cerberus-parsed-record-draft-v1",
        )
        self.target = self.store.load_target(self.target_id, {self.file_id: self.source})

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.database)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def query(self, statement, parameters=()):
        with self.connection() as connection:
            return connection.execute(statement, parameters).fetchall()

    def start(self):
        return self.store.start_run(self.target, self.plugin, "a" * 64)

    def test_target_preserves_source_and_separate_reading_location(self):
        member = self.target.files[0]
        self.assertEqual(member.path, self.source)
        self.assertEqual(member.logical_path, "/synthetic.info")
        self.assertEqual(member.file_entry_id, self.file_id)
        self.assertEqual(member.input_source_id, self.input_id)
        self.assertEqual(member.source_platform, "aircraft")
        self.assertEqual(member.content_hash_snapshot, self.digest)
        self.assertEqual(member.entry_type, "FILE")
        self.assertEqual(member.access_state, "READABLE")
        self.assertEqual(member.hash_status, "VERIFIED")
        self.assertIsNone(self.target.format_version)
        self.assertTrue(member.is_required)

    def test_registered_metadata_is_preserved_without_invented_status_enums(self):
        self.query(
            "UPDATE file_entry SET entry_type = ?, access_state = ?, hash_status = ?",
            ("collector-file", "collector-access-state", "collector-hash-state"),
        )
        self.query("UPDATE parsing_target SET format_version = ?", ("vendor-format-v7",))
        target = self.store.load_target(self.target_id, {self.file_id: self.source})
        member = target.files[0]
        self.assertEqual((member.entry_type, member.access_state, member.hash_status),
                         ("collector-file", "collector-access-state", "collector-hash-state"))
        self.assertEqual(target.format_version, "vendor-format-v7")

    def test_missing_work_location_is_not_inferred_from_source(self):
        target = self.store.load_target(self.target_id, {})
        self.assertIsNone(target.files[0].path)

    def test_unknown_target_and_missing_database_are_rejected(self):
        with self.assertRaises(ParserError) as caught:
            self.store.load_target(uuid4(), {})
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_NOT_FOUND")
        missing = self.root / "does-not-exist.sqlite"
        with self.assertRaises(ParserError):
            EvidenceStore(missing).load_target(self.target_id, {})
        self.assertFalse(missing.exists())

    def test_blocked_or_empty_target_is_rejected(self):
        self.query("UPDATE parsing_target SET target_status = 'BLOCKED'")
        with self.assertRaises(ParserError):
            self.store.load_target(self.target_id, {})
        self.query("UPDATE parsing_target SET target_status = 'READY'")
        self.query("DELETE FROM target_file")
        with self.assertRaises(ParserError):
            self.store.load_target(self.target_id, {})

    def test_cross_case_member_is_rejected(self):
        other_case, other_input, other_file = uuid4(), uuid4(), uuid4()
        with self.connection() as connection:
            connection.execute(
                """INSERT INTO investigation_case
                   (case_id, case_name, case_number, case_status, workspace_uri, opened_at)
                   VALUES (?, 'Other', 'TEST-002', 'OPEN', 'fixture://other', ?)""",
                (other_case.bytes, NOW),
            )
            connection.execute(
                """INSERT INTO input_source
                   (input_source_id, case_id, source_kind, original_uri)
                   VALUES (?, ?, 'FS_FOLDER', 'fixture://other')""",
                (other_input.bytes, other_case.bytes),
            )
            connection.execute(
                """INSERT INTO file_entry
                   (file_entry_id, input_source_id, entry_type, logical_path,
                    hash_status, access_state, discovered_at)
                   VALUES (?, ?, 'FILE', '/other', 'NOT_COMPUTED', 'READABLE', ?)""",
                (other_file.bytes, other_input.bytes, NOW),
            )
            connection.execute(
                """INSERT INTO target_file
                   (target_file_id, target_id, file_entry_id, file_role, is_required)
                   VALUES (?, ?, ?, 'sidecar', 0)""",
                (uuid4().bytes, self.target_id.bytes, other_file.bytes),
            )
        with self.assertRaises(ParserError) as caught:
            self.store.load_target(self.target_id, {})
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_INVALID")

    def test_changed_target_snapshot_cannot_start(self):
        self.query("UPDATE file_entry SET sha256 = ?", ("b" * 64,))
        with self.assertRaises(ParserError):
            self.start()
        self.assertEqual(self.query("SELECT COUNT(*) FROM parse_run")[0][0], 0)

    def test_changed_registration_metadata_cannot_start_a_stale_target(self):
        changes = (
            ("file_entry", "entry_type", "DIRECTORY", "FILE"),
            ("file_entry", "access_state", "collector-access-changed", "READABLE"),
            ("file_entry", "hash_status", "collector-hash-changed", "VERIFIED"),
            ("parsing_target", "format_version", "vendor-format-v8", None),
        )
        for table, column, changed, original in changes:
            with self.subTest(column=column):
                self.query(f"UPDATE {table} SET {column} = ?", (changed,))
                try:
                    with self.assertRaises(ParserError) as caught:
                        self.start()
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_INVALID")
                    self.assertEqual(self.query("SELECT COUNT(*) FROM parse_run"), [(0,)])
                finally:
                    self.query(f"UPDATE {table} SET {column} = ?", (original,))

    def test_attempts_have_new_ids_and_preserve_finished_history(self):
        first = self.start()
        self.store.finish_run(first, "SUCCEEDED", 1)
        second = self.start()
        self.store.finish_run(second, "FAILED", 0, (
            Diagnostic(code="INPUT_NOT_FOUND", message="A file is missing.", module="test",
                       file_ref=self.file_id),
        ))
        self.assertNotEqual(first, second)
        rows = self.query(
            """SELECT parse_run_id, attempt_number, parse_status, error_code,
                      parsed_record_count, finished_at FROM parse_run ORDER BY attempt_number"""
        )
        self.assertEqual(rows[0][:5], (first.bytes, 1, "SUCCEEDED", None, 1))
        self.assertEqual(rows[1][:5], (second.bytes, 2, "FAILED", "INPUT_NOT_FOUND", 0))
        self.assertTrue(all(row[5].endswith("Z") for row in rows))
        self.assertEqual(UUID(bytes=rows[0][0]), first)
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])

    def test_concurrent_starts_allocate_unique_attempts(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            run_ids = list(pool.map(lambda _: self.start(), range(8)))
        self.assertEqual(len(set(run_ids)), 8)
        attempts = self.query("SELECT attempt_number FROM parse_run ORDER BY attempt_number")
        self.assertEqual(attempts, [(index,) for index in range(1, 9)])

    def test_started_audit_preserves_reader_implementation_versions(self):
        run_id = self.store.start_run(
            self.target, self.plugin, "a" * 64,
            reader_versions={"text-key-value-v1": "text-key-value-implementation-v2"},
        )
        payload = self.query(
            "SELECT event_detail FROM audit_event WHERE parse_run_id = ? AND event_type = 'PARSE_STARTED'",
            (run_id.bytes,),
        )[0][0]
        self.assertEqual(json.loads(payload)["reader_versions"],
                         {"text-key-value-v1": "text-key-value-implementation-v2"})

    def test_terminal_transition_is_once_only_and_matches_ddl(self):
        run_id = self.start()
        with self.assertRaises(ParserError):
            self.store.finish_run(run_id, "PARTIAL", 0)
        self.store.finish_run(run_id, "CANCELLED", 0, (
            Diagnostic(code="PARSE_CANCELLED", message="Cancelled.", module="test"),
        ))
        self.assertEqual(self.query("SELECT parse_status, error_code FROM parse_run"),
                         [("CANCELLED", None)])
        with self.assertRaises(ParserError):
            self.store.finish_run(run_id, "SUCCEEDED", 1)

    def test_diagnostic_host_paths_are_redacted_in_audit(self):
        run_id = self.start()
        diagnostic = Diagnostic(
            code="INPUT_READ_FAILED", message="Could not read the selected file.",
            module="test", file_ref=self.file_id, details={"work_path": str(self.source)},
        )
        self.store.finish_run(run_id, "FAILED", 0, (diagnostic,))
        payload = self.query(
            "SELECT event_detail FROM audit_event WHERE event_type = 'PARSE_DIAGNOSTIC'"
        )[0][0]
        self.assertNotIn(str(self.source), payload)
        self.assertEqual(json.loads(payload)["details"]["work_path"], "[local path redacted]")
        self.assertEqual(json.loads(payload)["error_id"], str(diagnostic.error_id))

    def test_nonmember_diagnostic_rolls_back_finish(self):
        run_id = self.start()
        with self.assertRaises(ParserError):
            self.store.finish_run(run_id, "FAILED", 0, (
                Diagnostic(code="INPUT_READ_FAILED", message="Not a target member.",
                           module="test", file_ref=uuid4()),
            ))
        self.assertEqual(self.query("SELECT parse_status FROM parse_run"), [("RUNNING",)])
        self.assertEqual(self.query("SELECT event_type FROM audit_event"), [("PARSE_STARTED",)])

    def test_audit_history_cannot_be_edited(self):
        self.start()
        with self.assertRaises(sqlite3.IntegrityError):
            self.query("UPDATE audit_event SET reason_code = 'REWRITTEN'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.query("DELETE FROM audit_event")


if __name__ == "__main__":
    unittest.main()
