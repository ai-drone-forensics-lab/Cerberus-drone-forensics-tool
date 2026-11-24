"""Validate explicit registration independently of source discovery."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from uuid import UUID


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "engine/src")]

from eng.register_hover_validation import register_samples


class HoverRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.output = self.base / "registered"
        self.ddl = ROOT / "database/evidence/migrations/0001_init.sql"
        self.ddl_hash = hashlib.sha256(self.ddl.read_bytes()).hexdigest()

    def sample(self, name="metadata", *, source=None, **changes):
        source = source or self.source / "system" / "metadata.json"
        source.parent.mkdir(parents=True, exist_ok=True)
        if not source.exists():
            source.write_text('{"device":{"serial":"test-1","count":7}}', encoding="utf-8")
        value = {"name": name, "source": str(source), "source_root": str(self.source),
                 "source_platform": "aircraft", "reader_id": "json-v1", "options": {},
                 "classification": "synthetic", "source_note": "Synthetic registration test"}
        value.update(changes)
        return value

    def register(self, samples, **options):
        path = self.base / "samples.json"
        path.write_text(json.dumps({"samples": samples}), encoding="utf-8")
        arguments = {"ddl_path": self.ddl, "ddl_source_ref": "repository-test-copy",
                     "ddl_sha256": self.ddl_hash, **options}
        manifest = register_samples(path, self.output, **arguments)
        return manifest, json.loads(manifest.read_text(encoding="utf-8"))

    def test_groups_have_one_source_each_shared_case_and_no_parse_runs(self):
        aircraft = self.sample()
        android_root = self.base / "android"
        android_root.mkdir()
        android = self.sample("android", source=android_root / "preferences" / "metadata.json",
                              source_root=str(android_root), source_platform="android")
        path, registration = self.register([aircraft, android])
        self.assertEqual(len(registration["groups"]), 2)
        self.assertTrue(registration["validation_only"])
        self.assertEqual(registration["ddl"]["sha256"], self.ddl_hash)
        cases = set()
        for group in registration["groups"]:
            with closing(sqlite3.connect(path.parent / group["evidence_db"])) as db:
                cases.add(db.execute("SELECT case_id FROM investigation_case").fetchone()[0])
                self.assertEqual(db.execute("SELECT count(*) FROM input_source").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                metadata = json.loads(db.execute("SELECT source_metadata FROM input_source").fetchone()[0])
                self.assertTrue(metadata["validation_only"])
                self.assertIsNone(db.execute("SELECT source_sha256 FROM input_source").fetchone()[0])
        self.assertEqual(cases, {UUID(registration["case_id"]).bytes})

    def test_relative_paths_and_original_hashes_survive_duplicate_basenames(self):
        first = self.sample("first", source=self.source / "one" / "same.json")
        second = self.sample("second", source=self.source / "two" / "same.json")
        Path(second["source"]).write_text('{"different":true}', encoding="utf-8")
        originals = {str(Path(row["source"]).resolve()): Path(row["source"]).read_bytes() for row in (first, second)}
        path, registration = self.register([first, second])
        group = registration["groups"][0]
        self.assertEqual({item["logical_path"] for item in group["files"]}, {"/one/same.json", "/two/same.json"})
        for entry in group["files"]:
            copy = path.parent / group["work_dir"] / entry["work_relative_path"]
            self.assertEqual(copy.read_bytes(), originals[entry["source"]])
            self.assertEqual(Path(entry["source"]).read_bytes(), originals[entry["source"]])
            self.assertEqual(hashlib.sha256(copy.read_bytes()).hexdigest(), entry["sha256"])

    def test_multiple_profiles_reuse_file_entry(self):
        first = self.sample()
        second = {**first, "name": "raw-lines", "reader_id": "text-v1"}
        path, registration = self.register([first, second])
        group = registration["groups"][0]
        self.assertEqual(len(group["files"]), 1)
        self.assertEqual(len(group["targets"]), 2)
        with closing(sqlite3.connect(path.parent / group["evidence_db"])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_entry").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(DISTINCT file_entry_id) FROM target_file").fetchone()[0], 1)

    def test_generated_generic_plugin_runs_through_parser_service(self):
        from cerberus_engine.parsing.service import ParserService
        from cerberus_engine.plugin_runtime import PluginRegistry
        source = self.sample()
        path, registration = self.register([source])
        group, = registration["groups"]
        target, = group["targets"]
        registry = PluginRegistry()
        registry.load_path(path.parent / registration["plugin_path"])
        service = ParserService(path.parent / group["evidence_db"], registry)
        mapping = json.loads((path.parent / group["folder"] / target["file_map"]).read_text(encoding="utf-8"))
        result = service.run(path.parent / group["work_dir"], UUID(target["target_id"]),
                             file_map={UUID(identity): value for identity, value in mapping.items()})
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        values = {field.field_path: field.value for field in result.records[0].fields}
        self.assertIn("test-1", values.values())
        self.assertIn(7, values.values())
        self.assertTrue(all(record.file_ref for record in result.records))

    def test_sqlite_companions_require_explicit_declaration_and_keep_roles(self):
        source = self.source / "databases" / "flight.db"
        source.parent.mkdir()
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE flight (value TEXT)")
        wal = Path(str(source) + "-wal")
        wal.write_bytes(b"synthetic-wal-for-registration")
        sample = self.sample(source=source, reader_id="sqlite-v1", options={"table": "flight"})
        with self.assertRaisesRegex(ValueError, "wal.*not declared"):
            self.register([sample])
        self.assertFalse(self.output.exists())
        sample["companions"] = {"wal": str(wal)}
        path, registration = self.register([sample])
        group, = registration["groups"]
        target, = group["targets"]
        self.assertEqual(set(target["file_roles"]), {"main", "wal"})
        self.assertEqual(target["definition"]["options"]["companions"], {"wal": "wal"})
        self.assertEqual((path.parent / group["work_dir"] / "databases/flight.db-wal").read_bytes(), wal.read_bytes())

    def test_wrong_pinned_ddl_hash_is_rejected_before_output(self):
        with self.assertRaisesRegex(ValueError, "DDL SHA-256"):
            self.register([self.sample()], ddl_sha256="0" * 64)
        self.assertFalse(self.output.exists())

    def test_file_limit_and_source_root_escape_are_rejected_before_output(self):
        sample = self.sample()
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.register([sample], max_file_bytes=1)
        sample["source_root"] = str(self.base / "other")
        (self.base / "other").mkdir()
        with self.assertRaisesRegex(ValueError, "within.*source_root"):
            self.register([sample])
        self.assertFalse(self.output.exists())

    def test_output_cannot_change_the_source_inventory(self):
        self.output = self.source / "new-workspace"
        with self.assertRaisesRegex(ValueError, "outside every source root"):
            self.register([self.sample()])
        self.assertFalse(self.output.exists())

    def test_verifier_reports_success_and_expected_negative_separately(self):
        from eng.verify_hover_registration import verify_registration
        valid = self.sample(expected_record_count=1)
        invalid = self.sample("invalid", source=self.source / "invalid.json", expected_status="FAILED",
                              expected_error_code="PARSE_INVALID_JSON", expected_record_count=0)
        Path(invalid["source"]).write_text("{", encoding="utf-8")
        path, registration = self.register([valid, invalid])
        negative = registration["groups"][0]["targets"][1]
        self.assertEqual(negative["expected_status"], "FAILED")
        self.assertEqual(negative["expected_error_code"], "PARSE_INVALID_JSON")
        summary_path = verify_registration(path, self.base / "verification")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(summary["passed"], 2)
        self.assertEqual(summary["parse_succeeded"], 1)
        self.assertEqual(summary["expected_failures_confirmed"], 1)
        self.assertEqual(len(summary["groups"][0]["sql_after"]["parse_runs"]), 2)
        previews = json.loads(summary_path.with_name("records-preview.json").read_text(encoding="utf-8"))
        self.assertEqual(len(previews[0]["records"]), 1)
        self.assertEqual(previews[1]["records"], [])
        with self.assertRaisesRegex(ValueError, "zero parse runs"):
            verify_registration(path, self.base / "second-verification")
        self.assertFalse((self.base / "second-verification").exists())


if __name__ == "__main__":
    unittest.main()
