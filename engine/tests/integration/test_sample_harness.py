"""Validate the external-sample harness using independent synthetic files."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from eng.test_hover_samples import run_samples


class SampleHarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.output = self.folder / "runs"

    def manifest(self, samples):
        path = self.folder / "samples.json"
        path.write_text(json.dumps({"samples": samples}), encoding="utf-8")
        return path

    def test_json_csv_and_sqlite_run_through_fresh_targets_without_source_changes(self):
        json_file = self.folder / "sample.json"
        json_file.write_text('{"value":0,"flag":false}', encoding="utf-8")
        csv_file = self.folder / "sample.csv"
        csv_file.write_bytes(b"value,note\n0,synthetic\n")
        source_db = self.folder / "sample.sqlite"
        with closing(sqlite3.connect(source_db)) as db, db:
            db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY, value BLOB)")
            db.execute("INSERT INTO sample VALUES(1, ?)", (b"\x00\xff",))
        sources = [json_file, csv_file, source_db]
        hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
        specs = [
            {"name": "json", "source": str(json_file), "reader_id": "json-v1", "expected_fields": ["/value", "/flag"]},
            {"name": "csv", "source": str(csv_file), "reader_id": "csv-v1", "expected_fields": ["value", "note"]},
            {"name": "sqlite", "source": str(source_db), "reader_id": "sqlite-v1", "options": {"table": "sample"},
             "expected_fields": ["id", "value"]},
        ]
        for spec in specs:
            spec.update(classification="generated-reference", expected_min_records=1)
        path = self.manifest(specs)
        folder = run_samples(path, self.output)
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["passed"], 3)
        self.assertTrue(all(row["parse_status"] == "SUCCEEDED" for row in summary["samples"]))
        self.assertTrue(all(all(row["checks"].values()) for row in summary["samples"]))
        for source, digest in hashes.items():
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        for result in summary["samples"]:
            with closing(sqlite3.connect(result["evidence_db"])) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT length(input_source_id) FROM input_source").fetchone()[0], 16)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("SELECT count(*) FROM input_source").fetchone()[0], 1)
        second = run_samples(path, self.output)
        self.assertNotEqual(second, folder)
        self.assertTrue((folder / "RESULTS.md").is_file())

    def test_late_jsonl_failure_preserves_count_but_not_confirmed_preview(self):
        source = self.folder / "broken.jsonl"
        source.write_bytes(b'{"value":1}\n{"broken":\n')
        path = self.manifest([{"name": "broken", "source": str(source), "reader_id": "jsonl-v1",
                               "classification": "generated-reference"}])
        folder = run_samples(path, self.output)
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        row = summary["samples"][0]
        self.assertEqual((row["status"], row["parse_status"], row["record_count"]), ("FAIL", "FAILED", 1))
        self.assertTrue(row["checks"]["run_state_and_count"])
        preview = json.loads((folder / "records-preview.json").read_text(encoding="utf-8"))
        self.assertEqual(preview[0]["records"], [])

    def test_zero_rows_can_pass_but_unmet_expectations_fail_validation(self):
        source = self.folder / "empty.sqlite"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")
        path = self.manifest([{"name": "empty", "source": str(source), "reader_id": "sqlite-v1",
                               "classification": "generated-reference", "options": {"table": "sample"}}])
        folder = run_samples(path, self.output)
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["samples"][0]["record_count"], 0)
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["samples"][0]["expected_min_records"] = 1
        path.write_text(json.dumps(spec), encoding="utf-8")
        failed_folder = run_samples(path, self.output)
        failed = json.loads((failed_folder / "summary.json").read_text(encoding="utf-8"))["samples"][0]
        self.assertEqual((failed["parse_status"], failed["status"]), ("SUCCEEDED", "FAIL"))

    def test_size_limit_rejects_source_before_reading_it_into_a_work_copy(self):
        source = self.folder / "large.json"
        source.write_bytes(b"{}" * 20)
        path = self.manifest([{"name": "oversize", "source": str(source), "reader_id": "json-v1"}])
        folder = run_samples(path, self.output, max_file_bytes=10)
        row = json.loads((folder / "summary.json").read_text(encoding="utf-8"))["samples"][0]
        self.assertEqual(row["parse_status"], "NOT_STARTED")
        self.assertEqual(row["status"], "FAIL")
        self.assertFalse((Path(row["evidence_db"])).exists())


if __name__ == "__main__":
    unittest.main()
