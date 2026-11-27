"""Verify v4 values, immutable source links, and stable record identities."""

import base64
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingIssue, MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.validation import validate_jsonl, validate_record
from cerberus_engine.mapping.value_codec import decode
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord


class MappingRecordsTests(unittest.TestCase):
    def setUp(self):
        self.execution = ParseExecution("hover.x1_pro.aircraft.serial", "1", "hover_x1_pro", "0.2.0",
            "hover-raw-v1", "cerberus-parsed-record-draft-v1", manufacturer="Hover", model="Hover X1 Pro")
        self.record = ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), "serial_metadata", (),
            {"line": 1}, "hover-raw-v1", platform="aircraft", execution=self.execution)
        self.source = MappingSource("image!/persist/hover.sn", "a" * 64)

    def mapper(self, callback=None):
        return RecordMapper(callback or (lambda record: MappingResult(tuple(
            ObservationDraft("aircraft_sn", field) for field in record.fields))),
            run_id=uuid4(), parser_version="parser-bundle-1", mapping_version="hover-common-v1")

    def row(self, field):
        row = self.mapper().map(replace(self.record, fields=(field,)), self.source)
        validate_record(row)
        return row

    def test_exact_values_and_types(self):
        for value in (0, False, "", {}, [], 1.25, -0.0, "null"):
            with self.subTest(value=value):
                field = ParsedField("hover", value, data_type=type(value).__name__)
                row = self.row(field)
                item = row["observations"][0]
                self.assertEqual(json.dumps(value), json.dumps(item["raw_value"]))
                self.assertEqual(item["raw_type"], type(value).__name__)
                self.assertEqual(row["normalization"], None)

    def test_explicit_null_and_missing_are_distinct(self):
        null = self.row(ParsedField("hover", None, value_state="null", data_type="null"))
        missing = self.row(ParsedField("hover", value_state="absent"))
        self.assertEqual(null["observations"][0]["presence"], "explicit_null")
        self.assertEqual(missing["observations"], [])
        self.assertEqual(missing["parsed_snapshot"]["fields"][0]["presence"], "missing")
        self.assertNotIn("value", missing["parsed_snapshot"]["fields"][0])

    def test_large_integer_and_binary_are_lossless(self):
        integer = self.row(ParsedField("hover", 2**64 - 1, data_type="uint64"))
        binary = self.row(ParsedField("hover", b"\x00\xff\x01", data_type="blob"))
        self.assertEqual(integer["observations"][0]["raw_value_encoding"], "int_decimal")
        self.assertEqual(int(integer["observations"][0]["raw_value"]), 2**64 - 1)
        self.assertEqual(base64.b64decode(binary["observations"][0]["raw_value"]), b"\x00\xff\x01")

    def test_nonfinite_without_original_bits_remains_a_source_error(self):
        for value in (float("nan"), float("inf"), {"invalid": float("nan")}):
            with self.subTest(value=value):
                row = self.row(ParsedField("hover", value, data_type="source_type"))
                self.assertEqual(row["observations"], [])
                self.assertEqual(row["mapping_status"], "upstream_error")
                field = row["parsed_snapshot"]["fields"][0]
                self.assertEqual(field["field_status"], "error")
                self.assertNotIn("value", field)
                self.assertTrue(field["error_refs"])

    def test_nested_large_integer_and_bytes_use_the_approved_component_codec(self):
        for value, kind in (({"integer": 2**64}, "object"), ([b"\xff"], "array")):
            with self.subTest(kind=kind):
                row = self.row(ParsedField("hover", value, data_type=kind))
                field = row["parsed_snapshot"]["fields"][0]
                self.assertEqual(row["mapping_status"], "mapped")
                self.assertEqual(field["value_encoding"], "component_object")
                restored = decode(field["value_encoding"], field["value"], value_type=kind)
                if kind == "object":
                    self.assertEqual(restored.members, (("integer", 2**64),))
                else:
                    self.assertEqual(restored, value)

    def test_unreadable_cause_preserves_independent_observation(self):
        error = Diagnostic("PARSE_DECODE_FAILED", "Invalid source text", "test", scope="field")
        record = replace(self.record, fields=(ParsedField("hover", "ok"),
            ParsedField("board", value_state="unreadable", diagnostic=error)))
        row = self.mapper().map(record, self.source)
        validate_record(row)
        self.assertEqual(row["mapping_status"], "partial")
        self.assertEqual(len(row["observations"]), 1)
        self.assertEqual(row["issues"][0]["cause_issue_ids"], [str(error.error_id)])

    def test_readable_diagnostic_keeps_value_and_shared_error_identity(self):
        error = Diagnostic("PARSE_TYPE_MISMATCH", "Wrong embedded document type", "test", scope="field")
        record = replace(self.record, fields=(ParsedField("hover", "original", diagnostic=error),
            ParsedField("board", "other", diagnostic=error), ParsedField("healthy", 0)))
        row = self.mapper().map(record, self.source)
        validate_record(row)
        self.assertEqual(row["parsed_snapshot"]["fields"][0]["value"], "original")
        self.assertEqual(len(row["parsed_snapshot"]["errors"]), 1)
        self.assertEqual(row["parsed_snapshot"]["errors"][0]["issue_id"], str(error.error_id))
        self.assertEqual(row["mapping_status"], "partial")
        self.assertEqual(len(row["observations"]), 1)

    def test_encoding_error_does_not_hide_original_diagnostic(self):
        error = Diagnostic("PARSE_TYPE_MISMATCH", "Wrong embedded document type", "test", scope="field")
        row = self.row(ParsedField("hover", {"data": float("nan")}, data_type="object", diagnostic=error))
        self.assertEqual({item["code"] for item in row["parsed_snapshot"]["errors"]},
                         {"PARSE_TYPE_MISMATCH", "RAW_VALUE_ENCODING_UNSUPPORTED"})
        self.assertEqual(len(row["parsed_snapshot"]["fields"][0]["error_refs"]), 2)

    def test_nonnative_context_is_preserved_as_typed_components(self):
        row = self.row(ParsedField("hover", "value", context={"binary": b"\xff", "large": 2**63,
            "nested": [{"zero": False}]}))
        entries = row["parsed_snapshot"]["context_inputs"]
        self.assertTrue(any(item.get("value_encoding") == "binary_base64" and item["value"] == "/w==" for item in entries))
        self.assertTrue(any(item.get("value_encoding") == "int_decimal" and item["value"] == str(2**63) for item in entries))

    def test_repeated_source_row_keeps_one_rule_identity(self):
        record = replace(self.record, fields=(ParsedField("items[0].sn", "a", locator={"index": 0}),
            ParsedField("items[1].sn", "b", locator={"index": 1})))
        row = self.mapper().map(record, self.source)
        self.assertEqual(row["observations"][0]["mapping_rule_id"], row["observations"][1]["mapping_rule_id"])

    def test_record_id_ignores_random_raw_ids_and_attempts(self):
        record = replace(self.record, fields=(ParsedField("hover", "source"),))
        first = self.mapper().map(record, self.source)
        second = self.mapper().map(replace(record, parse_run_id=uuid4(), parsed_record_id=uuid4(),
            fields=(replace(record.fields[0], field_id=uuid4()),)), self.source)
        self.assertEqual(first["record_ref"]["record_id"], second["record_ref"]["record_id"])
        changed = self.mapper().map(replace(record, fields=(ParsedField("hover", "changed"),)), self.source)
        self.assertNotEqual(first["record_ref"]["record_id"], changed["record_ref"]["record_id"])

    def test_parent_is_resolved_only_in_its_actual_source_attempt(self):
        mapper = self.mapper(lambda record: MappingResult())
        parent = mapper.map(self.record, self.source)
        child = replace(self.record, parsed_record_id=uuid4(), parent_record_id=self.record.parsed_record_id,
                        locator={"line": 2}, record_kind="realtime_sample")
        row = mapper.map(child, self.source)
        self.assertEqual(row["record_ref"]["parent_record_id"], parent["record_ref"]["record_id"])
        with self.assertRaises(ValueError):
            mapper.map(replace(child, parsed_record_id=uuid4(), parse_run_id=uuid4()), self.source)

    def test_snapshot_precedes_callback_and_preserves_unmapped_fields(self):
        record = replace(self.record, fields=(ParsedField("hover", "source"), ParsedField("other", 2)))
        def callback(raw):
            with self.assertRaises(TypeError):
                raw.context["new"] = "value"
            return MappingResult((ObservationDraft("aircraft_sn", raw.fields[0]),))
        row = self.mapper(callback).map(record, self.source)
        self.assertEqual(len(row["parsed_snapshot"]["fields"]), 2)
        self.assertEqual(record.fields[1].value, 2)
        row["parsed_snapshot"]["fields"][0]["value"] = "changed"
        self.assertEqual(record.fields[0].value, "source")

    def test_cloned_or_unregistered_field_is_rejected(self):
        field = ParsedField("hover", "source")
        mapper = self.mapper(lambda record: MappingResult((ObservationDraft("aircraft_sn", replace(field)),)))
        with self.assertRaises(ValueError):
            mapper.map(replace(self.record, fields=(field,)), self.source)

    def test_deferred_mapping_keeps_mapped_record_status(self):
        mapper = self.mapper(lambda record: MappingResult((ObservationDraft("aircraft_sn", record.fields[0]),),
            (MappingIssue("MAPPING_ON_HOLD", "The other field has unconfirmed semantics.", sources=(record.fields[1],), severity="info"),)))
        row = mapper.map(replace(self.record, fields=(ParsedField("hover", "source"), ParsedField("other", 1))), self.source)
        validate_record(row)
        self.assertEqual(row["mapping_status"], "mapped")

    def test_rule_ids_use_original_message_kind_without_versions(self):
        record = replace(self.record, fields=(ParsedField("hover", "source"),),
            execution=replace(self.execution, profile_id="hover.x1_pro.android.app_log"), platform="android",
            context={"structure": {"message_kind": "RpcResponse"}})
        row = self.mapper().map(record, self.source)
        self.assertEqual(row["observations"][0]["mapping_rule_id"], "x1_pro.android.app_log.RpcResponse.aircraft_sn")

    def test_repeated_fields_and_auxiliary_are_not_overwritten(self):
        fields = (ParsedField("hover", "a", locator={"index": 0}),
                  ParsedField("hover", "b", occurrence=1, locator={"index": 1}, context={"parent_ref": "items", "array_index": 1}),
                  ParsedField("__parsed.extra", False, context={"section": "auxiliary"}))
        row = self.mapper().map(replace(self.record, fields=fields), self.source)
        validate_record(row)
        self.assertEqual(len(row["observations"]), 3)
        self.assertEqual(len(row["parsed_snapshot"]["auxiliary"]), 1)
        self.assertEqual(row["parsed_snapshot"]["fields"][1]["array_index"], 1)

    def test_changed_source_observation_is_rejected(self):
        row = self.row(ParsedField("hover", "source"))
        row["observations"][0]["raw_value"] = "tampered"
        with self.assertRaises(ValueError):
            validate_record(row)

    def test_deserialized_source_copies_are_checked_against_snapshot(self):
        row = json.loads(json.dumps(self.row(ParsedField("hover", "source"))))
        validate_record(row)
        row["observations"][0]["source_fields"][0]["locator"] = {"byte_offset": 999}
        with self.assertRaises(ValueError):
            validate_record(row)

    def test_invalid_execution_context_and_legacy_code_are_rejected(self):
        row = self.row(ParsedField("hover", "source"))
        for change in ({"platform": "ios"}, {"profile_revision": "١"},
                       {"parsed_snapshot": {**row["parsed_snapshot"], "parse_status": "error"}},
                       {"parsed_snapshot": {**row["parsed_snapshot"], "context_inputs": [
                           {"name": "bad", "value_encoding": "binary_base64", "value": "!invalid!"}]}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_record({**row, **change})
        row = self.mapper(lambda _: MappingResult(issues=(MappingIssue("SOURCE_ABSENT", "Legacy code"),))).map(
            self.record, self.source)
        with self.assertRaises(ValueError):
            validate_record(row)

    def test_writer_jsonl_rejects_truncation_duplicate_keys_and_missing_parent(self):
        row = self.row(ParsedField("hover", "source"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mapped.jsonl"
            path.write_text(json.dumps(row) + "\n", encoding="utf-8", newline="\n")
            self.assertEqual(validate_jsonl(path)["record_count"], 1)
            for payload in (json.dumps(row), '{"a":1,"a":2}\n', "\ufeff" + json.dumps(row) + "\n"):
                path.write_text(payload, encoding="utf-8", newline="\n")
                with self.assertRaises(ValueError):
                    validate_jsonl(path)
            row["record_ref"]["parent_record_id"] = str(uuid4())
            path.write_text(json.dumps(row) + "\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ValueError):
                validate_jsonl(path)


if __name__ == "__main__":
    unittest.main()
