"""Exercise evidence identity, error policy, and SQLite resource budgets."""

from contextlib import closing
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.sqlite_reader import SqliteReader
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore, _public
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition


class ParserIntegrityTests(unittest.TestCase):
    def setUp(self):
        from test_prepared_handoff import HandoffTests
        self.fixture = HandoffTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        self.source = self.fixture.prepared.targets[0].files[0].work_path
        self.target_id = self.fixture.prepared.targets[0].target_id
        self.file_id = self.fixture.prepared.targets[0].files[0].file_entry_id
        self.store = EvidenceStore(self.db)
        self.registry = self.fixture.registry

    def target(self):
        return self.store.load_target(self.target_id, {self.file_id: self.source})

    def configure(self, reader, options=None, decoder=None):
        spec, = self.registry.available()
        registry = PluginRegistry()
        registry.register(replace(spec, extractions=(ExtractionDefinition(
            "primary", reader, "sample_record", options or {}, decoder=decoder),)))
        return registry

    def payload(self, value):
        self.source.write_bytes(value)
        digest = hashlib.sha256(value).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE file_entry SET sha256=?,size_bytes=?", (digest, len(value)))
            db.execute("UPDATE target_file SET content_hash_snapshot=?", (digest,))

    def test_reader_uses_verified_bytes_when_original_is_replaced_and_restored(self):
        original = self.source.read_bytes()
        source_path = self.source
        class ReplacingReader:
            reader_version = "synthetic-v1"
            def read_source(reader, source, options):
                source_path.write_bytes(b"!" * len(original))
                try:
                    value = source.read_document()
                finally:
                    source_path.write_bytes(original)
                locator = {"kind": "binary", "byte_offset": 0, "byte_length": len(value)}
                yield ReadRecord((ParsedField("value", value, data_type="bytes", locator=locator),), locator)
        registry = self.configure("replace-v1")
        result = ParserRunner(registry, readers={"replace-v1": ReplacingReader()}).run(self.target(), self.store)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.records[0].fields[0].value, original)

    def test_open_descriptor_rejects_path_replacement(self):
        replacement = self.source.with_name("replacement")
        replacement.write_bytes(b"wrong")
        real_open = os.open
        def switch(path, flags, *args, **kwargs):
            if Path(path) == self.source:
                os.replace(replacement, self.source)
            return real_open(path, flags, *args, **kwargs)
        with patch("cerberus_engine.parsing.readers.source.os.open", side_effect=switch):
            with self.assertRaises(ParserError) as caught:
                with ReaderSource(self.source).open_binary():
                    pass
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_IDENTITY_CHANGED")

    def test_target_change_is_persisted_as_failed(self):
        def consume(record):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE parsing_target SET target_fingerprint='changed'")
        outcome, = run_prepared_input(self.fixture.prepared, self.registry, consume)
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertTrue(outcome.result.persistence_confirmed)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,error_code FROM parse_run").fetchone(),
                             ("FAILED", "INPUT_TARGET_CHANGED"))
            started = json.loads(db.execute("SELECT event_detail FROM audit_event WHERE event_type='parse_started'").fetchone()[0])
            self.assertIn("target_fingerprint", started["target_snapshot"])
            self.assertEqual(started["target_snapshot"]["members"][0]["content_hash_snapshot"],
                             self.fixture.prepared.targets[0].files[0].content_hash_snapshot)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_member_change_is_persisted_as_failed(self):
        def consume(record):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE target_file SET is_required=0")
        outcome, = run_prepared_input(self.fixture.prepared, self.registry, consume)
        self.assertEqual(outcome.result.status, "FAILED")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,error_code FROM parse_run").fetchone(),
                             ("FAILED", "INPUT_TARGET_CHANGED"))

    def test_input_platform_change_is_persisted_as_failed(self):
        def consume(record):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE input_source SET source_platform='ios'")
        outcome, = run_prepared_input(self.fixture.prepared, self.registry, consume)
        self.assertEqual(outcome.result.status, "FAILED")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,error_code FROM parse_run").fetchone(),
                             ("FAILED", "INPUT_TARGET_CHANGED"))

    def test_malformed_srt_is_not_successfully_committed(self):
        self.payload(b"bad subtitle block")
        result = ParserRunner(self.configure("srt-v1")).run(self.target(), self.store)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.records, ())
        self.assertEqual(result.diagnostics[-1].code, "PARSE_INVALID_SRT")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,error_code FROM parse_run").fetchone(),
                             ("FAILED", "PARSE_INVALID_SRT"))

    def test_mixed_srt_keeps_only_provisional_count(self):
        self.payload(b"1\n00:00:00,000 --> 00:00:01,000\nok\n\nbroken")
        result = ParserRunner(self.configure("srt-v1")).run(self.target(), self.store)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.produced_record_count, 1)
        self.assertEqual(result.records, ())
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,parsed_record_count FROM parse_run").fetchone(),
                             ("FAILED", 1))

    def test_record_warning_remains_explicit_in_successful_output(self):
        def decode(record):
            diagnostic = Diagnostic("PARSE_RECOVERED", "Synthetic recoverable condition.", "test",
                                    scope="record", severity="warning")
            return replace(record, fields=(replace(record.fields[0], diagnostic=diagnostic),))
        result = ParserRunner(self.configure("text-v1", decoder=decode)).run(self.target(), self.store)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertTrue(all(d.severity == "warning" for d in result.diagnostics))
        self.assertTrue(result.diagnostics)

    def test_invalid_output_is_structured_and_audited(self):
        for name, value in (("field_path", 123), ("occurrence", False), ("field_id", "bad-id"), ("context", 7)):
            def decode(record, name=name, value=value):
                item = record.fields[0]
                object.__setattr__(item, name, value)
                return record
            result = ParserRunner(self.configure("text-v1", decoder=decode)).run(self.target(), self.store)
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.diagnostics[-1].code, "PLUGIN_INVALID_OUTPUT")

    def test_bad_plugin_mappings_are_rejected_at_registration(self):
        spec, = self.registry.available()
        for kwargs in ({"options": 7}, {"context": 7}, {"options": {"companions": []}},
                       {"options": {"companions": {"wal": 3}}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ParserError) as caught:
                PluginRegistry().register(replace(spec, extractions=(ExtractionDefinition(
                    "primary", "text-v1", "sample_record", **kwargs),)))
            self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")

    def test_sqlite_limit_is_audited(self):
        database = self.source.with_suffix(".sqlite")
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE payload(value BLOB)")
            db.execute("INSERT INTO payload VALUES(zeroblob(10485760))")
        self.payload(database.read_bytes())
        result = ParserRunner(self.configure("sqlite-v1", {"table": "payload"}),
                              max_document_bytes=1024).run(self.target(), self.store)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.records, ())
        self.assertEqual(result.diagnostics[-1].code, "SQLITE_ROW_LIMIT")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT error_code FROM parse_run").fetchone(), ("SQLITE_ROW_LIMIT",))


class SqliteBudgetTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "test.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE payload(id INTEGER PRIMARY KEY, value TEXT)")
            db.executemany("INSERT INTO payload VALUES(?,?)", ((i, "secret" + str(i) + "x" * 120) for i in range(20)))
        self.source = ReaderSource(self.path)

    def failure(self, code, options, source=None):
        with self.assertRaises(ParserError) as caught:
            list(SqliteReader().read_source(source or self.source, {"table": "payload", **options}))
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_result_and_cell_budgets(self):
        self.failure("SQLITE_RESULT_LIMIT", {"max_result_bytes": 256})
        self.failure("SQLITE_CELL_LIMIT", {"max_cell_bytes": 64})

    def test_scratch_budget_includes_companions(self):
        wal = self.path.with_suffix(".wal")
        wal.write_bytes(b"x" * 1024)
        source = ReaderSource(self.path, companions={"wal": wal})
        self.failure("SQLITE_SCRATCH_LIMIT", {"max_scratch_bytes": self.path.stat().st_size + 512}, source)

    def test_scratch_free_space_is_reserved(self):
        with patch("cerberus_engine.parsing.readers.sqlite_reader.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.failure("SQLITE_SCRATCH_SPACE", {})

    def test_query_identity_includes_typed_parameters_without_leaking_them(self):
        query = "SELECT id,value FROM payload WHERE id=?"
        first, = SqliteReader().read_source(self.source, {"query": query, "params": [1]})
        second, = SqliteReader().read_source(self.source, {"query": query, "params": [2]})
        self.assertNotEqual(first.locator["query_sha256"], second.locator["query_sha256"])
        self.assertNotIn("params", first.locator)
        from cerberus_engine.parsing.readers.sqlite_reader import _query_digest
        self.assertEqual(_query_digest(query, {"a": 1, "b": b"secret"}),
                         _query_digest(query, {"b": b"secret", "a": 1}))
        self.assertNotEqual(_query_digest(query, [1]), _query_digest(query, ["1"]))

    def test_logical_locations_survive_redaction(self):
        value = _public({"locator": {"pointer": "/flight/0/lat", "path": "/DJI/flight.srt"},
                         "logical_path": "/DJI/flight.srt", "work_path": "/tmp/work/file"})
        self.assertEqual(value["locator"]["pointer"], "/flight/0/lat")
        self.assertEqual(value["logical_path"], "/DJI/flight.srt")
        self.assertEqual(value["work_path"], "[local path redacted]")


def detection_available():
    try:
        return importlib.util.find_spec("cerberus_engine.detection.service") is not None
    except ModuleNotFoundError:
        return False


@unittest.skipUnless(detection_available(), "Artifact detection is supplied by PR #17")
class FreshDetectionTests(unittest.TestCase):
    def test_fresh_evidence_to_registered_plugin(self):
        from cerberus_engine.cases.session import CaseSession
        from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
        from cerberus_engine.detection.models import DetectionRule, FormatProbe
        from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
        from cerberus_engine.plugin_runtime.contracts import DetectionBinding, PluginSpec
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "sample.json").write_text('{"value": 1}', encoding="utf-8")
            registry = PluginRegistry()
            registry.register(PluginSpec("synthetic.case", "1", "synthetic.case.aircraft.json", "1", "1",
                "cerberus-parsed-record-draft-v1", (ExtractionDefinition("primary", "json-v1", "sample_record"),),
                (DetectionBinding("synthetic.json", None, data_format="json"),)))
            rule = DetectionRule("synthetic.json", lambda path, parents: "S1" if path.endswith("sample.json") else None,
                                 lambda stream, path: FormatProbe("json", None, "identified", "Synthetic JSON"))
            with CaseSession(root / "case", aircraft_model="Synthetic") as case:
                item, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
                records = []
                outcome, = detect_and_parse_inputs(case, (item.input_source_id,), registry, records.append, rules=(rule,))
                self.assertEqual(len(outcome.prepared_target_ids), 1)
                self.assertEqual(outcome.targets[0].result.status, "SUCCEEDED")
                original_id = outcome.prepared_target_ids[0]
                self.assertEqual(records[0].execution.profile_id, "synthetic.case.aircraft.json")
                registry.resolve(records[0].execution.profile_id, records[0].execution.profile_revision)
                with closing(sqlite3.connect(item.database_path)) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                original_spec, = registry.available()
                unbound = PluginRegistry()
                unbound.register(replace(original_spec, detection_bindings=()))
                unreadable = PluginRegistry()
                unreadable.register(replace(original_spec, extractions=(ExtractionDefinition(
                    "primary", "missing-v1", "sample_record"),)))
                for unavailable in (PluginRegistry(), unbound, unreadable):
                    blocked, = detect_and_parse_inputs(case, (item.input_source_id,), unavailable,
                                                       lambda record: self.fail("No blocked target may run"), rules=(rule,))
                    self.assertEqual(blocked.prepared_target_ids, ())
                    self.assertTrue(any(c.status == "BLOCKED" for c in blocked.detection.candidates))
                    with closing(sqlite3.connect(item.database_path)) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone(), (1,))
                        self.assertEqual(db.execute("SELECT target_status FROM parsing_target WHERE target_id=?",
                                                    (original_id.bytes,)).fetchone(), ("BLOCKED",))
                resumed, = detect_and_parse_inputs(case, (item.input_source_id,), registry,
                                                   lambda record: None, rules=(rule,))
                self.assertEqual(resumed.prepared_target_ids, (original_id,))
                with closing(sqlite3.connect(item.database_path)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone(), (2,))
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
