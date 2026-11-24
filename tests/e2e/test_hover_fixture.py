"""Exercise fresh Evidence fixtures with synthetic and optional real source data."""

import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from uuid import UUID

from eng.prepare_hover_fixture import PACKAGE_FIELDS, prepare_fixture
from cerberus_engine.parsing.errors import ParserError


ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_SOURCE = ROOT / "tests/fixtures/hover_package_synthetic/package.info"


def run_manifest(manifest_path: Path):
    from cerberus_engine.parsing.runner import ParserRunner
    from cerberus_engine.persistence.evidence import EvidenceStore
    from cerberus_engine.plugin_runtime import PluginRegistry

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    folder = manifest_path.parent
    store = EvidenceStore(folder / manifest["evidence_db"])
    work_paths = {UUID(identity): folder / path for identity, path in manifest["work_paths"].items()}
    target = store.load_target(UUID(manifest["target_id"]), work_paths)
    registry = PluginRegistry()
    registry.load_path(ROOT / "plugins/hover_x1_pro/plugin.py")
    return manifest, ParserRunner(registry).run(target, store=store)


class FixturePreparationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "fixtures"

    def prepare(self):
        return prepare_fixture(SYNTHETIC_SOURCE, self.output, fixture_kind="synthetic")

    def test_fresh_merged_schema_and_uuid_blob_references(self):
        path = self.prepare()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        with closing(sqlite3.connect(path.parent / "evidence.sqlite")) as db:
            db.execute("PRAGMA foreign_keys=ON")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM input_source").fetchone()[0], 1)
            source_kind, source_hash = db.execute("SELECT source_kind,source_sha256 FROM input_source").fetchone()
            self.assertEqual(source_kind, "FS_FOLDER")
            self.assertIsNone(source_hash)
            row = db.execute("SELECT target_id FROM parsing_target").fetchone()
            self.assertIsInstance(row[0], bytes)
            self.assertEqual(len(row[0]), 16)
            self.assertEqual(UUID(bytes=row[0]), UUID(manifest["target_id"]))
            self.assertEqual(db.execute("SELECT evidence_revision FROM investigation_case").fetchone()[0], 1)
        self.assertEqual(manifest["source_provenance"]["fixture_kind"], "synthetic")
        self.assertFalse(manifest["source_provenance"]["image_hash_recomputed"])

    def test_preparing_again_preserves_previous_fixture(self):
        first = self.prepare()
        snapshot = first.read_bytes()
        second = self.prepare()
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), snapshot)

    def test_expected_hash_is_checked_before_writing(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            prepare_fixture(SYNTHETIC_SOURCE, self.output, expected_sha256="0" * 64)
        self.assertFalse(self.output.exists())

    def test_parsed_values_and_byte_locations_match_source(self):
        path = self.prepare()
        manifest, result = run_manifest(path)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.diagnostics, ())
        record = result.records[0]
        self.assertEqual(record.target_id, UUID(manifest["target_id"]))
        self.assertEqual(tuple(field.field_path for field in record.fields), PACKAGE_FIELDS)
        source_bytes = (path.parent / next(iter(manifest["work_paths"].values()))).read_bytes()
        self.assertEqual(
            hashlib.sha256(source_bytes).hexdigest(),
            manifest["source_provenance"]["prepared_sha256"],
        )
        for field in record.fields:
            expected = manifest["expected_fields"][field.field_path]
            self.assertEqual(field.value_state, "present")
            self.assertEqual(field.value, expected["value"])
            self.assertEqual(field.data_type, expected["data_type"])
            for key, value in expected["locator"].items():
                self.assertEqual(field.locator[key], value)
            start, length = field.locator["byte_offset"], field.locator["byte_length"]
            self.assertEqual(source_bytes[start:start + length].decode("utf-8"), field.value)
        with closing(sqlite3.connect(path.parent / manifest["evidence_db"])) as db:
            status, count = db.execute(
                "SELECT parse_status,parsed_record_count FROM parse_run WHERE parse_run_id=?",
                (result.parse_run_id.bytes,),
            ).fetchone()
            self.assertEqual((status, count), ("SUCCEEDED", 1))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_missing_work_file_is_rejected_before_the_first_successful_attempt(self):
        path = self.prepare()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        work_file = path.parent / next(iter(manifest["work_paths"].values()))
        source = work_file.read_bytes()
        work_file.unlink()
        with self.assertRaises(ParserError) as caught:
            run_manifest(path)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_NOT_FOUND")
        work_file.write_bytes(source)
        _, succeeded = run_manifest(path)
        self.assertEqual(succeeded.status, "SUCCEEDED")
        with closing(sqlite3.connect(path.parent / "evidence.sqlite")) as db:
            rows = db.execute(
                "SELECT attempt_number,parse_status,error_code FROM parse_run ORDER BY attempt_number"
            ).fetchall()
            self.assertEqual(rows, [(1, "SUCCEEDED", None)])
            count = db.execute(
                "SELECT count(*) FROM audit_event WHERE event_type='PARSE_DIAGNOSTIC' AND file_entry_id IS NOT NULL"
            ).fetchone()[0]
            self.assertEqual(count, 0)

    def test_tampered_work_file_fails_without_committed_output(self):
        path = self.prepare()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        work_file = path.parent / next(iter(manifest["work_paths"].values()))
        work_file.write_bytes(b"tampered")
        with self.assertRaises(ParserError) as caught:
            run_manifest(path)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_HASH_MISMATCH")
        with closing(sqlite3.connect(path.parent / "evidence.sqlite")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM parse_run").fetchone()[0], 0)

    def test_cancellation_before_parsing_does_not_allocate_an_attempt(self):
        from cerberus_engine.parsing.runner import ParserRunner
        from cerberus_engine.persistence.evidence import EvidenceStore
        from cerberus_engine.plugin_runtime import PluginRegistry
        path = self.prepare()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        store = EvidenceStore(path.parent / "evidence.sqlite")
        locations = {UUID(key): path.parent / value for key, value in manifest["work_paths"].items()}
        target = store.load_target(UUID(manifest["target_id"]), locations)
        registry = PluginRegistry()
        registry.load_path(ROOT / "plugins/hover_x1_pro/plugin.py")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry).run(target, store, cancel)
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")
        with closing(sqlite3.connect(path.parent / "evidence.sqlite")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM parse_run").fetchone()[0], 0)

    def test_existing_summary_does_not_start_a_hidden_run(self):
        from contextlib import redirect_stderr
        import io
        from cerberus_engine.__main__ import main
        path = self.prepare()
        summary = path.parent / "summary.json"
        summary.write_text("existing", encoding="utf-8")
        error_output = io.StringIO()
        with redirect_stderr(error_output):
            exit_code = main(["--manifest", str(path), "--summary", str(summary)])
        self.assertEqual(exit_code, 2)
        self.assertEqual(json.loads(error_output.getvalue())["error"]["code"], "ARTIFACT_ALREADY_EXISTS")
        with closing(sqlite3.connect(path.parent / "evidence.sqlite")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)
        self.assertEqual(summary.read_text(encoding="utf-8"), "existing")


@unittest.skipUnless(os.environ.get("CERBERUS_HOVER_FIXTURE"), "Set CERBERUS_HOVER_FIXTURE for the local real sample")
class RealHoverFixtureTests(unittest.TestCase):
    def test_real_package_record_and_original_locations(self):
        path = Path(os.environ["CERBERUS_HOVER_FIXTURE"]).resolve(strict=True)
        manifest, result = run_manifest(path)
        self.assertEqual(manifest["source_provenance"]["fixture_kind"], "real")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        record = result.records[0]
        for field in record.fields:
            expected = manifest["expected_fields"][field.field_path]
            self.assertEqual(field.value, expected["value"])
            self.assertEqual(field.value_state, "present")
            for key, value in expected["locator"].items():
                self.assertEqual(field.locator[key], value)
        work_file = path.parent / next(iter(manifest["work_paths"].values()))
        self.assertEqual(
            hashlib.sha256(work_file.read_bytes()).hexdigest(),
            manifest["source_provenance"]["prepared_sha256"],
        )
        self.assertFalse(manifest["source_provenance"]["image_hash_recomputed"])
        with closing(sqlite3.connect(path.parent / manifest["evidence_db"])) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
