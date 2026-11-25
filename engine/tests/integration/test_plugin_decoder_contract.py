"""Generic plugin boundaries without any manufacturer parsing implementation."""

from contextlib import closing
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import UUID, uuid4

import msgpack

from cerberus_engine.parsing.models import ParsedField, ParsingTarget, ReadRecord, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec
from engine.tests.support.fixture_builder import prepare_fixture
from cerberus_engine.persistence.evidence import EvidenceStore


class DecoderContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def target(self, payload, definition, name="sample.bin", *, provenance=None, space="source_file"):
        path = self.folder / name
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        file = TargetFile(uuid4(), uuid4(), "/" + name, "main", True, path,
                          digest, digest, provenance=provenance or {}, locator_space=space)
        target = ParsingTarget(uuid4(), uuid4(), "generic.fixture.aircraft.test", "1", "READY", (file,))
        registry = PluginRegistry()
        registry.register(PluginSpec("generic.fixture.aircraft.test", "1", "generic.fixture.aircraft.test", "1", "1",
                                    "cerberus-parsed-record-draft-v1", (definition,)))
        return target, ParserRunner(registry)

    def test_bounded_file_callback_emits_variable_frames_and_real_parent_ids(self):
        closed = []
        contexts = []
        def callback(input):
            contexts.append(input.context)
            try:
                with input.open() as cursor:
                    self.assertFalse(hasattr(cursor, "write"))
                    yield ReadRecord((), {"kind": "binary", "byte_offset": 0, "byte_length": input.size},
                                     record_key="container")
                    index = 0
                    while cursor.tell() < cursor.size:
                        start = cursor.tell()
                        length = cursor.read_exact(1)[0]
                        value = cursor.read_exact(length)
                        field = ParsedField("payload", value, data_type="bytes",
                                            locator={"byte_offset": start + 1, "byte_length": length})
                        yield ReadRecord((field,), {"kind": "binary", "byte_offset": start, "byte_length": length + 1},
                                         source_sequence=index, parent_key="container", record_key=f"child-{index}")
                        index += 1
            finally:
                closed.append(True)
        definition = ExtractionDefinition("main", "decoder-v1", "generic_frame", file_decoder=callback,
                                          context={"format_profile": "synthetic"}, options={"layout_tag": "generic-test"})
        target, runner = self.target(b"\x02ab\x03xyz", definition)
        result = runner.run(target)
        self.assertEqual(result.status, "SUCCEEDED")
        parent, first, second = result.records
        self.assertEqual((first.fields[0].value, second.fields[0].value), (b"ab", b"xyz"))
        self.assertEqual(first.parent_record_id, parent.parsed_record_id)
        self.assertEqual(second.parent_record_id, parent.parsed_record_id)
        self.assertEqual(contexts[0].file_ref, target.files[0].file_entry_id)
        self.assertEqual(contexts[0].read_options["layout_tag"], "generic-test")
        with self.assertRaises(TypeError):
            contexts[0].configuration["changed"] = True
        self.assertEqual(closed, [True])

    def test_decoder_exit_cannot_be_finalized_as_success(self):
        def callback(input):
            raise SystemExit(7)
        target, runner = self.target(b"x", ExtractionDefinition("main", "decoder-v1", "generic", file_decoder=callback))
        statuses = []
        class Store:
            def start_run(self, *args, **kwargs):
                return uuid4()
            def finish_run(self, run_id, status, count, diagnostics):
                statuses.append(status)
        result = runner.run(target, Store())
        self.assertEqual(result.status, "INTERRUPTED")
        self.assertEqual(statuses, ["INTERRUPTED"])
        self.assertEqual(result.records, ())

    def test_context_decoder_can_filter_and_expand_without_guessing_original_sequence(self):
        def decode(record, context):
            value = record.fields[0].value
            if value == "skip":
                return None
            return (replace(record, record_key="parent", context={"original_record_index": 91}),
                    replace(record, record_key="child", parent_key="parent", context={"original_record_index": 91}))
        definition = ExtractionDefinition("main", "csv-v1", "generic_row", decoder_with_context=decode)
        provenance = {"original_file_ref": str(uuid4()), "decoder": {"tool": "external", "version": "1"}}
        target, runner = self.target(b"value\nskip\nkeep\n", definition, "decoded.csv",
                                     provenance=provenance, space="decoded_output")
        result = runner.run(target)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 2)
        record = result.records[0]
        self.assertEqual(record.source_sequence, 1)
        self.assertEqual(record.context["original_record_index"], 91)
        self.assertEqual(record.locator_space, "decoded_output")
        self.assertEqual(record.provenance["original_file_ref"], provenance["original_file_ref"])
        self.assertEqual(result.records[1].parent_record_id, record.parsed_record_id)

    def test_truncated_file_callback_keeps_partial_count_without_confirmed_output(self):
        def callback(input):
            with input.open() as cursor:
                value = cursor.read_exact(1)
                yield ReadRecord((ParsedField("first", value, locator={"byte_offset": 0, "byte_length": 1}),),
                                 {"byte_offset": 0, "byte_length": 1})
                cursor.read_exact(999)
        target, runner = self.target(b"x", ExtractionDefinition("main", "decoder-v1", "generic", file_decoder=callback))
        result = runner.run(target)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.records, ())
        self.assertEqual(result.produced_record_count, 1)
        self.assertEqual(result.diagnostics[-1].code, "PARSE_TRUNCATED_RECORD")

    def test_stream_close_closes_file_decoder(self):
        closed = []
        def callback(input):
            try:
                with input.open() as cursor:
                    value = cursor.read_exact(1)
                    yield ReadRecord((ParsedField("value", value, locator={"byte_offset": 0, "byte_length": 1}),),
                                     {"byte_offset": 0, "byte_length": 1})
            finally:
                closed.append(True)
        target, runner = self.target(b"x", ExtractionDefinition("main", "decoder-v1", "generic", file_decoder=callback))
        with runner.stream(target) as stream:
            next(stream)
        self.assertEqual(stream.result.status, "CANCELLED")
        self.assertEqual(closed, [True])

    def test_forward_parent_reference_fails_instead_of_inventing_an_id(self):
        def decode(record):
            return replace(record, parent_key="not-emitted")
        target, runner = self.target(b"a\nb\n", ExtractionDefinition("main", "csv-v1", "generic", decoder=decode))
        result = runner.run(target)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.diagnostics[-1].code, "PLUGIN_PARENT_NOT_FOUND")

    def test_sql_blob_msgpack_json_chain_keeps_raw_and_parent_records(self):
        path = self.folder / "chain.sqlite"
        packed = msgpack.packb({"eventvalue": '{"enabled":false,"count":0}'}, use_bin_type=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY, blob BLOB)")
            db.execute("INSERT INTO entries VALUES(1, ?)", (packed,))
        definition = ExtractionDefinition("main", "sqlite-v1", "container", {
            "table": "entries", "embedded_fields": {"blob": {"format": "msgpack", "embedded_fields": {
                "/eventvalue": {"format": "json"}}}}})
        target, runner = self.target(path.read_bytes(), definition, "copy.sqlite")
        result = runner.run(target)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 3)
        parent, middle, child = result.records
        self.assertEqual(next(field.value for field in parent.fields if field.field_path == "blob"), packed)
        self.assertEqual(middle.parent_record_id, parent.parsed_record_id)
        self.assertEqual(child.parent_record_id, middle.parsed_record_id)
        self.assertEqual(next(field.value for field in child.fields if field.field_path == "/enabled"), False)

    def test_evidence_parser_context_roundtrip_and_stale_provenance(self):
        repo = Path(__file__).resolve().parents[3]
        manifest_path = prepare_fixture(repo / "engine/tests/fixtures/package.info", self.folder / "fixture",
                                        fixture_kind="synthetic")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        db_path = manifest_path.parent / "evidence.sqlite"
        metadata = {"parser_context": {"locator_space": "decoded_output", "provenance": {
            "tool_id": "external", "tool_version": "1", "uncertainty": 0.25}}}
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(metadata),))
        store = EvidenceStore(db_path)
        paths = {UUID(key): manifest_path.parent / value for key, value in manifest["work_paths"].items()}
        target = store.load_target(UUID(manifest["target_id"]), paths)
        self.assertEqual(target.files[0].locator_space, "decoded_output")
        registry = PluginRegistry()
        registry.load_path(repo / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")
        result = ParserRunner(registry).run(target, store)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.records[0].provenance["uncertainty"], 0.25)
        with closing(sqlite3.connect(db_path)) as db, db:
            metadata["parser_context"]["provenance"]["tool_version"] = "2"
            db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(metadata),))
        from cerberus_engine.parsing.errors import ParserError
        with self.assertRaises(ParserError):
            ParserRunner(registry).run(target, store)


if __name__ == "__main__":
    unittest.main()
