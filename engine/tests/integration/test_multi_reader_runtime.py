"""Synthetic profile dispatch tests, not vendor-format support claims."""

from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.readers.csv_reader import CsvReader
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


MIGRATION = Path(__file__).resolve().parents[3] / "database/evidence/migrations/0001_init.sql"
NOW = "2026-11-23T00:00:00Z"


class _ClosingCsvReader:
    reader_version = "closing-test-csv-v1"

    def __init__(self):
        self.closed = False

    def read_source(self, source, options):
        try:
            yield from CsvReader().read_source(source, options)
        finally:
            self.closed = True


class MultiReaderRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "evidence.sqlite"
        with self.connection() as connection:
            connection.executescript(MIGRATION.read_text(encoding="utf-8"))
        self.store = EvidenceStore(self.database)
        self.calls = []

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

    def write(self, name, payload):
        path = self.root / name
        path.write_bytes(payload)
        return path

    def plugin(self, label, reader_id, options=None):
        def decoder(record):
            self.calls.append(label)
            return record

        return PluginSpec(
            plugin_id=label,
            plugin_version="synthetic-1",
            profile_key=label,
            profile_version="1",
            parser_ruleset_version=label + "-rules-1",
            output_contract_version="cerberus-parsed-record-draft-v1",
            extractions=(ExtractionDefinition(
                "primary", reader_id, "synthetic_record", options or {}, decoder,
            ),),
        )

    def register_target(self, profile, files):
        """Register new fixture IDs using the unmodified Evidence migration."""
        case_id, input_id, target_id = uuid4(), uuid4(), uuid4()
        work_paths, file_ids, digests = {}, {}, {}
        with self.connection() as connection:
            connection.execute(
                """INSERT INTO investigation_case
                   (case_id, case_name, case_number, case_status, workspace_uri, opened_at)
                   VALUES (?, 'Synthetic runtime', ?, 'OPEN', 'fixture://workspace', ?)""",
                (case_id.bytes, "SYNTHETIC-" + case_id.hex, NOW),
            )
            connection.execute(
                """INSERT INTO input_source
                   (input_source_id, case_id, source_kind, original_uri, source_platform)
                   VALUES (?, ?, 'FS_FOLDER', 'fixture://synthetic-input', 'aircraft')""",
                (input_id.bytes, case_id.bytes),
            )
            connection.execute(
                """INSERT INTO parsing_target
                   (target_id, case_id, manufacturer, device_model, data_format,
                    profile_key, profile_version, target_fingerprint, target_status, created_at)
                   VALUES (?, ?, 'SYNTHETIC', 'fixture', 'test', ?, '1', ?, 'READY', ?)""",
                (target_id.bytes, case_id.bytes, profile, target_id.hex, NOW),
            )
            for role, path, required in files:
                file_id = uuid4()
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                file_ids[role] = file_id
                digests[role] = digest
                work_paths[file_id] = path
                connection.execute(
                    """INSERT INTO file_entry
                       (file_entry_id, input_source_id, entry_type, logical_path,
                        size_bytes, sha256, hash_status, access_state, discovered_at)
                       VALUES (?, ?, 'FILE', ?, ?, ?, 'VERIFIED', 'READABLE', ?)""",
                    (file_id.bytes, input_id.bytes, "/" + path.name,
                     path.stat().st_size, digest, NOW),
                )
                connection.execute(
                    """INSERT INTO target_file
                       (target_file_id, target_id, file_entry_id, file_role,
                        is_required, content_hash_snapshot) VALUES (?, ?, ?, ?, ?, ?)""",
                    (uuid4().bytes, target_id.bytes, file_id.bytes, role, int(required), digest),
                )
        return SimpleNamespace(
            target=self.store.load_target(target_id, work_paths),
            target_id=target_id, case_id=case_id, input_id=input_id,
            file_ids=file_ids, work_paths=work_paths, digests=digests,
        )

    def sqlite_source(self, name="source.sqlite", *, wal=False):
        path = self.root / name
        connection = sqlite3.connect(path)
        if wal:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE samples (number INTEGER PRIMARY KEY, payload BLOB)")
        connection.executemany("INSERT INTO samples VALUES (?, ?)", ((1, b"\x00raw"), (2, None)))
        connection.commit()
        if wal:
            self.addCleanup(connection.close)
        else:
            connection.close()
        return path

    def run_row(self, run_id):
        return self.query(
            "SELECT parse_status, parsed_record_count, error_code FROM parse_run WHERE parse_run_id = ?",
            (run_id.bytes,),
        )[0]

    def test_three_synthetic_profiles_dispatch_only_the_selected_plugin(self):
        csv_path = self.write("synthetic-hover.csv", b"number;label\n1;alpha\n2;beta\n")
        json_path = self.write("synthetic-dji.json", b'{"items":[{"number":7},{"number":0}]}')
        sqlite_path = self.sqlite_source("synthetic-potensic.sqlite")
        specs = (
            self.plugin("synthetic.hover.aircraft.csv", "csv-v1", {"delimiter": ";"}),
            self.plugin("synthetic.dji.aircraft.json", "json-v1", {"path": "/items", "iterate": True}),
            self.plugin("synthetic.potensic.aircraft.sqlite", "sqlite-v1", {
                "table": "samples",
                "query": "SELECT number, payload FROM samples WHERE number >= :minimum ORDER BY number DESC",
                "params": {"minimum": 1}, "identity_columns": ("number",),
            }),
        )
        registry = PluginRegistry()
        for spec in specs:
            registry.register(spec)
        results = []
        for spec, path in zip(specs, (csv_path, json_path, sqlite_path)):
            with self.subTest(profile=spec.profile_key):
                fixture = self.register_target(spec.profile_key, (("primary", path, True),))
                before = Counter(self.calls)
                result = ParserRunner(registry).run(fixture.target, self.store)
                results.append(result)
                self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
                self.assertEqual(result.produced_record_count, 2)
                self.assertEqual(Counter(self.calls) - before, Counter({spec.plugin_id: 2}))
                self.assertTrue(all(record.file_ref == fixture.file_ids["primary"] for record in result.records))
                self.assertTrue(all(record.input_source_id == fixture.input_id for record in result.records))
                self.assertTrue(all(record.parser_ruleset_version == spec.parser_ruleset_version
                                    for record in result.records))
                metadata = json.loads(self.query(
                    "SELECT event_detail FROM audit_event WHERE parse_run_id = ? AND event_type = 'parse_started'",
                    (result.parse_run_id.bytes,),
                )[0][0])
                self.assertEqual(metadata["plugin_id"], spec.plugin_id)
                self.assertIn(spec.extractions[0].reader_id, metadata["reader_versions"])
                self.assertEqual(self.run_row(result.parse_run_id), ("SUCCEEDED", 2, None))
        self.assertEqual([field.value for field in results[0].records[0].fields], ["1", "alpha"])
        self.assertEqual(results[1].records[1].fields[0].value, 0)
        self.assertEqual(results[2].records[0].fields[0].value, 2)
        self.assertEqual(results[2].records[1].fields[1].value, b"\x00raw")
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])

    def test_csv_definition_preserves_multiline_positions_and_text(self):
        source = self.write("multiline.csv", b'number;payload\n1;"alpha\nbeta"\n2;gamma\n')
        spec = self.plugin("synthetic.hover.aircraft.multiline", "csv-v1", {"delimiter": ";"})
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        result = ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        first, second = result.records
        self.assertEqual(first.fields[1].value, "alpha\nbeta")
        self.assertEqual((first.locator["line_start"], first.locator["line_end"]), (2, 3))
        self.assertEqual(second.locator["line_start"], 4)
        self.assertEqual(first.fields[1].locator["column_index"], 1)

    def test_json_path_definition_preserves_array_parents_and_value_states(self):
        source = self.write("selected.json", b'{"items":[{"number":7,"label":"alpha"},{"number":0,"label":null}]}')
        spec = self.plugin("synthetic.dji.aircraft.selection", "json-v1", {
            "path": "/items", "iterate": True, "fields": ("/number", "/label", "/optional"),
        })
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        result = ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual([record.locator["path"] for record in result.records], ["/items/0", "/items/1"])
        self.assertEqual([record.element_index for record in result.records], [0, 1])
        self.assertTrue(all(record.parent_locator["path"] == "/items" for record in result.records))
        fields = {item.field_path: item for item in result.records[1].fields}
        self.assertEqual(fields["/items/1/number"].value, 0)
        self.assertEqual(fields["/items/1/label"].value_state, "null")
        self.assertIsNone(fields["/items/1/label"].value)
        self.assertEqual(fields["/items/1/optional"].value_state, "absent")

    def test_sql_query_does_not_require_a_guessed_table_name(self):
        source = self.sqlite_source()
        spec = self.plugin("synthetic.potensic.aircraft.query", "sqlite-v1", {
            "query": "SELECT number AS selected FROM samples WHERE number = ?",
            "params": (2,), "identity_columns": ("selected",),
        })
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        result = ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(result.records[0].fields[0].value, 2)
        self.assertIsNone(result.records[0].locator["table"])
        self.assertEqual(result.records[0].locator["row_identity"], {"selected": 2})
        self.assertEqual(len(result.records[0].locator["query_sha256"]), 64)

    def test_empty_sql_query_is_a_successful_zero_record_attempt(self):
        source = self.sqlite_source()
        spec = self.plugin("synthetic.potensic.aircraft.empty", "sqlite-v1", {
            "query": "SELECT number FROM samples WHERE number < 0", "identity_columns": ("number",),
        })
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        with ParserRunner(registry).stream(fixture.target, self.store) as stream:
            self.assertEqual(list(stream), [])
        self.assertEqual(stream.result.status, "SUCCEEDED", stream.result.diagnostics)
        self.assertEqual(stream.result.produced_record_count, 0)
        self.assertEqual(stream.result.records, ())
        self.assertEqual(self.run_row(stream.result.parse_run_id), ("SUCCEEDED", 0, None))

    def test_sqlite_wal_shm_are_explicit_companions_with_evidence_refs(self):
        source = self.sqlite_source(wal=True)
        wal_path, shm_path = Path(str(source) + "-wal"), Path(str(source) + "-shm")
        self.assertTrue(wal_path.is_file())
        self.assertTrue(shm_path.is_file())
        spec = self.plugin("synthetic.potensic.aircraft.wal", "sqlite-v1", {
            "table": "samples", "columns": ("number", "payload"),
            "companions": {"wal": "sqlite_wal", "shm": "sqlite_shm"},
        })
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (
            ("primary", source, True), ("sqlite_wal", wal_path, True), ("sqlite_shm", shm_path, True),
        ))
        result = ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(result.produced_record_count, 2)
        self.assertTrue(all(record.file_ref == fixture.file_ids["primary"] for record in result.records))
        for name, role in (("wal", "sqlite_wal"), ("shm", "sqlite_shm")):
            companion = result.records[0].locator["companions"][name]
            self.assertEqual(companion["file_ref"], str(fixture.file_ids[role]))
            self.assertTrue(companion["provided"])
            self.assertTrue(companion["included_in_snapshot"])
            self.assertEqual(companion["availability"], "registered-and-available")
        for role, path in (("primary", source), ("sqlite_wal", wal_path), ("sqlite_shm", shm_path)):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), fixture.digests[role])
        self.assertEqual(self.run_row(result.parse_run_id), ("SUCCEEDED", 2, None))

    def test_unknown_profile_is_rejected_before_any_attempt_is_created(self):
        source = self.write("unknown.csv", b"number\n1\n")
        fixture = self.register_target("synthetic.fixture.aircraft.unsupported", (("primary", source, True),))
        registry = PluginRegistry()
        registry.register(self.plugin("synthetic.hover.aircraft.csv", "csv-v1"))
        with self.assertRaises(ParserError) as caught:
            with ParserRunner(registry).stream(fixture.target, self.store) as stream:
                list(stream)
        self.assertEqual(caught.exception.diagnostic.code, "PARSER_PROFILE_NOT_FOUND")
        self.assertEqual(self.query("SELECT COUNT(*) FROM parse_run"), [(0,)])

    def test_handling_one_role_does_not_cover_another_required_role_of_the_same_file(self):
        source = self.write("roles.csv", b"number\n1\n2\n")
        spec = self.plugin("synthetic.hover.aircraft.roles", "csv-v1")
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        self.query(
            """INSERT INTO target_file
               (target_file_id, target_id, file_entry_id, file_role,
                is_required, content_hash_snapshot) VALUES (?, ?, ?, 'unhandled', 1, ?)""",
            (uuid4().bytes, fixture.target_id.bytes, fixture.file_ids["primary"].bytes,
             fixture.digests["primary"]),
        )
        target = self.store.load_target(fixture.target_id, fixture.work_paths)
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry).run(target, self.store)
        self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_UNHANDLED_FILE")
        self.assertEqual(self.query("SELECT COUNT(*) FROM parse_run"), [(0,)])

    def test_ambiguous_companion_is_rejected_before_decoding_or_allocating_an_attempt(self):
        source = self.write("companions.csv", b"number\n1\n")
        first = self.write("first.bin", b"first companion")
        second = self.write("second.bin", b"second companion")
        spec = self.plugin("synthetic.fixture.aircraft.ambiguous_companion", "csv-v1", {
            "companions": {"wal": "sqlite_wal"},
        })
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (
            ("primary", source, True), ("sqlite_wal", first, True), ("sqlite_wal", second, True),
        ))
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.query("SELECT COUNT(*) FROM parse_run"), [(0,)])
        self.assertEqual(self.query("SELECT event_type,parse_run_id,reason_code FROM audit_event"),
                         [("parse_preflight_failed", None, "INPUT_TARGET_INVALID")])

    def test_early_stream_close_cancels_and_closes_the_reader_resource(self):
        source = self.write("close.csv", b"number\n1\n2\n3\n")
        spec = self.plugin("synthetic.hover.aircraft.close", "csv-v1")
        registry = PluginRegistry()
        registry.register(spec)
        reader = _ClosingCsvReader()
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        with ParserRunner(registry, readers={"csv-v1": reader}).stream(fixture.target, self.store) as stream:
            self.assertIsNone(stream.result)
            self.assertEqual(next(stream).fields[0].value, "1")
        self.assertTrue(reader.closed)
        self.assertEqual(stream.result.status, "CANCELLED")
        self.assertEqual(stream.result.produced_record_count, 1)
        self.assertEqual(stream.result.records, ())
        self.assertEqual(self.run_row(stream.result.parse_run_id), ("CANCELLED", 1, None))
        final_event = json.loads(self.query(
            "SELECT event_detail FROM audit_event WHERE parse_run_id = ? AND event_type = 'parse_finished'",
            (stream.result.parse_run_id.bytes,),
        )[0][0])
        self.assertEqual(final_event["new_status"], "CANCELLED")
        self.assertEqual(stream.result.diagnostics[-1].code, "PARSE_STREAM_CLOSED")
        source.rename(source.with_suffix(".closed"))

    def test_late_malformed_jsonl_keeps_produced_count_without_committing_output(self):
        source = self.write("late.jsonl", b'{"number":1}\n{"number":2}\n{"broken":\n')
        spec = self.plugin("synthetic.dji.aircraft.late", "jsonl-v1")
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        with ParserRunner(registry).stream(fixture.target, self.store) as stream:
            provisional = list(stream)
        self.assertEqual(len(provisional), 2)
        self.assertEqual(stream.result.status, "FAILED")
        self.assertEqual(stream.result.records, ())
        self.assertEqual(stream.result.produced_record_count, 2)
        self.assertEqual(self.run_row(stream.result.parse_run_id), ("FAILED", 2, "PARSE_INVALID_JSON"))
        self.assertEqual(stream.result.diagnostics[-1].file_ref, fixture.file_ids["primary"])
        self.assertEqual(stream.result.diagnostics[-1].locator["line_number"], 3)
        collected = ParserRunner(registry).run(fixture.target, self.store)
        self.assertEqual(collected.status, "FAILED")
        self.assertEqual(collected.records, ())
        self.assertEqual(collected.produced_record_count, 2)

    def test_collection_limit_fails_but_streaming_handles_all_rows(self):
        source = self.write("many.csv", b"number\n1\n2\n3\n4\n5\n")
        spec = self.plugin("synthetic.hover.aircraft.bounded", "csv-v1")
        registry = PluginRegistry()
        registry.register(spec)
        fixture = self.register_target(spec.profile_key, (("primary", source, True),))
        runner = ParserRunner(registry, max_retained_records=2)
        collected = runner.run(fixture.target, self.store)
        self.assertEqual(collected.status, "FAILED")
        self.assertEqual(collected.records, ())
        self.assertEqual(collected.produced_record_count, 3)
        self.assertEqual(collected.diagnostics[-1].code, "PARSE_RESULT_LIMIT")
        with runner.stream(fixture.target, self.store) as stream:
            values = [record.fields[0].value for record in stream]
        self.assertEqual(values, ["1", "2", "3", "4", "5"])
        self.assertEqual(stream.result.status, "SUCCEEDED", stream.result.diagnostics)
        self.assertEqual(stream.result.produced_record_count, 5)
        self.assertEqual(stream.result.records, ())
        self.assertNotEqual(collected.parse_run_id, stream.result.parse_run_id)
        self.assertEqual(self.query(
            "SELECT attempt_number, parse_status, parsed_record_count FROM parse_run ORDER BY attempt_number"
        ), [(1, "FAILED", 3), (2, "SUCCEEDED", 5)])


if __name__ == "__main__":
    unittest.main()
