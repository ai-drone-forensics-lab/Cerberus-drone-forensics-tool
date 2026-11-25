"""Start parsing from a real Evidence schema and an explicit user workspace."""

from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import UUID, uuid4

from cerberus_engine.__main__ import main
from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.service import ParserService
from cerberus_engine.plugin_runtime import PluginRegistry
from engine.tests.support.fixture_builder import prepare_fixture


ROOT = Path(__file__).resolve().parents[3]


class ParserServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        manifest = prepare_fixture(ROOT / "engine/tests/fixtures/package.info",
                                   Path(self.temp.name), fixture_kind="synthetic")
        self.manifest = json.loads(manifest.read_text(encoding="utf-8"))
        self.folder = manifest.parent
        self.database = self.folder / "evidence.sqlite"
        self.workspace = self.folder / "source"
        self.file_id = UUID(next(iter(self.manifest["work_paths"])))
        self.target_id = UUID(self.manifest["target_id"])
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")
        self.service = ParserService(self.database, self.registry)

    def cli(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--plugin", str(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py"), "--evidence-db", str(self.database), *arguments])
        return code, stdout.getvalue(), stderr.getvalue()

    def rows(self):
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return db.execute("SELECT parse_status,error_code,attempt_number FROM parse_run ORDER BY attempt_number").fetchall()

    def assert_no_attempt(self):
        self.assertEqual(self.rows(), [])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM audit_event WHERE parse_run_id IS NOT NULL"
            ).fetchone()[0], 0)

    def set_work_bytes(self, data):
        (self.workspace / "package.info").write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE file_entry SET sha256=?,size_bytes=?", (digest, len(data)))
            db.execute("UPDATE target_file SET content_hash_snapshot=?", (digest,))

    def test_cli_direct_database_and_logical_workspace_executes_without_manifest(self):
        summary = self.folder / "summary.json"
        code, output, error = self.cli("--work-dir", str(self.workspace), "--path-mode", "logical",
                                       "--summary", str(summary))
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["status"], "SUCCEEDED")
        record = json.loads(summary.read_text(encoding="utf-8"))["records"][0]
        self.assertEqual(record["source"]["file_ref"], str(self.file_id))
        self.assertEqual(len(record["fields"]), 3)
        self.assertEqual(self.rows(), [("SUCCEEDED", None, 1)])

    def test_explicit_file_map_is_relative_to_user_workspace(self):
        mapping = self.folder / "paths.json"
        mapping.write_text(json.dumps({str(self.file_id): "package.info"}), encoding="utf-8")
        code, output, _ = self.cli("--work-dir", str(self.workspace), "--file-map", str(mapping))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "SUCCEEDED")

    def test_database_work_hint_allows_explicit_default_without_extra_map(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps({"parser_context": {
                "work_relative_path": "source/package.info"}}),))
        result = self.service.run(self.folder)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(self.rows(), [("SUCCEEDED", None, 1)])

    def test_missing_path_mapping_is_an_input_error_before_start(self):
        with self.assertRaises(ParserError) as caught:
            self.service.run(self.workspace)
        self.assertEqual(caught.exception.diagnostic.code, "WORK_PATH_MAPPING_REQUIRED")
        self.assertEqual(self.rows(), [])

    def test_missing_file_and_hash_mismatch_are_rejected_before_an_attempt(self):
        work = self.workspace / "package.info"
        original = work.read_bytes()
        work.unlink()
        with self.assertRaises(ParserError) as missing:
            self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(missing.exception.diagnostic.code, "INPUT_NOT_FOUND")
        self.assertEqual(missing.exception.diagnostic.file_ref, self.file_id)
        self.assert_no_attempt()
        work.write_bytes(original + b"changed")
        with self.assertRaises(ParserError) as changed:
            self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(changed.exception.diagnostic.code, "INPUT_HASH_MISMATCH")
        self.assert_no_attempt()
        work.write_bytes(original)
        succeeded = self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(succeeded.status, "SUCCEEDED")
        self.assertEqual(self.rows(), [("SUCCEEDED", None, 1)])

    def test_required_snapshot_cannot_be_replaced_with_the_file_inventory_hash(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE target_file SET content_hash_snapshot=NULL")
        with self.assertRaises(ParserError) as caught:
            self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_HASH_REQUIRED")
        self.assert_no_attempt()

    def test_missing_reader_is_rejected_before_an_attempt(self):
        plugin = self.registry.resolve("hover.x1_pro.aircraft.package_info", "1")
        registry = PluginRegistry()
        registry.register(replace(plugin, extractions=(replace(plugin.extractions[0], reader_id="unavailable-v1"),)))
        with self.assertRaises(ParserError) as caught:
            ParserService(self.database, registry).run(self.workspace, path_mode="logical")
        self.assertEqual(caught.exception.diagnostic.code, "READER_NOT_FOUND")
        self.assert_no_attempt()

    def test_actual_content_failure_and_retry_are_distinct_persisted_attempts(self):
        original = (self.workspace / "package.info").read_bytes()
        self.set_work_bytes(b"IMAGE_VERSION:valid\nPACKAGE_NAME")
        failed = self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(failed.status, "FAILED")
        self.assertEqual(failed.diagnostics[-1].code, "PARSE_INVALID_HEADER")
        self.assertEqual(failed.records, ())
        self.set_work_bytes(original)
        succeeded = self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(succeeded.status, "SUCCEEDED")
        self.assertNotEqual(failed.parse_run_id, succeeded.parse_run_id)
        self.assertEqual(self.rows(), [("FAILED", "PARSE_INVALID_HEADER", 1), ("SUCCEEDED", None, 2)])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM audit_event WHERE event_type='parse_started'"
            ).fetchone()[0], 2)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM audit_event WHERE event_type='parse_finished'"
            ).fetchone()[0], 2)

    def test_multiple_targets_require_explicit_selection(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            row = db.execute("SELECT case_id,created_at FROM parsing_target").fetchone()
            db.execute("INSERT INTO parsing_target(target_id,case_id,profile_key,profile_version,"
                       "target_fingerprint,target_status,created_at) VALUES(?,?,?,?,'second','READY',?)",
                       (uuid4().bytes, row[0], "hover.x1_pro.aircraft.package_info", "1", row[1]))
        with self.assertRaises(ParserError) as caught:
            self.service.run(self.workspace, path_mode="logical")
        self.assertEqual(caught.exception.diagnostic.code, "TARGET_SELECTION_REQUIRED")
        result = self.service.run(self.workspace, self.target_id, path_mode="logical")
        self.assertEqual(result.status, "SUCCEEDED")

    def test_list_targets_reads_the_selected_database_without_starting_parsing(self):
        code, output, error = self.cli("--list-targets")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["targets"][0]["target_id"], str(self.target_id))
        self.assertEqual(self.rows(), [])

    def test_service_stream_is_ready_for_memory_mapping(self):
        with self.service.stream(self.workspace, path_mode="logical") as stream:
            records = list(stream)
        self.assertEqual(stream.result.status, "SUCCEEDED")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].file_ref, self.file_id)


if __name__ == "__main__":
    unittest.main()
