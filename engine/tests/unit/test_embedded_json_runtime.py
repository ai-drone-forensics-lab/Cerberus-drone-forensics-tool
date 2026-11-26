"""Plugin definitions request embedded decoding without opening readers."""

import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


class EmbeddedRuntimeTests(unittest.TestCase):
    def make_runner(self, folder, content):
        path = Path(folder) / "analytics.sqlite"
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE analytics(id INTEGER PRIMARY KEY, content TEXT)")
            db.execute("INSERT INTO analytics VALUES(1, ?)", (content,))
            db.commit()
        finally:
            db.close()
        rules = {"table": "analytics", "embedded_json_fields": {
            "content": {"record_kind": "analytics_content", "embedded_json_fields": {
                "/attributes/drone_log": {"record_kind": "drone_log"}}}}}
        registry = PluginRegistry()
        registry.register(PluginSpec("synthetic.fixture.aircraft.analytics", "1", "synthetic.fixture.aircraft.analytics", "1", "1",
                                    "cerberus-parsed-record-draft-v1",
                                    (ExtractionDefinition("main", "sqlite-v1", "analytics_row", rules),)))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        file = TargetFile(uuid4(), uuid4(), "/analytics.sqlite", "main", True, path, digest, digest)
        target = ParsingTarget(uuid4(), uuid4(), "synthetic.fixture.aircraft.analytics", "1", "READY", (file,))
        return ParserRunner(registry), target

    def test_sqlite_content_then_nested_json_keeps_parent_raw_and_relationships(self):
        content = json.dumps({"attributes": {"drone_log": json.dumps({"event": "synthetic", "tick": 0})}})
        with tempfile.TemporaryDirectory() as folder:
            runner, target = self.make_runner(folder, content)
            result = runner.run(target)
            self.assertEqual(result.status, "SUCCEEDED")
            self.assertEqual([record.record_kind for record in result.records],
                             ["analytics_row", "analytics_content", "drone_log"])
            parent, child, nested = result.records
            self.assertEqual(next(field.value for field in parent.fields if field.field_path == "content"), content)
            self.assertEqual(child.parent_locator["field_path"], "content")
            self.assertEqual(nested.parent_locator["field_path"], "/attributes/drone_log")
            self.assertEqual(next(field.value for field in nested.fields if field.field_path == "/tick"), 0)
            self.assertEqual(parent.file_ref, nested.file_ref)

    def test_bad_embedded_json_preserves_raw_parent_and_field_diagnostic(self):
        with tempfile.TemporaryDirectory() as folder:
            runner, target = self.make_runner(folder, "{broken")
            result = runner.run(target)
            self.assertEqual(result.status, "SUCCEEDED")
            self.assertEqual(len(result.records), 2)
            self.assertEqual(result.records[1].fields[0].value_state, "unreadable")
            self.assertEqual(result.records[1].fields[0].context["embedded_source_value"], "{broken")
            self.assertEqual(result.diagnostics[0].file_ref, target.files[0].file_entry_id)

    def test_cancel_while_expanding_does_not_confirm_partial_output(self):
        with tempfile.TemporaryDirectory() as folder:
            runner, target = self.make_runner(folder, '{"attributes": {"drone_log": "{}"}}')
            cancel = threading.Event()
            with runner.stream(target, cancel=cancel) as stream:
                next(stream)
                cancel.set()
                self.assertEqual(list(stream), [])
            self.assertEqual(stream.result.status, "CANCELLED")
            self.assertEqual(stream.result.produced_record_count, 1)


if __name__ == "__main__":
    unittest.main()
