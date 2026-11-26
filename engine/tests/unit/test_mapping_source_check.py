"""Reject coherent mapped-row tampering against immutable native records."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.source_check import verify_parsed_snapshot
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.mapping.value_codec import decode
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParsedField, ParsedRecord, ParseExecution


class MappingSourceCheckTests(unittest.TestCase):
    def setUp(self):
        execution = ParseExecution("hover.x1_pro.aircraft.serial", "1", "hover_x1_pro", "0.2.0", "hover-raw-v1",
                                   "cerberus-parsed-record-draft-v1", manufacturer="Hover", model="Hover X1 Pro")
        self.native = ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), "key_value", (), {"line_start": 4},
                                   "hover-raw-v1", source_sequence=3, platform="aircraft", execution=execution,
                                   context={"structure": {"message_kind": "serial"}})

    def make(self, fields, *, callback=None):
        native = replace(self.native, fields=tuple(fields))
        callback = callback or (lambda source: MappingResult(tuple(
            ObservationDraft("aircraft_sn", field) for field in source.fields)))
        mapper = RecordMapper(callback, run_id=uuid4(), parser_version="parser-1", mapping_version="mapping-1")
        row = mapper.map(native, MappingSource("image!/persist/hover.sn", "a" * 64))
        validate_record(row)
        verify_parsed_snapshot(row, native)
        return row, native

    def test_all_native_value_states_and_section_precedence_are_verified(self):
        sources = [ParsedField("value_" + str(index), value, data_type=type(value).__name__,
                               locator={"index": index}, context={"source_semantics": {"code_space": "raw"}})
                   for index, value in enumerate((0, False, "", {}, [], 1.25, -0.0, 2**64 - 1, b"\x00\xff"))]
        sources += [ParsedField("null", None, value_state="null", data_type="string"),
                    ParsedField("missing", value_state="absent"),
                    ParsedField("state", "ARM", context={"section": "captures", "field_group": "auxiliary"}),
                    ParsedField("other", False, context={"field_group": "auxiliary"}),
                    ParsedField("__parsed.default", 0),
                    ParsedField("__parsed.explicit_source", "value", context={"section": "fields"})]
        row, native = self.make(sources)
        self.assertEqual(len(row["parsed_snapshot"]["captures"]), 1)
        self.assertEqual(len(row["parsed_snapshot"]["auxiliary"]), 2)
        self.assertIsNone(verify_parsed_snapshot(row, native))

    def test_simultaneous_snapshot_and_observation_value_alias_tampering_is_rejected(self):
        row, native = self.make((ParsedField("hover", "original"),))
        snapshot = row["parsed_snapshot"]["fields"][0]
        self.assertIs(snapshot, row["observations"][0]["source_fields"][0])
        snapshot["value"] = "tampered"
        row["observations"][0]["raw_value"] = "tampered"
        validate_record(row)
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, native)
        self.assertEqual(native.fields[0].value, "original")

    def test_simultaneous_type_locator_and_semantics_tampering_is_rejected(self):
        for name, replacement in (("value_type", "float64"), ("locator", {"line": 99}),
                                  ("source_semantics", {"unit": "invented"})):
            with self.subTest(name=name):
                row, native = self.make((ParsedField("hover", 7, data_type="int32", locator={"line": 4}),))
                row["parsed_snapshot"]["fields"][0][name] = replacement
                if name == "value_type":
                    row["observations"][0]["raw_type"] = replacement
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_dropped_and_extra_unmapped_fields_are_rejected(self):
        callback = lambda source: MappingResult((ObservationDraft("aircraft_sn", source.fields[0]),))
        for add_extra in (False, True):
            with self.subTest(add_extra=add_extra):
                row, native = self.make((ParsedField("hover", "source"), ParsedField("board", "unmapped")), callback=callback)
                fields = row["parsed_snapshot"]["fields"]
                if add_extra:
                    fields.append(deepcopy(fields[-1]))
                else:
                    fields.pop()
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_repeated_field_order_occurrence_and_array_relation_are_preserved(self):
        sources = (ParsedField("value", "first", locator={"offset": 10}, context={"parent_ref": "items", "array_index": 0}),
                   ParsedField("value", "second", occurrence=1, locator={"offset": 20},
                               context={"parent_ref": "items", "array_index": 1}))
        for mutation in ("order", "occurrence", "parent_ref", "array_index"):
            with self.subTest(mutation=mutation):
                row, native = self.make(sources)
                fields = row["parsed_snapshot"]["fields"]
                if mutation == "order":
                    fields.reverse()
                else:
                    fields[1][mutation] = "other" if mutation == "parent_ref" else 0
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_field_cannot_move_between_snapshot_sections(self):
        row, native = self.make((ParsedField("state", "ARM", context={"section": "captures"}),
                                 ParsedField("__parsed.name", "name")))
        row["parsed_snapshot"]["fields"].append(row["parsed_snapshot"]["captures"].pop())
        validate_record(row)
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, native)

    def test_missing_and_explicit_null_cannot_replace_each_other(self):
        for originally_missing in (False, True):
            with self.subTest(originally_missing=originally_missing):
                source = (ParsedField("hover", value_state="absent") if originally_missing else
                          ParsedField("hover", None, value_state="null"))
                row, native = self.make((source,), callback=lambda source: MappingResult())
                item = row["parsed_snapshot"]["fields"][0]
                if originally_missing:
                    item.update(presence="explicit_null", value=None, value_encoding="native")
                else:
                    item["presence"] = "missing"
                    item.pop("value")
                    item.pop("value_encoding")
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_unreadable_field_requires_its_actual_diagnostic_id_and_error_details(self):
        diagnostic = Diagnostic("PARSE_DECODE_FAILED", "Source text is invalid.", "test", locator={"offset": 5})
        source = ParsedField("hover", value_state="unreadable", locator={"offset": 7}, diagnostic=diagnostic)
        for change in ("issue_id", "code", "message", "stage", "field_path", "locator", "severity"):
            with self.subTest(change=change):
                row, native = self.make((source,))
                error = row["parsed_snapshot"]["errors"][0]
                if change == "issue_id":
                    error[change] = str(uuid4())
                    row["parsed_snapshot"]["fields"][0]["error_refs"] = [error[change]]
                    row["issues"][0]["cause_issue_ids"] = [error[change]]
                else:
                    error[change] = {"offset": 99} if change == "locator" else "altered"
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_unsupported_values_keep_real_encoding_failures(self):
        for value in (float("nan"), float("inf"), -float("inf"), {"invalid": float("nan")}, date(2026, 11, 25)):
            with self.subTest(value=value):
                row, native = self.make((ParsedField("hover", value, data_type="native_source_type"),))
                error = row["parsed_snapshot"]["errors"][0]
                self.assertEqual(error["code"], "RAW_VALUE_ENCODING_UNSUPPORTED")
                self.assertEqual(error["stage"], "mapping_input")
                self.assertEqual(row["parsed_snapshot"]["fields"][0]["error_refs"], [error["issue_id"]])
                self.assertIsNone(verify_parsed_snapshot(row, native))

    def test_nested_non_native_values_are_verified_against_actual_native_fields(self):
        for value, kind in (({"large": 2**64}, "object"), ([b"\x00"], "array")):
            with self.subTest(kind=kind):
                row, native = self.make((ParsedField("hover", value, data_type=kind),))
                field = row["parsed_snapshot"]["fields"][0]
                self.assertEqual(field["value_encoding"], "component_object")
                restored = decode(field["value_encoding"], field["value"], value_type=kind)
                if kind == "object":
                    self.assertEqual(restored.members, (("large", 2**64),))
                else:
                    self.assertEqual(restored, value)
                changed = deepcopy(row)
                component = changed["parsed_snapshot"]["fields"][0]["value"]
                leaf = component["root"]["members"][0]["node"] if kind == "object" else component["root"]["items"][0]
                leaf["value"] = "18446744073709551617" if kind == "object" else "AQ=="
                changed["observations"][0]["raw_value"] = component
                changed["observations"][0]["source_fields"][0]["value"] = component
                validate_record(changed)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(changed, native)

    def test_readable_source_with_diagnostic_keeps_its_value_and_actual_error(self):
        diagnostic = Diagnostic("PARSE_FIELD_TYPE", "Wrong original type.", "test", severity="warning")
        row, native = self.make((ParsedField("UserInfoModel", 7, data_type="int", diagnostic=diagnostic),))
        source = row["parsed_snapshot"]["fields"][0]
        self.assertEqual(source["field_status"], "ok")
        self.assertEqual(source["presence"], "present")
        self.assertEqual(source["value"], 7)
        self.assertNotIn("error_refs", source)
        self.assertEqual(row["parsed_snapshot"]["errors"][0]["issue_id"], str(diagnostic.error_id))
        self.assertEqual(row["parsed_snapshot"]["errors"][0]["severity"], "warning")
        self.assertEqual(row["parsed_snapshot"]["parse_status"], "partial")
        row["parsed_snapshot"]["errors"] = []
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, native)

    def test_shared_diagnostic_is_deduplicated_and_all_actual_error_refs_resolve(self):
        diagnostic = Diagnostic("PARSE_DECODE_FAILED", "Shared source failure.", "test")
        sources = (ParsedField("first", value_state="unreadable", diagnostic=diagnostic),
                   ParsedField("second", value_state="unreadable", diagnostic=diagnostic),
                   ParsedField("third", "readable", diagnostic=diagnostic),
                   ParsedField("unsupported", {"integer": 2**64}))
        row, native = self.make(sources)
        self.assertEqual(len(row["parsed_snapshot"]["errors"]), 2)
        for item in row["parsed_snapshot"]["fields"][:2]:
            self.assertEqual(item["error_refs"], [str(diagnostic.error_id)])
        self.assertIsNone(verify_parsed_snapshot(row, native))

    def test_encoding_failure_and_actual_diagnostic_are_both_preserved(self):
        diagnostic = Diagnostic("PARSE_FIELD_TYPE", "Compound source has the wrong type.", "test")
        row, native = self.make((ParsedField("compound", {"large": 2**64}, diagnostic=diagnostic),))
        errors = row["parsed_snapshot"]["errors"]
        self.assertEqual([item["code"] for item in errors], ["RAW_VALUE_ENCODING_UNSUPPORTED", "PARSE_FIELD_TYPE"])
        self.assertEqual(row["parsed_snapshot"]["fields"][0]["error_refs"], [item["issue_id"] for item in errors])
        self.assertEqual(errors[1]["issue_id"], str(diagnostic.error_id))
        self.assertIsNone(verify_parsed_snapshot(row, native))

    def test_forged_field_error_cannot_replace_readable_source(self):
        row, unreadable = self.make((ParsedField("hover", float("nan")),))
        actual = replace(unreadable, fields=(ParsedField("hover", "readable"),))
        validate_record(row)
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, actual)

    def test_lossless_values_require_the_actual_encoding(self):
        for value in (2**64 - 1, b"\x00\xff"):
            with self.subTest(value=value):
                row, native = self.make((ParsedField("hover", value),))
                row["parsed_snapshot"]["fields"][0]["value_encoding"] = "native"
                row["observations"][0]["raw_value_encoding"] = "native"
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_bool_int_and_float_with_equal_python_values_remain_distinct(self):
        for original, changed in ((0, False), (1, True), (0, 0.0), (-0.0, 0.0)):
            with self.subTest(original=original, changed=changed):
                row, native = self.make((ParsedField("hover", original),))
                row["parsed_snapshot"]["fields"][0]["value"] = changed
                row["observations"][0]["raw_value"] = changed
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_record_reference_requires_actual_kind_sequence_locator_and_structure(self):
        replacements = {"record_kind": "invented", "source_sequence": 9,
                        "locator": {"line_start": 100}, "structure": {"message_kind": "invented"}}
        for name, value in replacements.items():
            with self.subTest(name=name):
                row, native = self.make((ParsedField("hover", "source"),), callback=lambda source: MappingResult())
                row["record_ref"][name] = value
                validate_record(row)
                with self.assertRaises(ValueError):
                    verify_parsed_snapshot(row, native)

    def test_parse_status_matches_native_read_states(self):
        row, native = self.make((ParsedField("hover", "readable"),))
        row["parsed_snapshot"]["parse_status"] = "partial"
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, native)

    def test_private_context_extension_is_outside_this_guard(self):
        row, native = self.make((ParsedField("hover", "source"),))
        row["parsed_snapshot"]["context_inputs"] = []
        self.assertIsNone(verify_parsed_snapshot(row, native))


if __name__ == "__main__":
    unittest.main()
