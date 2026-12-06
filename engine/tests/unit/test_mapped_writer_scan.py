"""Fuse publication scans without relaxing validation or error precedence."""

from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_mapped_bundle as fixtures
from cerberus_engine.mapping import bundle
from cerberus_engine.mapping import validation
from cerberus_engine.mapping.models import MappingResult
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.parsing.errors import ParserError


class MappedWriterScanTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.MappedBundleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.records = tuple(self.fixture.record(source_sequence=i, locator={"line": i + 1}) for i in range(2))
        self.counter = 0

    def writer(self):
        self.counter += 1
        writer = bundle.MappedBundleWriter(self.fixture.directory / str(self.counter),
            run_id=self.fixture.run, case_id=self.fixture.case, input_source_id=self.fixture.input,
            manufacturer="HOVER", platform="ios", parser_version="bundle-v1", mapping_version="mapping-v1")
        self.addCleanup(writer.close)
        mapper = RecordMapper(lambda _: MappingResult(), run_id=self.fixture.run,
                              parser_version="bundle-v1", mapping_version="mapping-v1")
        for record in self.records:
            writer.write(mapper.map(record, self.fixture.source), record)
        writer.close()
        return writer

    def result(self, mutate, *, legacy):
        writer = self.writer()
        mutate(writer)
        # finish expects an open logical writer, even after explicitly flushing files.
        writer._closed = False
        def original(path):
            return bundle._BUILTIN_JSONL_VALIDATOR(path)
        try:
            if legacy:
                with patch.object(bundle, "validate_jsonl", side_effect=original):
                    result = writer.finish((self.fixture.outcome(count=2),))
            else:
                result = writer.finish((self.fixture.outcome(count=2),))
            return ("ok", result["manifest"], result["mapped_path"].read_bytes(),
                    result["source_index_path"].read_bytes())
        except Exception as error:
            self.assertFalse(writer.manifest_path.exists())
            message = str(error).replace(str(writer.output_dir).replace("\\", "\\\\"), "<output>")
            return (type(error).__name__, message.replace(str(writer.output_dir), "<output>"))

    def test_fused_and_legacy_outputs_are_identical(self):
        self.assertEqual(self.result(lambda _: None, legacy=True),
                         self.result(lambda _: None, legacy=False))

    def test_mutations_preserve_acceptance_exception_type_and_message(self):
        def index_change(key, value):
            def mutate(writer):
                rows = [json.loads(line) for line in writer._sources_partial.read_bytes().splitlines()]
                rows[0][key] = value
                writer._sources_partial.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf8")
            return mutate
        mutations = [
            lambda w: w._sources_partial.unlink(),
            lambda w: w._sources_partial.write_bytes(b"invalid\n"),
            lambda w: w._sources_partial.write_bytes(w._sources_partial.read_bytes().splitlines(keepends=True)[0]),
            lambda w: w._sources_partial.write_bytes(w._sources_partial.read_bytes()[:-1]),
            lambda w: w._sources_partial.write_bytes(w._sources_partial.read_bytes() + b"{}\n"),
            lambda w: w._sources_partial.write_bytes(w._sources_partial.read_bytes() + b"invalid\n"),
            lambda w: w._mapped_partial.write_bytes(b"invalid\n"),
            lambda w: w._mapped_partial.write_bytes(w._mapped_partial.read_bytes()[:-1]),
            lambda w: w._mapped_partial.write_bytes(b"\xef\xbb\xbf" + w._mapped_partial.read_bytes()),
            lambda w: w._mapped_partial.write_bytes(w._mapped_partial.read_bytes() + b"\n"),
        ]
        for key, value in (("record_id", str(uuid4())), ("record_seq", 20), ("case_id", uuid4().hex),
                           ("input_source_id", uuid4().hex), ("target_id", uuid4().hex),
                           ("parse_run_id", uuid4().hex), ("file_entry_id", uuid4().hex),
                           ("execution", {"invented": True})):
            mutations.append(index_change(key, value))
        def mapped_change(kind):
            def mutate(writer):
                rows = [json.loads(line) for line in writer._mapped_partial.read_bytes().splitlines()]
                if kind == "duplicate":
                    identifier = rows[0]["record_ref"]["record_id"]
                    rows[1]["record_ref"]["record_id"] = identifier
                    for issue in rows[1]["issues"]:
                        issue["record_id"] = identifier
                elif kind == "parent":
                    rows[1]["record_ref"]["parent_record_id"] = str(uuid4())
                elif kind == "execution":
                    rows[1]["mapping_version"] = "different-valid-version"
                else:
                    rows[1]["parsed_snapshot"]["fields"][0]["value"] = "changed after writing"
                writer._mapped_partial.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf8")
            return mutate
        mutations.extend(mapped_change(kind) for kind in ("duplicate", "parent", "execution", "value"))
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                self.assertEqual(self.result(mutate, legacy=True), self.result(mutate, legacy=False))

    def test_mapped_errors_keep_priority_over_source_errors(self):
        def both(writer):
            writer._mapped_partial.write_bytes(b"invalid mapped\n")
            writer._sources_partial.write_bytes(b"invalid source\n")
        def missing_source(writer):
            writer._mapped_partial.write_bytes(b"invalid mapped\n")
            writer._sources_partial.unlink()
        for mutate in (both, missing_source):
            self.assertEqual(self.result(mutate, legacy=True), self.result(mutate, legacy=False))

    def test_callback_exposes_only_scalar_record_identity(self):
        writer = self.writer()
        received = []
        summary = bundle._BUILTIN_JSONL_VALIDATOR(writer._mapped_partial,
                                                 _on_record=lambda *args: received.append(args))
        self.assertEqual(summary["record_count"], 2)
        self.assertEqual([item[0] for item in received], [0, 1])
        self.assertTrue(all(type(sequence) is int and type(identifier) is str
                            for sequence, identifier in received))

    def test_source_mutation_during_scan_cannot_publish(self):
        writer = self.writer()
        writer._closed = False
        loads = json.loads
        changed = False
        def mutate(value, *args, **kwargs):
            nonlocal changed
            result = loads(value, *args, **kwargs)
            if not changed and type(value) is str and '"schema_version"' in value:
                changed = True
                rows = writer._sources_partial.read_bytes().splitlines(keepends=True)
                item = loads(rows[-1]); item["execution"]["plugin_version"] = "changed version"
                rows[-1] = (json.dumps(item) + "\n").encode()
                writer._sources_partial.write_bytes(b"".join(rows))
            return result
        with patch.object(bundle.json, "loads", side_effect=mutate):
            with self.assertRaises((ParserError, ValueError)):
                writer.finish((self.fixture.outcome(count=2),))
        self.assertTrue(changed)
        self.assertFalse(writer.manifest_path.exists())

    def test_fused_finish_decodes_mapped_stream_once_and_rehashes_bytes(self):
        writer = self.writer()
        writer._closed = False
        original_open = Path.open
        original_loads = json.loads
        mapped_reads = []
        mapped_decodes = []
        def opening(path, *args, **kwargs):
            if path == writer._mapped_partial and (args[0] if args else kwargs.get("mode")) == "rb":
                mapped_reads.append(path)
            return original_open(path, *args, **kwargs)
        def loads(value, *args, **kwargs):
            marker = '"schema_version"' if type(value) is str else b'"schema_version"'
            if marker in value:
                mapped_decodes.append(value)
            return original_loads(value, *args, **kwargs)
        with patch.object(Path, "open", opening), patch.object(bundle.json, "loads", loads):
            writer.finish((self.fixture.outcome(count=2),))
        self.assertEqual(len(mapped_reads), 2)
        self.assertEqual(len(mapped_decodes), 2)

    def test_restored_mtime_source_edit_matches_legacy_rejection(self):
        def result(legacy):
            writer = self.writer()
            writer._closed = False
            before = writer._sources_partial.stat()
            check = validation.validate_record
            calls = 0
            def validate(row):
                nonlocal calls
                check(row)
                calls += 1
                if calls == 2:
                    data = writer._sources_partial.read_bytes()
                    data = data.replace(self.fixture.target.hex.encode(), b"f" * 32, 1)
                    writer._sources_partial.write_bytes(data)
                    os.utime(writer._sources_partial, ns=(before.st_atime_ns, before.st_mtime_ns))
            def original(path):
                return bundle._BUILTIN_JSONL_VALIDATOR(path)
            with patch.object(validation, "validate_record", validate):
                with self.assertRaises(ParserError) as caught:
                    if legacy:
                        with patch.object(bundle, "validate_jsonl", original):
                            writer.finish((self.fixture.outcome(count=2),))
                    else:
                        writer.finish((self.fixture.outcome(count=2),))
            self.assertFalse(writer.manifest_path.exists())
            return str(caught.exception)
        self.assertEqual(result(True), result(False))

    def test_restored_mtime_mapped_identity_edit_cannot_publish(self):
        writer = self.writer()
        writer._closed = False
        before = writer._mapped_partial.stat()
        check = validation.validate_record
        calls = 0
        def validate(row):
            nonlocal calls
            check(row)
            calls += 1
            if calls == 2:
                rows = [json.loads(line) for line in writer._mapped_partial.read_bytes().splitlines()]
                old = rows[0]["record_ref"]["record_id"].encode()
                data = writer._mapped_partial.read_bytes().replace(old, str(uuid4()).encode())
                writer._mapped_partial.write_bytes(data)
                os.utime(writer._mapped_partial, ns=(before.st_atime_ns, before.st_mtime_ns))
        with patch.object(validation, "validate_record", validate):
            with self.assertRaises(ParserError):
                writer.finish((self.fixture.outcome(count=2),))
        self.assertFalse(writer.manifest_path.exists())

    def test_source_repaired_before_late_scan_preserves_legacy_acceptance(self):
        def result(legacy):
            writer = self.writer()
            writer._closed = False
            before = writer._sources_partial.stat()
            original_bytes = writer._sources_partial.read_bytes()
            writer._sources_partial.write_bytes(original_bytes.replace(self.fixture.target.hex.encode(), b"f" * 32, 1))
            check = validation.validate_record
            calls = 0
            def validate(row):
                nonlocal calls
                check(row)
                calls += 1
                if calls == 2:
                    writer._sources_partial.write_bytes(original_bytes)
                    os.utime(writer._sources_partial, ns=(before.st_atime_ns, before.st_mtime_ns))
            def original(path):
                return bundle._BUILTIN_JSONL_VALIDATOR(path)
            with patch.object(validation, "validate_record", validate):
                if legacy:
                    with patch.object(bundle, "validate_jsonl", original):
                        output = writer.finish((self.fixture.outcome(count=2),))
                else:
                    output = writer.finish((self.fixture.outcome(count=2),))
            return output["manifest"]
        self.assertEqual(result(True), result(False))


if __name__ == "__main__":
    unittest.main()
